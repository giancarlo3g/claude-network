# Intent Automation — EVPN Provisioning Agent

AI-driven provisioning of EVPN MAC-VRF services on Nokia SR Linux leaf nodes via gNMI, using a [Google ADK](https://google.github.io/adk-docs/) agent backed by an LLM.

## Prerequisites

- [uv](https://docs.astral.sh/uv/) (Python package manager)
- [Containerlab](https://containerlab.dev) (to run the network topology)
- Docker (for Containerlab and optional local Ollama)
- A Nokia SROS license file at `license-srsim25.txt` (one level above the repo root) for the SROS DCGWs

## Quick Start

### 1. Deploy the network topology

```bash
cd containerlab
containerlab deploy
```

This brings up a full Clos fabric: 2 SR Linux spines, 4 SR Linux leaves, 2 SROS DCGWs, and 2 Linux clients. All nodes start pre-configured with eBGP underlay and EVPN iBGP overlay.

To tear it down:

```bash
containerlab destroy
```

### 2. Configure credentials

Create `python-agent/evpn_agent/.env`:

```
OPENAI_API_KEY=<your-key>
SRL_PASSWORD=<srlinux-admin-password>   # default: NokiaSrl1!
```

### 3. Run the agent

```bash
cd python-agent

# Interactive ADK CLI
uv run adk run evpn_agent

# Web UI (opens browser)
uv run adk web evpn_agent

# Simple interactive script
uv run python -m evpn_agent.agent
```

## How It Works

The agent manages two SR Linux leaf nodes (`clab-evpn-leaf1`, `clab-evpn-leaf2`). Given a natural-language request like *"provision a MAC-VRF for tenant A"*, it autonomously:

1. Calls `list_interfaces()` to inspect available interfaces and VLAN IDs on both leaves.
2. Selects an available access interface and VLAN ID.
3. Calls `provision_mac_vrf()` to push the full MAC-VRF config (bridged subinterface + VXLAN tunnel interface + network-instance with BGP-EVPN/BGP-VPN) via gNMI to both nodes simultaneously.
4. Calls `get_mac_vrf_status()` to verify the service is active.
5. Prints a structured provisioning summary.

Deletion follows a similar workflow: status check → `delete_mac_vrf()` (removes network-instance, then vxlan-interface, then subinterface in the correct dependency order).

## Using a Local Ollama Model

Start Ollama with the `qwen2.5:7b` model:

```bash
cd ollama
docker compose up -d
```

Then change the model in `python-agent/evpn_agent/agent.py`:

```python
model=LiteLlm(model="ollama/qwen2.5:7b")
```

## gNMI Utilities

`python-agent/src/` contains standalone interactive scripts for ad-hoc gNMI operations:

```bash
cd python-agent

# SR Linux nodes
uv run python src/gnmi_srlinux.py

# SROS nodes
uv run python src/gnmi_sros.py
```

Both scripts prompt for a router, operation (GET / SUBSCRIBE / SET), and path.

## Accessing Lab Nodes

```bash
# SSH to SR Linux nodes
ssh admin@clab-evpn-leaf1

# SSH to SROS DCGWs
ssh admin@clab-evpn-dcgw1

# Access Linux clients (no SSH)
docker exec -it clab-evpn-client1 bash
```
