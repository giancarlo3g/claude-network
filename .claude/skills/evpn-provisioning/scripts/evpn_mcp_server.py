#!/usr/bin/env python3
"""MCP server (stdio) that exposes EVPN provisioning tools for Claude Code.

Thin wrapper around evpn_tool.py — all business logic lives there.

Registration in .claude/settings.json:
  {
    "mcpServers": {
      "evpn-provisioning": {
        "command": "uv",
        "args": ["run", "python", ".claude/skills/evpn-provisioning/scripts/evpn_mcp_server.py"],
        "cwd": "/home/giancarlo3g/claude-network"
      }
    }
  }
"""

import sys
from pathlib import Path

# Import all logic from the existing CLI tool — no duplication
sys.path.insert(0, str(Path(__file__).parent))
from evpn_tool import (
    list_nodes,
    list_interfaces,
    validate_provision_intent,
    provision_mac_vrf,
    get_mac_vrf_status,
    delete_mac_vrf,
)

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("evpn-provisioning")


@mcp.tool()
def evpn_list_nodes() -> str:
    """List all SR Linux leaf nodes discovered from the topology YAML."""
    return list_nodes()


@mcp.tool()
def evpn_list_interfaces(nodes: list[str] | None = None) -> str:
    """List interfaces and existing VLAN IDs on the specified leaf nodes.

    Args:
        nodes: List of node FQDNs (e.g. ["clab-evpn-leaf1"]). Defaults to all leaves.
    """
    return list_interfaces(nodes)


@mcp.tool()
def evpn_validate(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """Validate MAC-VRF provisioning parameters without making any changes.

    Checks field ranges, interface name format, forbidden interfaces, and
    conflicts with existing network-instances and VLAN IDs on each node.

    Args:
        service_name: Name for the MAC-VRF network-instance.
        vni: VXLAN Network Identifier (1–16777215).
        evi: EVPN Instance number (1–65535).
        interface_name: Access port, e.g. "ethernet-1/1" (not uplinks or mgmt).
        vlan_id: VLAN tag (2–4094).
        nodes: List of node FQDNs. Defaults to all leaves.
    """
    return validate_provision_intent(service_name, vni, evi, interface_name, vlan_id, nodes)


@mcp.tool()
def evpn_provision(
    service_name: str,
    vni: int,
    evi: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """Provision an EVPN MAC-VRF service on the specified leaf nodes via gNMI.

    Creates a bridged subinterface, VXLAN tunnel interface, and MAC-VRF
    network-instance with BGP-EVPN and BGP-VPN. Rolls back all nodes if
    any node fails.

    Args:
        service_name: Name for the MAC-VRF network-instance.
        vni: VXLAN Network Identifier (1–16777215).
        evi: EVPN Instance number (1–65535).
        interface_name: Access port, e.g. "ethernet-1/1".
        vlan_id: VLAN tag (2–4094).
        nodes: List of node FQDNs. Defaults to all leaves.
    """
    return provision_mac_vrf(service_name, vni, evi, interface_name, vlan_id, nodes)


@mcp.tool()
def evpn_status(service_name: str, nodes: list[str] | None = None) -> str:
    """Read the current MAC-VRF configuration from the specified leaves via gNMI.

    Args:
        service_name: Name of the MAC-VRF network-instance to inspect.
        nodes: List of node FQDNs. Defaults to all leaves.
    """
    return get_mac_vrf_status(service_name, nodes)


@mcp.tool()
def evpn_delete(
    service_name: str,
    vni: int,
    interface_name: str,
    vlan_id: int,
    nodes: list[str] | None = None,
) -> str:
    """Delete an EVPN MAC-VRF service from the specified leaf nodes via gNMI.

    Removes in dependency order: network-instance → vxlan-interface → subinterface.

    Args:
        service_name: Name of the MAC-VRF network-instance to delete.
        vni: VXLAN Network Identifier used when the service was provisioned.
        interface_name: Access port the service was attached to.
        vlan_id: VLAN tag used by the service.
        nodes: List of node FQDNs. Defaults to all leaves.
    """
    return delete_mac_vrf(service_name, vni, interface_name, vlan_id, nodes)


if __name__ == "__main__":
    mcp.run()  # stdio transport — Claude Code manages the process lifecycle
