# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Overview

This repository automates Nokia SR Linux network operations using Claude Code skills backed by gNMI. The topology is a Clos fabric: 2 SR Linux spines, 4 SR Linux leaves, 2 SROS DCGWs, and 2 Linux clients — all deployed via Containerlab with eBGP underlay and EVPN iBGP overlay pre-configured.

## Environment Setup

Python dependencies are managed with [uv](https://docs.astral.sh/uv/). The virtual environment is at `.venv/`.

```bash
uv sync          # install dependencies
```

Credentials are set via environment variables (copy `.env_example` to `.env`):
- `SRL_PASSWORD` — SR Linux gNMI password (default: `NokiaSrl1!`)
- `SROS_PASSWORD` — SROS gNMI password (default: `NokiaSros1!`)

## Containerlab Topology

```bash
cd containerlab
containerlab deploy     # start the lab
containerlab destroy    # tear it down
```

Topology file: `containerlab/nokia-evpn.clab.yml`

Node access:
```bash
ssh admin@clab-evpn-leaf1        # SR Linux leaves/spines
ssh admin@clab-evpn-dcgw1        # SROS DCGWs
docker exec -it clab-evpn-client1 bash  # Linux clients (no SSH)
```

## MCP Servers

Both skills expose MCP servers registered in `.mcp.json` at the repository root. Claude Code connects to them automatically — no bash commands needed for skill operations.

```json
{
  "mcpServers": {
    "evpn-provisioning": {
      "command": "uv",
      "args": ["run", "python", ".claude/skills/evpn-provisioning/scripts/evpn_mcp_server.py"],
      "cwd": "/home/giancarlo3g/claude-network"
    },
    "nokia-cli-translator": {
      "command": "uv",
      "args": ["run", "python", ".claude/skills/nokia-cli-translator/scripts/nokia_cli_mcp_server.py"],
      "cwd": "/home/giancarlo3g/claude-network"
    }
  }
}
```

## Claude Code Skills

Skills live in `.claude/skills/` and are invoked by Claude Code based on user intent. Each skill exposes an MCP server (primary) and a CLI script (fallback). CLI scripts must be run from the **repository root**.

### evpn-provisioning

Manages EVPN MAC-VRF services on SR Linux leaf nodes via gNMI.

**MCP tools (primary):** `evpn_list_nodes`, `evpn_list_interfaces`, `evpn_validate`, `evpn_provision`, `evpn_status`, `evpn_delete`

**CLI fallback:**
```bash
uv run python .claude/skills/evpn-provisioning/scripts/evpn_tool.py <subcommand>
```
Subcommands: `list-nodes`, `list-interfaces`, `validate`, `provision`, `status`, `delete`

See `.claude/skills/evpn-provisioning/SKILL.md` for full workflow and parameter rules.

### nokia-cli-translator

Fetches live gNMI state and renders output in the opposite platform's CLI format (SR Linux ↔ SROS).

**MCP tools (primary):** `nokia_list_nodes`, `nokia_execute_command`

**CLI fallback:**
```bash
uv run python .claude/skills/nokia-cli-translator/scripts/nokia_cli_translator.py <subcommand>
```
Subcommands: `list-nodes`, `execute-command --command CMD --node NODE [--network-instance NI]`

Command-to-gNMI-path mappings: `.claude/skills/nokia-cli-translator/scripts/commands.yaml`
Output format examples: `.claude/skills/nokia-cli-translator/scripts/sros_output_examples/`

See `.claude/skills/nokia-cli-translator/SKILL.md` for full workflow.

## Architecture

- **Skills** (`.claude/skills/`) are self-contained Python scripts invoked by Claude Code. Each skill has a `SKILL.md` describing the workflow, a `scripts/` directory with the implementation, and an MCP server that exposes skill operations as tools.
- **MCP servers** are thin wrappers around the CLI scripts — all business logic lives in the CLI scripts. Registered in `.mcp.json`.
- **gNMI transport** uses `pygnmi` on port 57400 with TLS. Credentials default to `admin`/`NokiaSrl1!` for SR Linux and `admin`/`NokiaSros1!` for SROS.
- **Node discovery** is dynamic — both scripts parse `containerlab/nokia-evpn.clab.yml` to build the node registry at runtime. Leaf FQDNs follow the pattern `clab-evpn-leaf{N}`.
- **EVPN provisioning** pushes three config objects per node in order: bridged subinterface → VXLAN tunnel interface → network-instance (with BGP-EVPN/BGP-VPN). Deletion removes them in reverse dependency order. Any failure triggers automatic rollback.
- **CLI translation** renders raw gNMI JSON into formatted CLI output. The `execute-command` subcommand returns JSON with `fields_hint` and `target_format` keys; Claude formats the final output using the example files.
