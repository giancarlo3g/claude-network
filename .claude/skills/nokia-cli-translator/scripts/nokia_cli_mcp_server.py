#!/usr/bin/env python3
"""MCP server (stdio) that exposes Nokia CLI translator tools for Claude Code.

Thin wrapper around nokia_cli_translator.py — all business logic lives there.

Registration in .mcp.json:
  {
    "mcpServers": {
      "nokia-cli-translator": {
        "command": "uv",
        "args": ["run", "python", ".claude/skills/nokia-cli-translator/scripts/nokia_cli_mcp_server.py"],
        "cwd": "/home/giancarlo3g/claude-network"
      }
    }
  }
"""

import sys
from pathlib import Path

# Import all logic from the existing CLI tool — no duplication
sys.path.insert(0, str(Path(__file__).parent))
from nokia_cli_translator import cmd_list_nodes, cmd_execute_command

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("nokia-cli-translator")


@mcp.tool()
def nokia_list_nodes() -> str:
    """List all nodes discovered from the topology YAML, with their OS type (srlinux or sros)."""
    return cmd_list_nodes()


@mcp.tool()
def nokia_execute_command(
    command: str,
    node: str,
    network_instance: str = "default",
) -> str:
    """Fetch live gNMI state for a CLI command and return raw JSON for formatting.

    The returned JSON contains node, node_os, target_format, fields_hint, and data keys.
    Use fields_hint and the example files in scripts/sros_output_examples/ to render
    the final CLI output in the target format.

    Args:
        command: CLI command to execute, e.g. "show router bgp summary" or
                 "show network-instance default protocols bgp neighbor *".
                 Must match a command string defined in scripts/commands.yaml.
        node: Node FQDN or short name, e.g. "leaf1", "dcgw1",
              "clab-evpn-leaf1".
        network_instance: Network-instance / router context (default: "default",
                          SROS equivalent: "Base").
    """
    return cmd_execute_command(command, node, network_instance)


if __name__ == "__main__":
    mcp.run()  # stdio transport — Claude Code manages the process lifecycle
