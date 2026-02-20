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
        if not re.match(r"^ethernet-1/([1-9]|[1-4][0-9]|5[0-8])$", v):
            raise ValueError(
                f"{v!r} is not a valid access port. "
                "Only ethernet-1/1 through ethernet-1/58 are permitted."
            )
        return v


def validate_provision_intent(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """
    Validate MAC-VRF provisioning parameters without making any changes.

    Runs two layers of checks:
      Layer 1 — static (no network): field ranges, interface name format, forbidden interfaces.
      Layer 2 — dynamic (gNMI GET): no existing network-instance with service_name,
                no existing subinterface with vlan_id on interface_name.

    Always call this before provision_mac_vrf() and fix any reported errors first.

    Args:
        service_name: Proposed MAC-VRF name.
        vni: VXLAN Network Identifier.
        evi: EVPN Instance identifier.
        interface_name: Access interface (e.g. "ethernet-1/1").
        vlan_id: VLAN ID / subinterface index.
        nodes: Optional list of node hostnames to check. Defaults to all topology nodes.

    Returns:
        "OK" if all checks pass, or an error string describing every problem found.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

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

    # --- Layer 2: Dynamic conflict detection via gNMI GET ---
    for host in target_nodes:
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

    return "OK"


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


def _rollback_mac_vrf(
    host: str,
    service_name: str,
    vni: int,
    interface_name: str,
    vlan_id: int,
) -> None:
    """Best-effort rollback of a partially provisioned MAC-VRF on a single node."""
    gc1 = _make_gc(host)
    with _suppress_output():
        set_path(gc1, f"/network-instance[name={service_name}]", None, operation="delete")
    gc2 = _make_gc(host)
    with _suppress_output():
        set_path(gc2, f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]", None, operation="delete")
    gc3 = _make_gc(host)
    with _suppress_output():
        set_path(gc3, f"/interface[name={interface_name}]/subinterface[index={vlan_id}]", None, operation="delete")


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

    vxlan_iface_name = f"vxlan0.{vni}"
    subif_name = f"{interface_name}.{vlan_id}"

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
    vxlan_path = f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]"
    vxlan_value = {
        "index": vni,
        "type": "bridged",
        "ingress": {"vni": vni},
    }

    # Phase 1: attempt provisioning on every node and collect results.
    node_results: dict[str, dict] = {}
    for host, rd_suffix in target_nodes.items():
        rd = f"{evi}:{rd_suffix}"
        rt = f"target:65000:{evi}"

        gc1 = _make_gc(host)
        with _suppress_output():
            r1 = set_path(gc1, iface_path, iface_value, operation="update")

        gc2 = _make_gc(host)
        with _suppress_output():
            r2 = set_path(gc2, vxlan_path, vxlan_value, operation="update")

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

        node_results[host] = {"r1": r1, "r2": r2, "r3": r3, "rd": rd, "rt": rt}

    # Phase 2: if any node failed, roll back all nodes that had partial changes.
    failed = {h: r for h, r in node_results.items() if not (r["r1"] and r["r2"] and r["r3"])}
    if failed:
        rolled_back = []
        for host, r in node_results.items():
            if r["r1"] or r["r2"] or r["r3"]:
                _rollback_mac_vrf(host, service_name, vni, interface_name, vlan_id)
                rolled_back.append(host)

        lines = []
        for host, r in node_results.items():
            lines.append(
                f"{host}: {'FAILED' if host in failed else 'rolled back'} — "
                f"subinterface={'OK' if r['r1'] else 'FAIL'}, "
                f"vxlan-interface={'OK' if r['r2'] else 'FAIL'}, "
                f"network-instance={'OK' if r['r3'] else 'FAIL'}."
            )
        rollback_note = (
            f"All changes rolled back on: {', '.join(rolled_back)}."
            if rolled_back else "No rollback needed."
        )
        return (
            "ERROR: Provisioning failed — no service was created.\n"
            + "\n".join(lines) + "\n" + rollback_note
        )

    # All nodes succeeded.
    results = []
    for host, r in node_results.items():
        results.append(
            f"{host}: SUCCESS — {service_name} (VNI={vni}, EVI={evi}, "
            f"iface={subif_name}, RD={r['rd']}, RT={r['rt']}) provisioned."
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

The underlay (eBGP) and overlay (EVPN iBGP via spine route-reflectors) are already operational.

Tools available:
- list_nodes()
    Lists all SR Linux leaf nodes discovered from the topology YAML, with their RD suffixes.
- list_interfaces(nodes=None)
    Lists all interfaces and their existing subinterfaces/VLAN IDs on the specified leaves.
    Pass a list of hostnames to limit the query; omit to query all nodes.
- validate_provision_intent(service_name, vni, evi, interface_name, vlan_id, nodes=None)
    Validates all MAC-VRF parameters without making any changes. Returns "OK" or an
    error string. MUST be called before provision_mac_vrf().
- provision_mac_vrf(service_name, vni, evi, interface_name, vlan_id, nodes=None)
    Creates a MAC-VRF EVPN service on the specified leaf nodes (default: all nodes).
    Configures a bridged subinterface on the access interface (with the given VLAN ID),
    a VXLAN tunnel interface, and a network-instance with BGP-EVPN and BGP-VPN.
- get_mac_vrf_status(service_name, nodes=None)
    Reads the current MAC-VRF configuration from the specified leaves via gNMI GET.
- delete_mac_vrf(service_name, vni, interface_name, vlan_id, nodes=None)
    Removes the MAC-VRF network-instance, vxlan tunnel interface, and access
    subinterface from the specified leaves.

Interface selection:
- If user specifies an interface as e-1/12 assume it is ethernet-1/12. Similar for e-1/1 → ethernet-1/1, etc.
- Only ethernet-1/1 through ethernet-1/58 are valid.

Node selection:
- If the user specifies particular leaves (e.g. "on leaf1 and leaf3"), pass
  nodes=["clab-evpn-leaf1", "clab-evpn-leaf3"] to the relevant tool.
- If the user says "all leaves" or does not mention specific nodes, omit nodes so all
  topology nodes are used.
- Call list_nodes() if the user asks which nodes are available.

Provisioning workflow:
1. Determine the service parameters from the user's request:
   - service_name: derive from what the user described (e.g. "MAC-VRF-100").
   - interface_name: always consider user input and do not default to any available interface.
     If the user does not specify an interface, call list_interfaces() and let the user choose one.
   - vlan_id, vni, evi: use the value the user provides, or pick 2 if unspecified.
2. Call validate_provision_intent() with the chosen values.
   - If it returns an error about the interface, call list_interfaces() to find a valid one
     and propose it to the user.
   - If it reports a vlan_id conflict, call list_interfaces() to find a free VLAN ID and retry.
   - Do NOT call provision_mac_vrf() until validate_provision_intent() returns "OK" for all nodes.
3. Call provision_mac_vrf() with the validated values.
4. Call get_mac_vrf_status() to confirm the service is active.
5. Always finish by printing this exact summary block:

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
    tools=[list_nodes, list_interfaces, validate_provision_intent, provision_mac_vrf, get_mac_vrf_status, delete_mac_vrf],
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
