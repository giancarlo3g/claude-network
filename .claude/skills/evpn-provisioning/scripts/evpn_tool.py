#!/usr/bin/env python3
"""EVPN Provisioning CLI Tool for Nokia SR Linux nodes.

Self-contained CLI wrapper for managing EVPN MAC-VRF services via gNMI.
Run from the repository root so the containerlab topology YAML can be found.

Usage:
    uv run --project python-agent python scripts/evpn_tool.py <subcommand> [options]

Subcommands:
    list-nodes
    list-interfaces [--nodes node1,node2]
    validate  --service-name N --vni N --evi N --interface I --vlan-id N [--nodes ...]
    provision --service-name N --vni N --evi N --interface I --vlan-id N [--nodes ...]
    status    --service-name N [--nodes ...]
    delete    --service-name N --vni N --interface I --vlan-id N [--nodes ...]
"""

import argparse
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, ValidationError
from pygnmi.client import gNMIclient


# ---------------------------------------------------------------------------
# Node registry — dynamically discovered from the containerlab topology YAML
# ---------------------------------------------------------------------------

def _find_topology_file() -> Path:
    """Search upward from cwd for containerlab/nokia-evpn.clab.yml."""
    for parent in [Path.cwd()] + list(Path.cwd().parents):
        candidate = parent / "containerlab" / "nokia-evpn.clab.yml"
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        "Could not find containerlab/nokia-evpn.clab.yml. "
        "Run this script from within the claude-network repository."
    )


def _load_nodes_from_topology() -> dict[str, str]:
    """Parse the containerlab YAML and return {fqdn: rd_suffix} for SR Linux leaf nodes."""
    topo_file = _find_topology_file()
    with open(topo_file) as f:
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
        rd_suffix = str(10 + leaf_num)  # leaf1→"11", leaf2→"12", ...
        nodes_dict[fqdn] = rd_suffix
    return nodes_dict


NODES = _load_nodes_from_topology()

GNMI_PORT = 57400
GNMI_USER = "admin"


def _make_gc(host: str) -> gNMIclient:
    """
    Create a fresh gNMIclient for the given host.

    A new client must be created before every call to get_path / set_path
    because pygnmi opens and closes the gRPC channel inside `with gc:`,
    consuming the client object.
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
    """Suppress verbose stdout from pygnmi."""
    with contextlib.redirect_stdout(io.StringIO()):
        yield


# ---------------------------------------------------------------------------
# gNMI helpers (inlined from src/gnmi_srlinux.py)
# ---------------------------------------------------------------------------

def _get_path(gc: gNMIclient, path: str, encoding: str = "json_ietf"):
    """One-shot gNMI GET. Returns the value dict or None on failure/not-found."""
    with gc:
        try:
            result = gc.get(path=[path], encoding=encoding)
            if result:
                for notif in result.get("notification", []):
                    for update in notif.get("update", []):
                        val = update.get("val")
                        if val is not None:
                            return val
            return None
        except Exception:
            return None


def _set_path(gc: gNMIclient, path: str, value, operation: str = "update", encoding: str = "json_ietf"):
    """gNMI SET (update/replace/delete). Returns the response dict or None on failure."""
    with gc:
        # For primitive (non-dict) values, promote path to parent and wrap in a dict.
        if operation != "delete" and not isinstance(value, dict):
            path_parts = path.rstrip("/").split("/")
            leaf_name = path_parts[-1].split("[")[0]
            value = {leaf_name: value}
            path = "/".join(path_parts[:-1])
            if operation == "replace":
                operation = "update"

        try:
            if operation == "update":
                result = gc.set(update=[(path, value)], encoding=encoding)
            elif operation == "replace":
                result = gc.set(replace=[(path, value)], encoding=encoding)
            elif operation == "delete":
                result = gc.set(delete=[path])
            else:
                return None
            return result if result else None
        except Exception:
            return None


# ---------------------------------------------------------------------------
# Intent validator
# ---------------------------------------------------------------------------

_FORBIDDEN_INTERFACES = {"ethernet-1/51", "ethernet-1/52", "system0", "mgmt0"}


class _ProvisionIntent(BaseModel):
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


# ---------------------------------------------------------------------------
# Tool functions
# ---------------------------------------------------------------------------

def list_nodes() -> str:
    """Return all SR Linux leaf nodes discovered from the topology YAML."""
    lines = [f"  * {host} (RD suffix: {rd})" for host, rd in NODES.items()]
    return "Available leaf nodes:\n" + "\n".join(lines)


def list_interfaces(nodes: list[str] | None = None) -> str:
    """List interfaces and existing subinterfaces/VLAN IDs on the specified leaf nodes."""
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = {}
    for host in target_nodes:
        with _suppress_output():
            interfaces = _get_path(_make_gc(host), "/interface[name=ethernet-1/*]/name")
            subinterfaces = _get_path(
                _make_gc(host),
                "/interface[name=ethernet-1/*]/subinterface[index=*]/vlan/encap/single-tagged/vlan-id",
            )
        results[host] = {
            "interfaces": interfaces if interfaces is not None else "error retrieving interfaces",
            "subinterfaces": subinterfaces if subinterfaces is not None else "error retrieving subinterfaces",
        }
    return json.dumps(results, indent=2)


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

    Layer 1 — static: field ranges, interface name format, forbidden interfaces.
    Layer 2 — dynamic: no conflicting network-instance name, no duplicate VLAN ID.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    # Layer 1: Pydantic static validation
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

    # Layer 2: Dynamic conflict detection via gNMI GET
    for host in target_nodes:
        with _suppress_output():
            existing_ni = _get_path(_make_gc(host), f"/network-instance[name={service_name}]")
        if existing_ni is not None:
            return (
                f"Conflict error: a network-instance named {service_name!r} already exists "
                f"on {host}. Choose a different service_name or delete the existing service first."
            )

        with _suppress_output():
            existing_subif = _get_path(
                _make_gc(host),
                f"/interface[name={interface_name}]/subinterface[index={vlan_id}]",
            )
        if existing_subif is not None:
            return (
                f"Conflict error: subinterface index {vlan_id} already exists on "
                f"{interface_name} of {host}. "
                "Choose a different vlan_id. Call list-interfaces to see which VLAN IDs are in use."
            )

    return "OK"


def _rollback_mac_vrf(host: str, service_name: str, vni: int, interface_name: str, vlan_id: int) -> None:
    """Best-effort rollback of a partially provisioned MAC-VRF on a single node."""
    with _suppress_output():
        _set_path(_make_gc(host), f"/network-instance[name={service_name}]", None, operation="delete")
        _set_path(_make_gc(host), f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]", None, operation="delete")
        _set_path(_make_gc(host), f"/interface[name={interface_name}]/subinterface[index={vlan_id}]", None, operation="delete")


def provision_mac_vrf(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """
    Provision an EVPN MAC-VRF service on the specified leaf nodes via gNMI SET.

    Creates: bridged subinterface + VXLAN tunnel interface + MAC-VRF network-instance
    with BGP-EVPN and BGP-VPN. Rolls back all nodes if any node fails.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    subif_name = f"{interface_name}.{vlan_id}"
    vxlan_iface_name = f"vxlan0.{vni}"

    iface_path = f"/interface[name={interface_name}]"
    iface_value = {
        "admin-state": "enable",
        "vlan-tagging": True,
        "subinterface": [{
            "index": vlan_id,
            "type": "bridged",
            "admin-state": "enable",
            "vlan": {"encap": {"single-tagged": {"vlan-id": vlan_id}}},
        }],
    }

    vxlan_path = f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]"
    vxlan_value = {
        "index": vni,
        "type": "bridged",
        "ingress": {"vni": vni},
    }

    # Phase 1: attempt provisioning on every node
    node_results: dict[str, dict] = {}
    for host, rd_suffix in target_nodes.items():
        rd = f"{evi}:{rd_suffix}"
        rt = f"target:65000:{evi}"

        with _suppress_output():
            r1 = _set_path(_make_gc(host), iface_path, iface_value, operation="update")
            r2 = _set_path(_make_gc(host), vxlan_path, vxlan_value, operation="update")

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
            r3 = _set_path(_make_gc(host), ni_path, ni_value, operation="update")

        node_results[host] = {"r1": r1, "r2": r2, "r3": r3, "rd": rd, "rt": rt}

    # Phase 2: if any node failed, roll back all nodes that had partial changes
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

    # All nodes succeeded
    results = []
    for host, r in node_results.items():
        results.append(
            f"{host}: SUCCESS — {service_name} (VNI={vni}, EVI={evi}, "
            f"iface={subif_name}, RD={r['rd']}, RT={r['rt']}) provisioned."
        )
    return "\n".join(results)


def get_mac_vrf_status(service_name: str, nodes: list[str] | None = None) -> str:
    """Read the current MAC-VRF configuration from the specified leaves via gNMI GET."""
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = {}
    for host in target_nodes:
        with _suppress_output():
            data = _get_path(_make_gc(host), f"/network-instance[name={service_name}]")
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

    Deletion order: network-instance first (releases references),
    then vxlan-interface, then the access subinterface.
    """
    target_nodes = {h: r for h, r in NODES.items() if nodes is None or h in nodes}
    if not target_nodes:
        return f"Error: none of the requested nodes {nodes} are in the topology."

    results = []
    for host in target_nodes:
        with _suppress_output():
            r1 = _set_path(_make_gc(host), f"/network-instance[name={service_name}]", None, operation="delete")
            r2 = _set_path(_make_gc(host), f"/tunnel-interface[name=vxlan0]/vxlan-interface[index={vni}]", None, operation="delete")
            r3 = _set_path(_make_gc(host), f"/interface[name={interface_name}]/subinterface[index={vlan_id}]", None, operation="delete")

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
# CLI
# ---------------------------------------------------------------------------

def _parse_nodes(nodes_str: str | None) -> list[str] | None:
    if not nodes_str:
        return None
    return [n.strip() for n in nodes_str.split(",") if n.strip()]


def main():
    parser = argparse.ArgumentParser(
        description="EVPN MAC-VRF provisioning CLI for Nokia SR Linux nodes."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # list-nodes
    sub.add_parser("list-nodes", help="List all SR Linux leaf nodes.")

    # list-interfaces
    p = sub.add_parser("list-interfaces", help="List interfaces and VLAN IDs on leaves.")
    p.add_argument("--nodes", help="Comma-separated hostnames (default: all leaves).")

    # validate
    p = sub.add_parser("validate", help="Validate MAC-VRF parameters (no changes made).")
    p.add_argument("--service-name", required=True)
    p.add_argument("--vni", type=int, required=True)
    p.add_argument("--evi", type=int, required=True)
    p.add_argument("--interface", required=True, dest="interface_name")
    p.add_argument("--vlan-id", type=int, required=True)
    p.add_argument("--nodes", help="Comma-separated hostnames (default: all leaves).")

    # provision
    p = sub.add_parser("provision", help="Create a MAC-VRF EVPN service.")
    p.add_argument("--service-name", required=True)
    p.add_argument("--vni", type=int, required=True)
    p.add_argument("--evi", type=int, required=True)
    p.add_argument("--interface", required=True, dest="interface_name")
    p.add_argument("--vlan-id", type=int, required=True)
    p.add_argument("--nodes", help="Comma-separated hostnames (default: all leaves).")

    # status
    p = sub.add_parser("status", help="Get current MAC-VRF config from leaves.")
    p.add_argument("--service-name", required=True)
    p.add_argument("--nodes", help="Comma-separated hostnames (default: all leaves).")

    # delete
    p = sub.add_parser("delete", help="Remove a MAC-VRF service from leaves.")
    p.add_argument("--service-name", required=True)
    p.add_argument("--vni", type=int, required=True)
    p.add_argument("--interface", required=True, dest="interface_name")
    p.add_argument("--vlan-id", type=int, required=True)
    p.add_argument("--nodes", help="Comma-separated hostnames (default: all leaves).")

    args = parser.parse_args()
    nodes = _parse_nodes(getattr(args, "nodes", None))

    if args.cmd == "list-nodes":
        print(list_nodes())

    elif args.cmd == "list-interfaces":
        print(list_interfaces(nodes))

    elif args.cmd == "validate":
        print(validate_provision_intent(
            args.service_name, args.vni, args.evi,
            args.interface_name, args.vlan_id, nodes,
        ))

    elif args.cmd == "provision":
        print(provision_mac_vrf(
            args.service_name, args.vni, args.evi,
            args.interface_name, args.vlan_id, nodes,
        ))

    elif args.cmd == "status":
        print(get_mac_vrf_status(args.service_name, nodes))

    elif args.cmd == "delete":
        print(delete_mac_vrf(
            args.service_name, args.vni,
            args.interface_name, args.vlan_id, nodes,
        ))


if __name__ == "__main__":
    main()
