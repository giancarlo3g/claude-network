import asyncio
import contextlib
import io
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from dotenv import load_dotenv

# Load .env from the same directory as this file
load_dotenv(Path(__file__).parent / ".env")

# Allow importing from python-agent/src/
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from pygnmi.client import gNMIclient
from gnmi_srlinux import get_path
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

# ---------------------------------------------------------------------------
# Node registry — dynamically discovered from the containerlab topology YAML
# Discovers ALL nokia_srlinux kinds (leaves + spines)
# ---------------------------------------------------------------------------

_TOPOLOGY_FILE = Path(__file__).parent.parent.parent / "containerlab" / "nokia-evpn.clab.yml"
_AGENT_DIR = Path(__file__).parent


def _load_nodes_from_topology() -> dict[str, str]:
    """Parse the containerlab YAML and return {fqdn: short_name} for all gNMI-capable nodes."""
    with open(_TOPOLOGY_FILE) as f:
        topo = yaml.safe_load(f)
    topo_name = topo["name"]
    nodes_dict = {}
    for node_name, node_cfg in topo.get("topology", {}).get("nodes", {}).items():
        if node_cfg.get("kind") == "linux":
            continue
        fqdn = f"clab-{topo_name}-{node_name}"
        nodes_dict[fqdn] = node_name
    return nodes_dict


def _load_commands() -> list[dict]:
    """Load the SROS command mapping YAML."""
    yaml_path = _AGENT_DIR / "commands.yaml"
    with open(yaml_path) as f:
        data = yaml.safe_load(f)
    return data.get("commands", [])


def _load_example(filename: str) -> str:
    """Load an example output file from sros_output_examples/."""
    example_path = _AGENT_DIR / "sros_output_examples" / filename
    return example_path.read_text()


NODES = _load_nodes_from_topology()
_COMMANDS = _load_commands()

GNMI_PORT = 57400
GNMI_USER = "admin"
AGENT_NAME = "CLIAgent"


# ---------------------------------------------------------------------------
# gNMI helpers
# ---------------------------------------------------------------------------

def _make_gc(host: str, node_os: str = "srlinux") -> gNMIclient:
    """
    Create a fresh gNMIclient for host.

    A new client must be created before every call to get_path because each
    function uses 'with gc:' internally, which opens and closes the gRPC
    channel, consuming the client object.

    node_os controls the TLS mode:
      "srlinux" → skip_verify=True  (SR Linux gNMI)
      "sros"    → insecure=True     (SROS gNMI, no TLS)
    """
    if node_os == "sros":
        password = os.environ.get("SROS_PASSWORD", "admin")
        kwargs: dict = dict(target=(host, GNMI_PORT), username=GNMI_USER, password=password, insecure=True)
    else:
        password = os.environ.get("SRL_PASSWORD", "NokiaSrl1!")
        kwargs: dict = dict(target=(host, GNMI_PORT), username=GNMI_USER, password=password, skip_verify=True)
    return gNMIclient(**kwargs)


@contextlib.contextmanager
def _suppress_output():
    """Redirect stdout to suppress verbose print output from gnmi_srlinux."""
    with contextlib.redirect_stdout(io.StringIO()):
        yield


def _format_updown(last_established_ns) -> str:
    """
    Format a last-established timestamp (Unix nanoseconds) as 'Xd HH:MM:SS'.
    Returns 'N/A' if the value is absent or zero.
    """
    if not last_established_ns:
        return "N/A"
    try:
        established_dt = datetime.fromtimestamp(int(last_established_ns) / 1e9, tz=timezone.utc)
        now = datetime.now(tz=timezone.utc)
        delta = now - established_dt
        total_seconds = int(delta.total_seconds())
        if total_seconds < 0:
            return "N/A"
        days = total_seconds // 86400
        remainder = total_seconds % 86400
        hours = remainder // 3600
        minutes = (remainder % 3600) // 60
        seconds = remainder % 60
        return f"{days}d {hours:02d}:{minutes:02d}:{seconds:02d}"
    except (ValueError, OSError, OverflowError):
        return "N/A"


def _apply_format_updown(data: Any) -> Any:
    """Recursively convert any 'last-established' nanosecond timestamps to 'Xd HH:MM:SS'."""
    if isinstance(data, dict):
        return {
            k: (_format_updown(v) if k == "last-established" else _apply_format_updown(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_apply_format_updown(item) for item in data]
    return data


def _fetch_gnmi_paths(host: str, paths: list[str], node_os: str = "srlinux") -> dict[str, Any]:
    """
    Fetch gNMI data for a list of resolved paths.

    Skips paths containing '*' (wildcard list selectors) because pygnmi's
    get_path only returns the first update for wildcard paths, losing all
    but one list entry. Parent paths (without wildcards) already contain
    the full nested data including all list members.

    node_os is forwarded to _make_gc to select the correct TLS mode.

    Returns {path: data_or_None}.
    """
    result = {}
    for path in paths:
        if "*" in path:
            continue
        gc = _make_gc(host, node_os)
        with _suppress_output():
            data = get_path(gc, path)
        result[path] = data
    return result


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

def _build_system_prompt() -> str:
    node_list = "\n".join(f"  • {fqdn} (short: {short})" for fqdn, short in NODES.items())
    commands_yaml = yaml.dump({"commands": _COMMANDS}, default_flow_style=False)
    # ADK treats {var} patterns in instructions as session-state template variables.
    # Escape curly braces in the embedded YAML so they are treated as literal text.
    commands_yaml = commands_yaml.replace("{", "<").replace("}", ">")

    # Build per-command example sections dynamically from commands.yaml
    example_sections = []
    for cmd in _COMMANDS:
        example_file = cmd.get("example_file")
        if example_file:
            example_text = _load_example(example_file).replace("{", "<").replace("}", ">")
            cmd_name = cmd["command"].replace("{", "<").replace("}", ">")
            example_sections.append(
                f'### "{cmd_name}"\n```\n{example_text}\n```'
            )
    examples_block = "\n\n".join(example_sections) if example_sections else "(no examples loaded)"

    supported_cmds = "\n".join(
        f'- "{cmd["command"].replace("{", "<").replace("}", ">")}" '
        f'→ call execute_command("{cmd["command"].replace("{", "<").replace("}", ">")}", node, network_instance)'
        for cmd in _COMMANDS
    )

    return f"""You are an SR Linux to SROS CLI translation agent.
You fetch live state from SR Linux nodes via gNMI and render it in Nokia SROS CLI output format.

## Available Nodes
{node_list}

## SROS Command Catalog (gNMI path mappings)
```yaml
{commands_yaml}
```

## SROS Output Format Examples
Use these verbatim examples as the formatting template. Match column alignment, separator lines, and spacing exactly.

{examples_block}

## Behavior Rules

### Node resolution
- Short names are accepted: "leaf1" → "clab-evpn-leaf1", "spine2" → "clab-evpn-spine2", etc.
- If the user does not specify a node, call list_nodes() and ask which node to query.

### If node is SR Linux, use SROS router name mapping
- "Base" or no router qualifier → network_instance="default"
- "management" → network_instance="mgmt"

### If node is SROS, use SR Linux router name mapping
- "default" → network_instance="default"
- "management" → network_instance="mgmt"

### Output rules
- The execute_command tool returns raw JSON gNMI data.
- Format that JSON into the SROS CLI output style shown in the matching example above.
- Use the "fields_hint" key in the JSON to understand which data fields map to which columns.
- For BGP summary: sum active-routes, received-routes, and sent-routes across all afi-safis per neighbor.
- Timestamps in "last-established" fields are already converted to "Xd HH:MM:SS" format.
- Wrap the final formatted output in a markdown code fence (```).
- If a gNMI error occurs, report it explicitly with the node name and path that failed.
- If a neighbor list is empty, still render the header/footer with "No. of Peers: 0".

### Supported commands
Pass the command string exactly as shown (with angle-bracket placeholders replaced by the actual value):
{supported_cmds}
"""


# ---------------------------------------------------------------------------
# ADK Tool functions
# ---------------------------------------------------------------------------

def list_nodes() -> str:
    """
    Return all SR Linux nodes available in the topology.

    Lists both leaf and spine nodes discovered from the containerlab topology YAML.

    Returns:
        A formatted string listing each node's FQDN and short name.
    """
    lines = [f"  • {fqdn} (short: {short})" for fqdn, short in NODES.items()]
    return "Available SR Linux nodes:\n" + "\n".join(lines)


def execute_command(command: str, node: str, network_instance: str = "default") -> str:
    """
    Execute an SROS CLI command by fetching the corresponding gNMI state from an SR Linux node.

    Looks up the command in the SROS command catalog, fetches all mapped gNMI paths,
    and returns the raw structured data as JSON. The LLM formats the JSON into SROS
    CLI output using the example templates in the system prompt.

    Args:
        command: The SROS CLI command string (e.g. "show router bgp summary").
                      Must match a command in the catalog exactly.
        node: SR Linux node FQDN (e.g. "clab-evpn-leaf1") or short name (e.g. "leaf1").
              Use list_nodes() to see all available nodes.
        network_instance: SR Linux network-instance name. Maps from SROS router names:
                          "default" (SROS: Base), "mgmt" (SROS: management).
                          Defaults to "default".

    Returns:
        JSON string with raw gNMI data and field hints, or an error string.
    """
    def _cmd_to_pattern(s: str) -> re.Pattern:
        """Convert a catalog command to a regex: {…}/<…> match one token, * matches anything."""
        s = re.sub(r'[{<][^}>]*[}>]', r'\\S+', s)
        s = re.sub(r'\\\*|\*', r'.*', s)
        return re.compile(r'^\s*' + r'\s+'.join(s.split()) + r'\s*$', re.IGNORECASE)

    # Find matching command in catalog (placeholders match any concrete value)
    cmd_def = None
    for cmd in _COMMANDS:
        if _cmd_to_pattern(cmd["command"]).match(command):
            cmd_def = cmd
            break
    if cmd_def is None:
        available = ", ".join(c["command"] for c in _COMMANDS)
        return f"Error: unknown command {command!r}. Supported commands: {available}"

    # Apply SROS router name → SR Linux network-instance mapping
    router_map = cmd_def.get("router_mapping", {})
    network_instance = router_map.get(network_instance, network_instance)

    # Resolve short node names to FQDNs
    resolved = None
    if node in NODES:
        resolved = node
    else:
        for fqdn, short in NODES.items():
            if short == node or fqdn.endswith(f"-{node}"):
                resolved = fqdn
                break
    if resolved is None:
        available = ", ".join(NODES.keys())
        return f"Error: node {node!r} not found in topology. Available nodes: {available}"

    # Resolve gNMI paths (substitute network_instance placeholder)
    path_defs = cmd_def.get("paths", [])
    resolved_paths = [
        p["path"].replace("{network_instance}", network_instance)
        for p in path_defs
    ]

    # Fetch gNMI data for all non-wildcard paths
    node_os = cmd_def.get("node_os", "srlinux")
    fetched = _fetch_gnmi_paths(resolved, resolved_paths, node_os)
    if not fetched or all(v is None for v in fetched.values()):
        return (
            f"Error: could not fetch data from {resolved} "
            f"(network-instance: {network_instance}). "
            "Check that the node is reachable and the network-instance exists."
        )

    # Convert last-established nanosecond timestamps to human-readable format
    processed = {path: _apply_format_updown(data) for path, data in fetched.items()}

    return json.dumps({
        "node": resolved,
        "network_instance": network_instance,
        "command": command,
        "fields_hint": path_defs,
        "data": processed,
    }, indent=2)


# ---------------------------------------------------------------------------
# Agent definition
# ---------------------------------------------------------------------------

root_agent = Agent(
    model=LiteLlm(model="gpt-4.1-nano"),
    name=AGENT_NAME,
    description="Translates Nokia SR Linux gNMI state into SROS-style CLI output.",
    instruction=_build_system_prompt(),
    tools=[list_nodes, execute_command],
)


# ---------------------------------------------------------------------------
# Runner harness
# ---------------------------------------------------------------------------

async def get_response(
    user_query: str,
    app_name: str = AGENT_NAME,
    user_id: str = "user_1",
) -> str:
    session_service = InMemorySessionService()
    runner = Runner(
        agent=root_agent,
        app_name=app_name,
        session_service=session_service,
    )
    session = await session_service.create_session(app_name=app_name, user_id=user_id)
    user_message = types.Content(role="user", parts=[types.Part(text=user_query)])

    final_response_text = ""
    async for event in runner.run_async(
        user_id=user_id,
        session_id=session.id,
        new_message=user_message,
    ):
        if event.is_final_response():
            if event.content and event.content.parts:
                final_response_text = event.content.parts[0].text

    return final_response_text


def get_final_response(user_query: str) -> str:
    return asyncio.run(get_response(user_query))


if __name__ == "__main__":
    print("SROS CLI Translation Agent")
    print(f"Nodes: {', '.join(NODES.keys())}")
    print("Type 'quit' to exit.")
    print("-" * 60)

    while True:
        try:
            query = input("\nYou: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break

        if query.lower() in ("quit", "exit", "q"):
            break
        if not query:
            continue

        print("\nAgent: thinking...")
        response = get_final_response(query)
        print(f"\nAgent: {response}")
