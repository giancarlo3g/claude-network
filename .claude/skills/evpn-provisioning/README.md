# EVPN Provisioning Skill

Provisions, deletes, and inspects EVPN MAC-VRF services on Nokia SR Linux leaf nodes via gNMI in a Containerlab topology.

## What it does

This skill manages EVPN MAC-VRF network services on SR Linux leaf nodes. It assumes the underlay (eBGP) and overlay (EVPN iBGP via spine route-reflectors) are already operational. Given a service name, VNI/EVI, interface, and VLAN ID, it will:

- Validate parameters (field ranges + live gNMI conflict checks) before making any changes
- Create a bridged subinterface + VXLAN tunnel interface + MAC-VRF network-instance
- Roll back partial changes across all nodes if any node fails
- Report per-node status after provisioning or deletion

## How to trigger

Just describe what you want in natural language. Examples:

- "Provision EVPN service 100 on leaf1 and leaf3"
- "Set up a MAC-VRF for VNI 200 on all leaves"
- "What services are running on the leaves?"
- "Remove the MAC-VRF named svc-100"
- "Check if VLAN 100 is configured on leaf2"

## CLI tool (direct use)

The skill drives `scripts/evpn_tool.py`. Run from the repository root:

```bash
cd /home/giancarlo3g/claude-srl
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py <subcommand> [options]
```

Set `SRL_PASSWORD` env var for the gNMI password (default: `NokiaSrl1!`).

### Subcommands

| Subcommand | Purpose |
|---|---|
| `list-nodes` | List all SR Linux leaf nodes and their RD suffixes |
| `list-interfaces [--nodes n1,n2]` | Show interfaces and in-use VLAN IDs on target leaves |
| `validate --service-name N --vni N --evi N --interface I --vlan-id N [--nodes n1,n2]` | Validate parameters without making changes |
| `provision --service-name N --vni N --evi N --interface I --vlan-id N [--nodes n1,n2]` | Create MAC-VRF service |
| `status --service-name N [--nodes n1,n2]` | Read current MAC-VRF config via gNMI |
| `delete --service-name N --vni N --interface I --vlan-id N [--nodes n1,n2]` | Remove MAC-VRF service |

`--nodes` accepts comma-separated hostnames, e.g. `--nodes clab-evpn-leaf1,clab-evpn-leaf3`. Omit to target all leaves.

### Example: provision a service

```bash
# Check available interfaces
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py list-interfaces --nodes clab-evpn-leaf1,clab-evpn-leaf3

# Validate first
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py validate \
  --service-name MAC-VRF-100 --vni 100 --evi 100 --interface ethernet-1/1 --vlan-id 100 \
  --nodes clab-evpn-leaf1,clab-evpn-leaf3

# Provision
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py provision \
  --service-name MAC-VRF-100 --vni 100 --evi 100 --interface ethernet-1/1 --vlan-id 100 \
  --nodes clab-evpn-leaf1,clab-evpn-leaf3

# Check status
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py status \
  --service-name MAC-VRF-100
```

### Example: delete a service

```bash
uv run --project python-agent python .claude/skills/evpn-provisioning/scripts/evpn_tool.py delete \
  --service-name MAC-VRF-100 --vni 100 --interface ethernet-1/1 --vlan-id 100
```

## Parameters

| Parameter | Description |
|---|---|
| `service-name` | Name for the MAC-VRF network-instance (e.g. `MAC-VRF-100`) |
| `vni` | VXLAN Network Identifier |
| `evi` | EVPN Instance number (use the same value as VNI if unspecified) |
| `interface` | Access interface on the leaf (e.g. `ethernet-1/1`). Uplinks `ethernet-1/51` and `ethernet-1/52` are forbidden. |
| `vlan-id` | VLAN ID for the bridged subinterface |
| `nodes` | Comma-separated list of leaf hostnames. Omit for all leaves. |

## Topology context

- Nodes: `clab-evpn-leaf1` through `clab-evpn-leaf4`
- Access ports: `ethernet-1/1` through `ethernet-1/4` on each leaf
- Uplinks (forbidden): `ethernet-1/51` (spine1), `ethernet-1/52` (spine2)
- gNMI port: `57400`
- Node list is auto-discovered from `containerlab/nokia-evpn.clab.yml`
