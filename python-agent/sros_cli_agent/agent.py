import asyncio
import contextlib
import io
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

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
    """Parse the containerlab YAML and return {fqdn: short_name} for all SR Linux nodes."""
    with open(_TOPOLOGY_FILE) as f:
        topo = yaml.safe_load(f)
    topo_name = topo["name"]
    nodes_dict = {}
    for node_name, node_cfg in topo.get("topology", {}).get("nodes", {}).items():
        if node_cfg.get("kind") != "nokia_srlinux":
            continue
        fqdn = f"clab-{topo_name}-{node_name}"
        nodes_dict[fqdn] = node_name
    return nodes_dict


def _load_commands() -> list[dict]:
    """Load the SROS command mapping YAML."""
    yaml_path = _AGENT_DIR / "sros_commands.yaml"
    with open(yaml_path) as f:
        data = yaml.safe_load(f)
    return data.get("commands", [])


def _load_example(filename: str) -> str:
    """Load an example output file from sros_output_examples/."""
    example_path = _AGENT_DIR / "sros_output_examples" / filename
    return example_path.read_text()


NODES = _load_nodes_from_topology()
_COMMANDS = _load_commands()
_BGP_SUMMARY_EXAMPLE = _load_example("bgp_summary.txt")

GNMI_PORT = 57400
GNMI_USER = "admin"
AGENT_NAME = "SrosCLIAgent"


# ---------------------------------------------------------------------------
# gNMI helpers
# ---------------------------------------------------------------------------

def _make_gc(host: str) -> gNMIclient:
    """
    Create a fresh gNMIclient for host.

    A new client must be created before every call to get_path because each
    function uses 'with gc:' internally, which opens and closes the gRPC
    channel, consuming the client object.
    """
    password = os.environ.get("SRL_PASSWORD", "NokiaSrl1!")
    return gNMIclient(
        target=(host, GNMI_PORT),
        username=GNMI_USER,
        password=password,
        skip_verify=True,
    )


@contextlib.contextmanager
def _suppress_output():
    """Redirect stdout to suppress verbose print output from gnmi_srlinux."""
    with contextlib.redirect_stdout(io.StringIO()):
        yield


def _fetch_bgp_global(host: str, network_instance: str) -> dict | None:
    """
    Fetch BGP global state for a network-instance via gNMI.

    Returns a dict with keys: router-id, autonomous-system, admin-state, oper-state.
    Returns None on error.
    """
    path = f"/network-instance[name={network_instance}]/protocols/bgp"
    gc = _make_gc(host)
    with _suppress_output():
        data = get_path(gc, path)
    if data is None:
        return None
    return {
        "router-id": data.get("router-id"),
        "autonomous-system": data.get("autonomous-system"),
        "admin-state": data.get("admin-state"),
        "oper-state": data.get("oper-state"),
    }


def _fetch_bgp_neighbors(host: str, network_instance: str) -> list[dict]:
    """
    Fetch BGP neighbor state for a network-instance via gNMI.

    Queries the full BGP path (same as _fetch_bgp_global) and extracts the
    neighbor list from it. Wildcard list paths ([peer-address=*]) are avoided
    because pygnmi's get_path returns only the first update found, losing all
    but one neighbor.

    Returns a list of neighbor dicts, one per peer.
    """
    path = f"/network-instance[name={network_instance}]/protocols/bgp"
    gc = _make_gc(host)
    with _suppress_output():
        data = get_path(gc, path)

    if data is None:
        return []

    raw_neighbors = data.get("neighbor", [])
    if not raw_neighbors:
        return []
    if not isinstance(raw_neighbors, list):
        raw_neighbors = [raw_neighbors]

    result = []
    for peer in raw_neighbors:
        addr = peer.get("peer-address")
        if addr is None:
            continue

        sent = 0
        rcvd = 0
        msgs = peer.get("messages", {})
        if isinstance(msgs, dict):
            sent = msgs.get("sent", {}).get("total-messages", 0) or 0
            rcvd = msgs.get("received", {}).get("total-messages", 0) or 0

        active = received_routes = sent_routes = 0
        afi_safis = peer.get("afi-safi", [])
        if not isinstance(afi_safis, list):
            afi_safis = [afi_safis] if afi_safis else []
        for afi in afi_safis:
            state = afi.get("state", {}) or {}
            active += state.get("active-routes", 0) or 0
            received_routes += state.get("received-routes", 0) or 0
            sent_routes += state.get("sent-routes", 0) or 0

        result.append({
            "peer-address": addr,
            "peer-as": peer.get("peer-as"),
            "session-state": peer.get("session-state"),
            "last-established": peer.get("last-established"),
            "messages_sent": sent,
            "messages_received": rcvd,
            "active_routes": active,
            "received_routes": received_routes,
            "sent_routes": sent_routes,
        })

    return result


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


def _format_sros_bgp_summary(
    node: str,
    network_instance: str,
    bgp_global: dict,
    neighbors: list[dict],
) -> str:
    """
    Format BGP summary data in Nokia SROS CLI style.

    Renders the ===== header, router-id/AS info, column headers,
    per-neighbor two-line blocks, and No. of Peers footer.
    """
    sep_eq = "=" * 79
    sep_dash = "-" * 79
    col_header = (
        "                   AS PktRcvd InQ  Up/Down   State|Rcv/Act/Sent (Rib-out)"
    )

    lines = [
        "\n" + sep_eq,
        f"BGP Summary — Node: {node}  Network-Instance: {network_instance}",
        sep_eq,
        "Legend : D - Dynamic Neighbor",
        sep_eq,
        "Neighbor",
        "Description",
        col_header,
        sep_dash,
    ]

    for nbr in neighbors:
        addr = nbr.get("peer-address", "unknown")
        peer_as = nbr.get("peer-as", 0) or 0
        rcvd = nbr.get("messages_received", 0) or 0
        session_state = nbr.get("session-state", "unknown") or "unknown"
        updown = _format_updown(nbr.get("last-established"))
        active = nbr.get("active_routes", 0) or 0
        received = nbr.get("received_routes", 0) or 0
        sent = nbr.get("sent_routes", 0) or 0

        # Capitalize first letter of state to match SROS style
        state_display = session_state.capitalize()
        if state_display.lower() == "established":
            state_str = f"{state_display}"
        else:
            state_str = f"{state_display} {received}/{active}/{sent}"

        # Peer address on its own line, stats indented on next line
        lines.append(addr)
        lines.append(
            f"{peer_as:>20}  {rcvd:>6}   0 {updown:>11} {state_str}"
        )

    lines.append(sep_dash)
    lines.append(f"No. of Peers: {len(neighbors)}")
    lines.append(sep_eq)

    return "``` \n" + "\n".join(lines) + "\n ``` \n"


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

def _build_system_prompt() -> str:
    node_list = "\n".join(f"  • {fqdn} (short: {short})" for fqdn, short in NODES.items())
    commands_yaml = yaml.dump({"commands": _COMMANDS}, default_flow_style=False)
    # ADK treats {var} patterns in instructions as session-state template variables.
    # Escape curly braces in the embedded YAML so they are treated as literal text.
    commands_yaml = commands_yaml.replace("{", "<").replace("}", ">")

    return f"""You are an SR Linux to SROS CLI translation agent.
You fetch live state from SR Linux nodes via gNMI and render it in Nokia SROS CLI output format.

## Available Nodes
{node_list}

## SROS Command Catalog (gNMI path mappings)
```yaml
{commands_yaml}
```

## SROS Output Format Reference
The following is a verbatim example of the SROS BGP summary output format you must match exactly:
```
{_BGP_SUMMARY_EXAMPLE}
```

## Behavior Rules

### Node resolution
- Short names are accepted: "leaf1" → "clab-evpn-leaf1", "spine2" → "clab-evpn-spine2", etc.
- If the user does not specify a node, call list_nodes() and ask which node to query.

### SROS router name mapping
- "Base" or no router qualifier → network_instance="default"
- "management" → network_instance="mgmt"

### Output rules
- Return the tool output verbatim — do NOT paraphrase, summarize, or reformat it.
- If a gNMI error occurs, report it explicitly with the node name and path that failed.
- If a neighbor list is empty, still render the header/footer with "No. of Peers: 0".

### Supported commands
- "show router bgp summary" → call show_router_bgp_summary(node, network_instance)
- "show router bgp summary router <name>" → map router name and call accordingly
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


def show_router_bgp_summary(node: str, network_instance: str = "default") -> str:
    """
    Fetch BGP neighbor state from an SR Linux node and render it in SROS CLI format.

    Equivalent to the SROS command: show router bgp summary
    (or: show router <network_instance> bgp summary)

    Args:
        node: SR Linux node FQDN (e.g. "clab-evpn-leaf1") or short name (e.g. "leaf1").
              Use list_nodes() to see all available nodes.
        network_instance: SR Linux network-instance name. Maps from SROS router names:
                          "default" (SROS: Base), "mgmt" (SROS: management).
                          Defaults to "default".

    Returns:
        SROS-formatted BGP summary table, or an error string.
    """
    # Resolve short names (e.g. "leaf1" → "clab-evpn-leaf1")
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

    bgp_global = _fetch_bgp_global(resolved, network_instance)
    if bgp_global is None:
        return (
            f"Error: could not fetch BGP global state from {resolved} "
            f"(network-instance: {network_instance}). "
            "Check that the node is reachable and the network-instance exists."
        )

    neighbors = _fetch_bgp_neighbors(resolved, network_instance)

    return _format_sros_bgp_summary(resolved, network_instance, bgp_global, neighbors)


# ---------------------------------------------------------------------------
# Agent definition
# ---------------------------------------------------------------------------

root_agent = Agent(
    model=LiteLlm(model="gpt-4.1-nano"),
    name=AGENT_NAME,
    description="Translates Nokia SR Linux gNMI state into SROS-style CLI output.",
    instruction=_build_system_prompt(),
    tools=[list_nodes, show_router_bgp_summary],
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
