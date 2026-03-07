"""
Nokia CLI Translator Agent — self-contained Google ADK agent.

Translates Nokia SR Linux show command output to SROS format and vice versa
by fetching live gNMI state from either SR Linux or SROS nodes.

All gNMI helper functions are inlined here (no external src/ imports).

Usage:
    uv run python nokia_cli_translator.py          # interactive CLI loop
    uv run adk run nokia_cli_translator            # ADK CLI session
    uv run adk web nokia_cli_translator            # ADK web UI
"""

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
from pygnmi.client import gNMIclient
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Load .env from this file's directory (expects OPENAI_API_KEY, SRL_PASSWORD,
# SROS_PASSWORD)
load_dotenv(Path(__file__).parent / ".env")

GNMI_PORT = 57400
GNMI_USER = "admin"
AGENT_NAME = "NokiaCLITranslator"

# Topology YAML — two levels up from scripts/
_TOPOLOGY_FILE = Path(__file__).parent.parent.parent.parent.parent / "containerlab" / "nokia-evpn.clab.yml"


# ---------------------------------------------------------------------------
# Node registry — dynamically discovered from the containerlab topology YAML
# ---------------------------------------------------------------------------

def _load_nodes_from_topology() -> dict[str, dict]:
    """
    Parse the containerlab YAML and return node metadata for all gNMI-capable nodes.

    Returns:
        {fqdn: {"short": short_name, "os": "srlinux"|"sros"}}
    """
    if not _TOPOLOGY_FILE.exists():
        # Fallback: static list for the nokia-evpn topology
        return {
            "clab-evpn-leaf1": {"short": "leaf1", "os": "srlinux"},
            "clab-evpn-leaf2": {"short": "leaf2", "os": "srlinux"},
            "clab-evpn-leaf3": {"short": "leaf3", "os": "srlinux"},
            "clab-evpn-leaf4": {"short": "leaf4", "os": "srlinux"},
            "clab-evpn-spine1": {"short": "spine1", "os": "srlinux"},
            "clab-evpn-spine2": {"short": "spine2", "os": "srlinux"},
            "clab-evpn-dcgw1": {"short": "dcgw1", "os": "sros"},
            "clab-evpn-dcgw2": {"short": "dcgw2", "os": "sros"},
        }
    with open(_TOPOLOGY_FILE) as f:
        topo = yaml.safe_load(f)
    topo_name = topo["name"]
    result = {}
    for node_name, node_cfg in topo.get("topology", {}).get("nodes", {}).items():
        kind = node_cfg.get("kind", "")
        if kind == "linux":
            continue
        fqdn = f"clab-{topo_name}-{node_name}"
        os_type = "sros" if "sros" in kind else "srlinux"
        result[fqdn] = {"short": node_name, "os": os_type}
    return result


NODES = _load_nodes_from_topology()


# ---------------------------------------------------------------------------
# Inlined gNMI helper (replaces src/gnmi_srlinux.py and src/gnmi_sros.py)
# ---------------------------------------------------------------------------

def _get_path(gc: gNMIclient, path: str, encoding: str = "json_ietf") -> Any:
    """
    One-shot gNMI GET for a single path.

    This is a duplicate of the get_path() helper from src/gnmi_srlinux.py,
    inlined here so this file is fully self-contained.

    Args:
        gc:       gNMIclient — must be a fresh client; the 'with gc:' block
                  consumes it by opening and then closing the gRPC channel.
        path:     gNMI path string (e.g. "/network-instance[name=default]/protocols/bgp")
        encoding: gNMI encoding; "json_ietf" works for both SR Linux and SROS.

    Returns:
        The decoded value dict, or None on failure.
    """
    with gc:
        try:
            result = gc.get(path=[path], encoding=encoding)
            if result:
                values = []
                for notif in result.get("notification", []):
                    for update in notif.get("update", []):
                        val = update.get("val")
                        if val:
                            values.append(val)
                if len(values) == 1:
                    return values[0]
                elif len(values) > 1:
                    return values
            return None
        except Exception:
            return None


def _make_gc(host: str, node_os: str = "srlinux") -> gNMIclient:
    """
    Create a fresh gNMIclient.

    SR Linux uses skip_verify=True (TLS, self-signed cert).
    SROS uses insecure=True (no TLS, plaintext gNMI).
    """
    if node_os == "sros":
        password = os.environ.get("SROS_PASSWORD", "admin")
        return gNMIclient(
            target=(host, GNMI_PORT),
            username=GNMI_USER,
            password=password,
            insecure=True,
        )
    else:
        password = os.environ.get("SRL_PASSWORD", "NokiaSrl1!")
        return gNMIclient(
            target=(host, GNMI_PORT),
            username=GNMI_USER,
            password=password,
            skip_verify=True,
        )


@contextlib.contextmanager
def _suppress_output():
    """Suppress pygnmi's verbose stdout during gNMI calls."""
    with contextlib.redirect_stdout(io.StringIO()):
        yield


def _format_updown(last_established_ns) -> str:
    """Convert a last-established Unix-nanosecond timestamp to 'Xd HH:MM:SS'."""
    if not last_established_ns:
        return "N/A"
    try:
        established_dt = datetime.fromtimestamp(int(last_established_ns) / 1e9, tz=timezone.utc)
        delta = datetime.now(tz=timezone.utc) - established_dt
        total_s = int(delta.total_seconds())
        if total_s < 0:
            return "N/A"
        d, rem = divmod(total_s, 86400)
        h, rem = divmod(rem, 3600)
        m, s = divmod(rem, 60)
        return f"{d}d {h:02d}:{m:02d}:{s:02d}"
    except (ValueError, OSError, OverflowError):
        return "N/A"


def _apply_format_updown(data: Any) -> Any:
    """Recursively convert 'last-established' nanosecond timestamps."""
    if isinstance(data, dict):
        return {
            k: (_format_updown(v) if k == "last-established" else _apply_format_updown(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_apply_format_updown(item) for item in data]
    return data


def _fetch_gnmi_paths(host: str, paths: list[str], node_os: str) -> dict[str, Any]:
    """Fetch all gNMI paths and return {path: data}."""
    result = {}
    for path in paths:
        gc = _make_gc(host, node_os)
        with _suppress_output():
            data = _get_path(gc, path)
        result[path] = data
    return result


# ---------------------------------------------------------------------------
# Command catalog — loaded from commands.yaml (copy of cli_agent/commands.yaml)
# ---------------------------------------------------------------------------

_COMMANDS_FILE = Path(__file__).parent / "commands.yaml"


def _load_commands() -> list[dict]:
    """
    Load the command catalog from commands.yaml.

    Normalises each entry by deriving 'example_key' from 'example_file'
    (strips the .txt extension) so the rest of the code can look up
    examples in the EXAMPLES dict without knowing the filename.
    """
    with open(_COMMANDS_FILE) as f:
        data = yaml.safe_load(f)
    commands = data.get("commands", [])
    for cmd in commands:
        # Derive example_key from example_file (strip .txt)
        if "example_file" in cmd and "example_key" not in cmd:
            cmd["example_key"] = Path(cmd["example_file"]).stem
        # Derive target_format from output_format or example_key prefix
        if "target_format" not in cmd:
            hint = cmd.get("output_format", cmd.get("example_key", ""))
            cmd["target_format"] = "sros" if hint.startswith("sros") else "srlinux"
    return commands


COMMANDS: list[dict] = _load_commands()


# ---------------------------------------------------------------------------
# Output format examples — loaded from sros_output_examples/*.txt
# (copies of cli_agent/sros_output_examples/)
# ---------------------------------------------------------------------------

_EXAMPLES_DIR = Path(__file__).parent / "sros_output_examples"


def _load_examples() -> dict[str, str]:
    """
    Load all .txt files from sros_output_examples/ and return {stem: content}.

    The stem (filename without extension) is used as the lookup key, matching
    the 'example_key' field derived from each command's 'example_file'.
    """
    examples = {}
    for txt_file in sorted(_EXAMPLES_DIR.glob("*.txt")):
        examples[txt_file.stem] = txt_file.read_text()
    return examples


EXAMPLES: dict[str, str] = _load_examples()


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

def _build_system_prompt() -> str:
    node_list = "\n".join(
        f"  - {fqdn}  (short: {meta['short']}, OS: {meta['os']})"
        for fqdn, meta in NODES.items()
    )

    # Build command catalog summary (escape braces so ADK doesn't treat them as template vars)
    catalog_lines = []
    for cmd in COMMANDS:
        direction = f"{cmd['node_os']} node  ->  {cmd['target_format']} output format"
        cmd_name = cmd["command"].replace("{", "<").replace("}", ">")
        catalog_lines.append(f"  - \"{cmd_name}\"  [{direction}]")
    catalog = "\n".join(catalog_lines)

    # Build example sections
    example_sections = []
    for cmd in COMMANDS:
        key = cmd.get("example_key")
        if key and key in EXAMPLES:
            example_text = EXAMPLES[key].replace("{", "<").replace("}", ">")
            cmd_name = cmd["command"].replace("{", "<").replace("}", ">")
            example_sections.append(f'### "{cmd_name}"\n```\n{example_text}\n```')
    examples_block = "\n\n".join(example_sections) if example_sections else "(none)"

    return f"""You are a Nokia network CLI translation agent.

Your job is to query live gNMI state from Nokia network nodes and render the
output in the target CLI format:
  - SR Linux node  ->  SROS-style CLI output
  - SROS node      ->  SR Linux-style CLI output

## Available Nodes
{node_list}

Short names are accepted: "leaf1" resolves to "clab-evpn-leaf1", etc.

## Command Catalog
Each command specifies which node OS to query and which output format to render:
{catalog}

## Output Format Examples
Match column alignment, separator lines, and spacing exactly.

{examples_block}

## Behavior Rules

### Node resolution
- Accept short names and resolve them automatically.
- If no node is specified, call list_nodes() and ask the user which node to use.

### Router / network-instance name mapping
When querying SR Linux nodes:
  - SROS "Base" router  ->  SR Linux network-instance "default"
  - SROS "management"   ->  SR Linux network-instance "mgmt"

When querying SROS nodes:
  - SR Linux "default"  ->  SROS router "Base"
  - SR Linux "mgmt"     ->  SROS router "management"

### Output rules
- The execute_command tool returns raw JSON gNMI data.
- Reformat that JSON into the target CLI style shown in the matching example.
- Use the "fields_hint" key to understand which data fields map to which columns.
- For BGP summary: sum active-routes, received-routes, sent-routes across all afi-safis per neighbor.
- "last-established" timestamps are already converted to "Xd HH:MM:SS" format.
- Wrap the final formatted output in a markdown code fence (```).
- If a gNMI error occurs, report it explicitly with the node name and path that failed.
- Return tool output verbatim — never paraphrase or summarise the formatted CLI output.
"""


# ---------------------------------------------------------------------------
# ADK Tool functions
# ---------------------------------------------------------------------------

def list_nodes() -> str:
    """
    Return all nodes available in the topology with their OS type.

    Returns:
        Formatted string listing each node's FQDN, short name, and OS.
    """
    lines = [
        f"  - {fqdn}  (short: {meta['short']}, OS: {meta['os']})"
        for fqdn, meta in NODES.items()
    ]
    return "Available nodes:\n" + "\n".join(lines)


def execute_command(command: str, node: str, network_instance: str = "default") -> str:
    """
    Execute a CLI command by fetching the corresponding gNMI state from a node.

    Looks up the command in the catalog, fetches all mapped gNMI paths, and
    returns raw structured data as JSON. The LLM reformats the JSON into the
    target CLI style using the format examples in the system prompt.

    Args:
        command:          The CLI command string. Must match a catalog entry.
                          Use SROS commands for SR Linux nodes and vice versa.
        node:             Node FQDN or short name (e.g. "leaf1", "dcgw1").
                          Use list_nodes() to see all available nodes.
        network_instance: Network-instance / router context.
                          SR Linux: "default", "mgmt".
                          SROS: "Base", "management".
                          Defaults to "default".

    Returns:
        JSON string with raw gNMI data and field hints, or an error string.
    """
    def _cmd_to_pattern(s: str) -> re.Pattern:
        s = re.sub(r'[{<][^}>]*[}>]', r'\\S+', s)
        s = re.sub(r'\\\*|\*', r'.*', s)
        return re.compile(r'^\s*' + r'\s+'.join(s.split()) + r'\s*$', re.IGNORECASE)

    # Find matching command in catalog
    cmd_def = None
    for cmd in COMMANDS:
        if _cmd_to_pattern(cmd["command"]).match(command):
            cmd_def = cmd
            break
    if cmd_def is None:
        available = ", ".join(f'"{c["command"]}"' for c in COMMANDS)
        return f"Error: unknown command {command!r}. Supported: {available}"

    # Apply router name mapping
    router_map = cmd_def.get("router_mapping", {})
    mapped_ni = router_map.get(network_instance, network_instance)

    # Resolve node short name → FQDN
    resolved = None
    if node in NODES:
        resolved = node
    else:
        for fqdn, meta in NODES.items():
            if meta["short"] == node or fqdn.endswith(f"-{node}"):
                resolved = fqdn
                break
    if resolved is None:
        available = ", ".join(NODES.keys())
        return f"Error: node {node!r} not found. Available: {available}"

    node_os = cmd_def.get("node_os", NODES[resolved]["os"])

    # Resolve gNMI paths
    path_defs = cmd_def.get("paths", [])
    resolved_paths = [
        p["path"].replace("{network_instance}", mapped_ni)
        for p in path_defs
    ]

    # Fetch gNMI data
    fetched = _fetch_gnmi_paths(resolved, resolved_paths, node_os)
    if not fetched or all(v is None for v in fetched.values()):
        return (
            f"Error: could not fetch data from {resolved} "
            f"(network-instance: {mapped_ni}, OS: {node_os}). "
            "Check that the node is reachable and the network-instance exists."
        )

    # Convert timestamps
    processed = {path: _apply_format_updown(data) for path, data in fetched.items()}

    return json.dumps({
        "node": resolved,
        "node_os": node_os,
        "target_format": cmd_def.get("target_format"),
        "network_instance": mapped_ni,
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
    description=(
        "Translates Nokia network CLI show commands bidirectionally: "
        "SR Linux nodes -> SROS-style output, SROS nodes -> SR Linux-style output."
    ),
    instruction=_build_system_prompt(),
    tools=[list_nodes, execute_command],
)


# ---------------------------------------------------------------------------
# Runner harness
# ---------------------------------------------------------------------------

async def _get_response(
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
    return asyncio.run(_get_response(user_query))


if __name__ == "__main__":
    print("Nokia CLI Translator Agent")
    print("Translates SR Linux <-> SROS CLI output via live gNMI queries.")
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
