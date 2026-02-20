import asyncio
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path

import yaml

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, ValidationError

# Load .env from the same directory as this file
load_dotenv(Path(__file__).parent / ".env")

# Allow importing from python-agent/src/
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from pygnmi.client import gNMIclient
from gnmi_srlinux import set_path, get_path
from google.adk.agents import Agent
from google.adk.models.lite_llm import LiteLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

# ---------------------------------------------------------------------------
# Node registry — dynamically discovered from the containerlab topology YAML
# rd_suffix is used to build node-specific Route Distinguishers: {evi}:{suffix}
# ---------------------------------------------------------------------------

_TOPOLOGY_FILE = Path(__file__).parent.parent.parent / "containerlab" / "nokia-evpn.clab.yml"


def _load_nodes_from_topology() -> dict[str, str]:
    """Parse the containerlab YAML and return {fqdn: rd_suffix} for all SR Linux leaf nodes."""
    with open(_TOPOLOGY_FILE) as f:
        topo = yaml.safe_load(f)
    topo_name = topo["name"]
    nodes_dict = {}
    for node_name, node_cfg in topo.get("topology", {}).get("nodes", {}).items():
        if node_cfg.get("kind") != "nokia_srlinux":
            continue
        m = re.match(r"leaf(\d+)$", node_name)
        if not m:
            continue
        leaf_num = int(m.group(1))
        fqdn = f"clab-{topo_name}-{node_name}"
        rd_suffix = str(10 + leaf_num)  # leaf1→"11", leaf2→"12", leaf3→"13", leaf4→"14"
        nodes_dict[fqdn] = rd_suffix
    return nodes_dict


NODES = _load_nodes_from_topology()

GNMI_PORT = 57400
GNMI_USER = "admin"
AGENT_NAME = "EvpnAgent"


def _make_gc(host: str) -> gNMIclient:
    """
    Create a fresh gNMIclient for host.

    A new client must be created before every call to set_path / get_path
    because each function uses 'with gc:' internally, which opens and
    closes the gRPC channel, consuming the client object.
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


# ---------------------------------------------------------------------------
# Intent validator
# ---------------------------------------------------------------------------

_FORBIDDEN_INTERFACES = {"ethernet-1/51", "ethernet-1/52", "system0", "mgmt0"}


class _ProvisionIntent(BaseModel):
    """Pydantic model for static validation of provision_mac_vrf parameters."""

    service_name: str = Field(..., min_length=1, strip_whitespace=True)
    vni: int = Field(..., ge=1, le=16_777_215)
    evi: int = Field(..., ge=1, le=65_535)
    vlan_id: int = Field(..., ge=2, le=4094)
    interface_name: str

    @field_validator("interface_name")
    @classmethod
    def validate_interface_name(cls, v: str) -> str:
        if v in _FORBIDDEN_INTERFACES:
            raise ValueError(
                f"{v!r} is a forbidden interface. "
                "Do not use uplinks (ethernet-1/51, ethernet-1/52), system0, or mgmt0."
            )
        if not re.match(r"^ethernet-1/[1-4]$", v):
            raise ValueError(
                f"{v!r} is not a valid access port. "
                "Only ethernet-1/1 through ethernet-1/4 are permitted."
            )
        return v


def _validate_provision_intent(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    target_nodes: dict[str, str] | None = None,
) -> "str | None":
    """
    Validate provisioning parameters before any gNMI SET is attempted.

    Layer 1 — Pydantic static checks (no network calls):
        Instantiates _ProvisionIntent. If any field is invalid, Pydantic
        collects ALL errors and raises ValidationError. All problems are
        returned in one error string so the LLM can fix everything at once.

    Layer 2 — Dynamic checks (gNMI GET, target leaf nodes):
        - No network-instance already named service_name
        - No subinterface with index vlan_id already on interface_name

    Returns None on success, or an error string describing all failures.
    """
    # --- Layer 1: Pydantic static validation ---
    try:
        _ProvisionIntent(
            service_name=service_name,
            vni=vni,
            evi=evi,
            interface_name=interface_name,
            vlan_id=vlan_id,
        )
    except ValidationError as e:
        messages = []
        for err in e.errors():
            field = err["loc"][0] if err["loc"] else "unknown"
            messages.append(f"  - {field}: {err['msg']}")
        return "Validation error(s):\n" + "\n".join(messages)

    nodes_to_check = target_nodes if target_nodes is not None else NODES

    # --- Layer 2: Dynamic conflict detection via gNMI GET ---
    for host in nodes_to_check:
        # Check: network-instance with this name already exists?
        gc = _make_gc(host)
        with _suppress_output():
            existing_ni = get_path(gc, f"/network-instance[name={service_name}]")
        if existing_ni is not None:
            return (
                f"Conflict error: a network-instance named {service_name!r} already exists "
                f"on {host}. Choose a different service_name or delete the existing service first."
            )

        # Check: vlan_id already used as a subinterface index on interface_name?
        gc = _make_gc(host)
        with _suppress_output():
            existing_subif = get_path(
                gc, f"/interface[name={interface_name}]/subinterface[index={vlan_id}]"
            )
        if existing_subif is not None:
            return (
                f"Conflict error: subinterface index {vlan_id} already exists on "
                f"{interface_name} of {host}. "
                "Choose a different vlan_id. Call list_interfaces() to see which VLAN IDs are in use."
            )

    return None


# ---------------------------------------------------------------------------
# Tool functions
# ---------------------------------------------------------------------------

def list_nodes() -> str:
    """
    Return the SR Linux leaf nodes available in the topology.

    Reads the containerlab YAML at startup so the list always reflects
    the declared topology, not runtime state.

    Returns:
        A formatted string listing each node's hostname and RD suffix.
    """
    lines = [f"  • {host} (RD suffix: {rd})" for host, rd in NODES.items()]
    return "Available leaf nodes:\n" + "\n".join(lines)


def list_interfaces(nodes: list[str] | None = None) -> str:
    """
    List all interfaces and their subinterfaces on the specified leaf nodes.

    Queries /interface on the selected leaves to show what interfaces exist
    and which VLAN IDs (subinterfaces) are already in use.
    Call this before provisioning to choose an available interface and VLAN ID.

    Args:
        nodes: Optional list of node hostnames to query (e.g. ["clab-evpn-leaf1"]).
               If omitted, all nodes in the topology are queried.

    Returns:
        A JSON-formatted string with interface data from each node.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = {}
    for host in target_nodes:
        gc = _make_gc(host)
        with _suppress_output():
            interfaces = get_path(gc, "/interface[name=ethernet-1/*]/name")
            subinterfaces = get_path(gc, "/interface[name=ethernet-1/*]/subinterface[index=*]/vlan/encap/single-tagged/vlan-id")
        results[host] = {
            "interfaces": interfaces if interfaces is not None else "error retrieving interfaces",
            "subinterfaces": subinterfaces if subinterfaces is not None else "error retrieving subinterfaces",
        }
    return json.dumps(results, indent=2)


def provision_mac_vrf(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """
    Provision an EVPN MAC-VRF service on the specified leaf nodes.

    Creates a bridged subinterface on the specified access interface, a VXLAN
    tunnel interface, and a MAC-VRF network instance with BGP-EVPN and BGP-VPN
    control plane on each target leaf node via gNMI.

    Args:
        service_name: Human-readable name for the MAC-VRF (e.g. "MAC-VRF 100").
        vni: VXLAN Network Identifier (e.g. 100). Also used as vxlan-interface index.
        evi: EVPN Instance identifier (e.g. 100). Used for EVI, RD, and RT.
        interface_name: Access interface to attach to the MAC-VRF (e.g. "ethernet-1/1").
                        Call list_interfaces() first to see available interfaces.
        vlan_id: VLAN ID for the bridged subinterface (e.g. 100). Also used as
                 the subinterface index. Must not conflict with existing subinterfaces.
        nodes: Optional list of node hostnames to provision on (e.g. ["clab-evpn-leaf1",
               "clab-evpn-leaf3"]). If omitted, all nodes in the topology are provisioned.

    Returns:
        A string summarising per-node provisioning results (success or failure).
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    # Validate intent before touching the network.
    error = _validate_provision_intent(
        service_name=service_name,
        vni=vni,
        evi=evi,
        interface_name=interface_name,
        vlan_id=vlan_id,
        target_nodes=target_nodes,
    )
    if error is not None:
        return error

    results = []
    vxlan_iface_name = f"vxlan0.{vni}"
    subif_name = f"{interface_name}.{vlan_id}"

    for host, rd_suffix in target_nodes.items():
        rd = f"{evi}:{rd_suffix}"
        rt = f"target:65000:{evi}"

        # Step 1: Enable vlan-tagging on the access interface and create the
        # bridged subinterface with the requested VLAN ID.
        gc1 = _make_gc(host)
        iface_path = f"/interface[name={interface_name}]"
        iface_value = {
            "admin-state": "enable",
            "vlan-tagging": True,
            "subinterface": [{
                "index": vlan_id,
                "type": "bridged",
                "admin-state": "enable",
                "vlan": {
                    "encap": {
                        "single-tagged": {"vlan-id": vlan_id}
                    }
                },
            }],
        }
        with _suppress_output():
            r1 = set_path(gc1, iface_path, iface_value, operation="update")

        # Step 2: Create the vxlan-interface under tunnel-interface vxlan0
        gc2 = _make_gc(host)
        vxlan_path = f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]"
        vxlan_value = {
            "index": vni,
            "type": "bridged",
            "ingress": {"vni": vni},
        }
        with _suppress_output():
            r2 = set_path(gc2, vxlan_path, vxlan_value, operation="update")

        # Step 3: Create the MAC-VRF network-instance with the access interface
        # and the vxlan-interface attached.
        gc3 = _make_gc(host)
        ni_path = f"/network-instance[name={service_name}]"
        ni_value = {
            "name": service_name,
            "type": "mac-vrf",
            "interface": [{"name": subif_name}],
            "vxlan-interface": [{"name": vxlan_iface_name}],
            "protocols": {
                "bgp-evpn": {
                    "bgp-instance": [{
                        "id": 1,
                        "admin-state": "enable",
                        "evi": evi,
                        "vxlan-interface": vxlan_iface_name,
                        "ecmp": 2,
                    }]
                },
                "bgp-vpn": {
                    "bgp-instance": [{
                        "id": 1,
                        "route-distinguisher": {"rd": rd},
                        "route-target": {
                            "export-rt": rt,
                            "import-rt": rt,
                        },
                    }]
                },
            },
        }
        with _suppress_output():
            r3 = set_path(gc3, ni_path, ni_value, operation="update")

        if r1 and r2 and r3:
            results.append(
                f"{host}: SUCCESS — {service_name} (VNI={vni}, EVI={evi}, "
                f"iface={subif_name}, RD={rd}, RT={rt}) provisioned."
            )
        else:
            results.append(
                f"{host}: PARTIAL FAILURE — "
                f"subinterface={'OK' if r1 else 'FAIL'}, "
                f"vxlan-interface={'OK' if r2 else 'FAIL'}, "
                f"network-instance={'OK' if r3 else 'FAIL'}."
            )

    return "\n".join(results)


def get_mac_vrf_status(service_name: str, nodes: list[str] | None = None) -> str:
    """
    Retrieve the current configuration of a MAC-VRF from the specified leaf nodes.

    Queries the network-instance for the named MAC-VRF on the target nodes via gNMI GET.

    Args:
        service_name: The MAC-VRF name to query (e.g. "MAC-VRF 100").
        nodes: Optional list of node hostnames to query (e.g. ["clab-evpn-leaf1"]).
               If omitted, all nodes in the topology are queried.

    Returns:
        A JSON-formatted string with the config data from each node,
        or an error message if the service is not found.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = {}
    for host in target_nodes:
        gc = _make_gc(host)
        path = f"/network-instance[name={service_name}]"
        with _suppress_output():
            data = get_path(gc, path)
        results[host] = data if data is not None else "NOT FOUND or error"

    return json.dumps(results, indent=2)


def delete_mac_vrf(
    service_name: str,
    vni: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """
    Delete an EVPN MAC-VRF service from the specified leaf nodes.

    Deletion order matters: the network-instance is removed first (releasing
    references), then the vxlan-interface, then the access subinterface.

    Args:
        service_name: The MAC-VRF name to delete (e.g. "MAC-VRF 100").
        vni: The VXLAN Network Identifier used when provisioning (e.g. 100).
        interface_name: The access interface whose subinterface was attached
                        (e.g. "ethernet-1/1").
        vlan_id: The VLAN ID / subinterface index that was provisioned (e.g. 100).
        nodes: Optional list of node hostnames to delete from (e.g. ["clab-evpn-leaf1"]).
               If omitted, all nodes in the topology are targeted.

    Returns:
        A string summarising the deletion result for each node.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = []

    for host in target_nodes:
        # Step 1: Delete network-instance first — holds references to both
        # the vxlan-interface and the access subinterface.
        gc1 = _make_gc(host)
        ni_path = f"/network-instance[name={service_name}]"
        with _suppress_output():
            r1 = set_path(gc1, ni_path, None, operation="delete")

        # Step 2: Delete the vxlan tunnel interface.
        gc2 = _make_gc(host)
        vxlan_path = f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]"
        with _suppress_output():
            r2 = set_path(gc2, vxlan_path, None, operation="delete")

        # Step 3: Delete the bridged subinterface on the access interface.
        gc3 = _make_gc(host)
        subif_path = f"/interface[name={interface_name}]/subinterface[index={vlan_id}]"
        with _suppress_output():
            r3 = set_path(gc3, subif_path, None, operation="delete")

        if r1 and r2 and r3:
            results.append(f"{host}: SUCCESS — {service_name} deleted.")
        else:
            results.append(
                f"{host}: PARTIAL FAILURE — "
                f"network-instance={'OK' if r1 else 'FAIL'}, "
                f"vxlan-interface={'OK' if r2 else 'FAIL'}, "
                f"subinterface={'OK' if r3 else 'FAIL'}."
            )

    return "\n".join(results)


# ---------------------------------------------------------------------------
# Agent definition
# ---------------------------------------------------------------------------

root_agent = Agent(
    model=LiteLlm(model="gpt-4.1-nano"),
    name=AGENT_NAME,
    description="AI agent for provisioning EVPN MAC-VRF services on Nokia SRLinux leaf nodes via gNMI.",
    instruction="""You are an EVPN network provisioning assistant for a Nokia SRLinux Containerlab topology.

The topology has up to four leaf nodes (leaf1–leaf4). The underlay (eBGP) and overlay
(EVPN iBGP via spine route-reflectors) are already operational.

Tools available:
- list_nodes()
    Lists all SR Linux leaf nodes discovered from the topology YAML, with their RD suffixes.
- list_interfaces(nodes=None)
    Lists all interfaces and their existing subinterfaces/VLAN IDs on the specified leaves.
    Pass a list of hostnames to limit the query; omit to query all nodes.
- provision_mac_vrf(service_name, vni, evi, interface_name, vlan_id, nodes=None)
    Creates a MAC-VRF EVPN service on the specified leaf nodes (default: all nodes).
    Configures a bridged subinterface on the access interface (with the given VLAN ID),
    a VXLAN tunnel interface, and a network-instance with BGP-EVPN and BGP-VPN.
- get_mac_vrf_status(service_name, nodes=None)
    Reads the current MAC-VRF configuration from the specified leaves via gNMI GET.
- delete_mac_vrf(service_name, vni, interface_name, vlan_id, nodes=None)
    Removes the MAC-VRF network-instance, vxlan tunnel interface, and access
    subinterface from the specified leaves.

Node selection rules:
- If the user specifies particular leaves (e.g. "on leaf1 and leaf3"), pass
  nodes=["clab-evpn-leaf1", "clab-evpn-leaf3"] to the relevant tool.
- If the user says "all leaves" or does not mention specific nodes, omit the nodes
  parameter (or pass None) so all topology nodes are used.
- Call list_nodes() if the user asks which nodes are available.

Provisioning workflow — follow these steps every time:
1. Determine the target nodes from the user's request (see node selection rules above).
2. Call list_interfaces(nodes=<target>) to inspect the selected nodes.
3. From the results, choose:
   - interface_name: pick a downlink access interface (e.g. ethernet-1/1). Avoid uplink
     interfaces (ethernet-1/51, ethernet-1/52) and system0.
   - vlan_id: pick the lowest integer >= 2 that is NOT already used as a subinterface
     index on that interface. Use the same vlan_id on all target nodes.
   - evi and vni: use the same value as vlan_id unless the user specifies otherwise.
   - service_name: derive from what the user described (e.g. "MAC-VRF 100").
4. Call provision_mac_vrf() with the chosen values and the target nodes list.
5. Call get_mac_vrf_status() to confirm the service is active.
6. Always finish by printing this exact summary block:

   Service provisioned successfully
   ─────────────────────────────────────────
   MAC-VRF name  : <service_name>
   Interface     : <interface_name>
   Subinterface  : <interface_name>.<vlan_id>
   VLAN ID       : <vlan_id>
   VNI / EVI     : <vni>
   Nodes         : <comma-separated list of provisioned nodes>
   ─────────────────────────────────────────

Deletion workflow:
1. Call get_mac_vrf_status() to confirm the service exists and retrieve its parameters.
2. Call delete_mac_vrf() with the correct vni, interface_name, vlan_id, and nodes.
3. Report the outcome.

General rules:
- Do NOT ask the user for interface, vlan_id, evi, or vni — choose them automatically.
- Only ask the user for the service name or description if it is not clear from context.
- Use the same integer value for vni and evi.
- Report any failure clearly and per node.
""",
    tools=[list_nodes, list_interfaces, provision_mac_vrf, get_mac_vrf_status, delete_mac_vrf],
)


# ---------------------------------------------------------------------------
# Runner harness — follows the same pattern as my_agent/agent.py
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
    print("EVPN Provisioning Agent")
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
