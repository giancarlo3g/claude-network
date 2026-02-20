# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This repository automates the provisioning and monitoring of EVPN services on Nokia network devices using AI agents. Two agents are included:

- **`evpn_agent`** — provisions/deletes EVPN MAC-VRF services on SR Linux leaf nodes via gNMI.
- **`sros_cli_agent`** — fetches gNMI state from SR Linux nodes and renders it in SROS-style CLI output format, acting as a CLI translation layer.

Both agents are built with Google ADK + LiteLLM and run against a Containerlab topology.

## Repository Structure

- **`containerlab/`** — Containerlab topology (`nokia-evpn.clab.yml`) and pre-built startup configs for all nodes (2 SROS DCGWs, 2 SR Linux spines, 4 SR Linux leaves, 2 Linux clients). Deploy with `containerlab deploy` from this directory.
- **`python-agent/`** — Python agent project (managed with `uv`). Contains both ADK-based agents and gNMI utility libraries.
  - **`evpn_agent/agent.py`** — Main Google ADK `root_agent` for EVPN provisioning.
  - **`sros_cli_agent/agent.py`** — Google ADK `root_agent` for SROS CLI translation.
  - **`sros_cli_agent/sros_commands.yaml`** — YAML mapping of SROS commands to SR Linux gNMI paths.
  - **`sros_cli_agent/sros_output_examples/`** — Reference SROS CLI output examples used in the system prompt.
  - **`src/gnmi_srlinux.py`** — Interactive gNMI helper library for SR Linux (`get_path`, `set_path`, `sub_path`).
  - **`src/gnmi_sros.py`** — Interactive gNMI helper library for SROS (same API surface, `insecure=True` instead of `skip_verify`).
- **`ollama/`** — Docker Compose setup for a local Ollama instance serving `qwen2.5:7b`.

## Development Setup

This project uses [uv](https://docs.astral.sh/uv/) for Python dependency management (Python ≥ 3.13). No manual `venv` activation is needed — prefix commands with `uv run`.

```bash
cd python-agent
uv sync                  # Install/update dependencies
```

Key dependencies: `google-adk`, `litellm`, `pygnmi`, `pandas`.

## Running the Agents

### EVPN Agent

```bash
cd python-agent
uv run adk run evpn_agent          # interactive ADK CLI session
uv run adk web evpn_agent          # web UI
uv run python -m evpn_agent.agent  # simple interactive CLI loop
```

### SROS CLI Agent

```bash
cd python-agent
uv run adk run sros_cli_agent          # interactive ADK CLI session
uv run adk web sros_cli_agent          # web UI
uv run python -m sros_cli_agent.agent  # simple interactive CLI loop
```

Both agents read credentials from `python-agent/evpn_agent/.env` and `python-agent/sros_cli_agent/.env` respectively (`OPENAI_API_KEY`, `SRL_PASSWORD`).

## Architecture

### evpn_agent

The agent (`evpn_agent/agent.py`) exposes six tools to the LLM:

| Tool | Purpose |
|------|---------|
| `list_nodes()` | Returns all discovered SR Linux leaf nodes with their RD suffixes |
| `list_interfaces(nodes)` | gNMI GET all interfaces/subinterfaces on specified leaves |
| `validate_provision_intent(...)` | Two-layer validation (Pydantic + live gNMI checks) — no changes made |
| `provision_mac_vrf(service_name, vni, evi, interface_name, vlan_id, nodes)` | gNMI SET — creates bridged subinterface + VXLAN tunnel interface + MAC-VRF network-instance; rolls back on failure |
| `get_mac_vrf_status(service_name, nodes)` | gNMI GET the named network-instance from specified leaves |
| `delete_mac_vrf(service_name, vni, interface_name, vlan_id, nodes)` | gNMI DELETE in order: network-instance → vxlan-interface → subinterface |

All tools accept an optional `nodes` parameter (list of hostnames). If omitted the agent operates on all discovered leaves.

**Two-phase provisioning:** `provision_mac_vrf` attempts all gNMI SET operations first; if any node fails it rolls back partial changes on all nodes before returning an error.

**Validation:** `validate_provision_intent` runs before any provisioning:
- Layer 1 (Pydantic): field ranges, interface format, forbidden interfaces (`ethernet-1/51`, `ethernet-1/52`, `system0`, `mgmt0`)
- Layer 2 (live gNMI): no conflicting network-instance name, no duplicate VLAN ID on the target interface

### sros_cli_agent

The agent (`sros_cli_agent/agent.py`) exposes two tools to the LLM:

| Tool | Purpose |
|------|---------|
| `list_nodes()` | Returns all discovered SR Linux nodes (leaves + spines) with FQDN and short names |
| `show_router_bgp_summary(node, network_instance)` | gNMI GET BGP state and render as SROS-style CLI table |

Command-to-path mappings live in `sros_commands.yaml`. SROS router names map to SR Linux network-instances (e.g., `Base` → `default`, `management` → `mgmt`). The agent returns tool output verbatim without paraphrasing.

### gNMI client pattern

Each tool call creates a **new** `gNMIclient` per operation because `pygnmi` opens and closes the gRPC channel inside `with gc:` blocks, consuming the client object. stdout is suppressed during gNMI calls via `_suppress_output()` to prevent verbose pygnmi output from polluting the agent's response.

### Node registry

Both agents dynamically discover nodes by parsing `containerlab/nokia-evpn.clab.yml` at startup — no hardcoded node list.

- `evpn_agent` discovers only `nokia_srlinux` **leaf** nodes and builds RD suffixes as `leaf_num + 10` (e.g., leaf1 → `"11"`, leaf4 → `"14"`):
  ```python
  NODES = {
      "clab-evpn-leaf1": "11",
      "clab-evpn-leaf2": "12",
      "clab-evpn-leaf3": "13",
      "clab-evpn-leaf4": "14",
  }
  ```
  Route Distinguishers are built as `{evi}:{rd_suffix}`. Route Targets use `target:65000:{evi}`.

- `sros_cli_agent` discovers all `nokia_srlinux` nodes (leaves + spines) and maps FQDN to short name (e.g., `clab-evpn-leaf1` → `leaf1`).

### Containerlab topology

- Underlay: eBGP between all nodes
- Overlay: EVPN iBGP via spine route-reflectors (already configured in startup configs)
- Uplinks on leaves: `ethernet-1/51` (spine1), `ethernet-1/52` (spine2) — the agent avoids these
- Access ports: `ethernet-1/1` through `ethernet-1/4` on each leaf
- gNMI port: 57400 on all SR Linux nodes
- SROS DCGWs: `clab-evpn-dcgw1`, `clab-evpn-dcgw2` (gNMI via `insecure=True`)

## Ollama Local Model

To run either agent against a local Ollama model:

```bash
cd ollama
docker compose up -d     # pulls and serves qwen2.5:7b on port 11434
```

Then update the model in the relevant `agent.py`:
```python
model=LiteLlm(model="ollama/qwen2.5:7b")
```
