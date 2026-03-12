# Nokia CLI Translator Skill

Bidirectionally translates Nokia network CLI output between SR Linux and SROS format by fetching live gNMI state from the target node.

## What it does

- Ask an **SROS-style command** on an **SR Linux** node → renders output in **SROS CLI style**
- Ask an **SR Linux-style command** on an **SROS** node → renders output in **SR Linux CLI style**

This lets you work with either platform using the CLI syntax you're familiar with, regardless of the underlying node type.

## How to trigger

Just describe what you want in natural language. Examples:

- "Show me the BGP summary on leaf1 in SROS format"
- "Run `show router bgp summary` on leaf2"
- "Show `show network-instance default protocols bgp neighbor *` on dcgw1"
- "What does dcgw1 look like in SR Linux format?"

## CLI tool (direct use)

Run from the repository root:

```bash
cd /home/giancarlo3g/claude-network
uv run python .claude/skills/nokia-cli-translator/scripts/nokia_cli_translator.py <subcommand> [options]
```

Set `SRL_PASSWORD` / `SROS_PASSWORD` env vars for gNMI credentials (defaults: `NokiaSrl1!` / `NokiaSros1!`).

### Subcommands

| Subcommand | Purpose |
|---|---|
| `list-nodes` | List all nodes in the topology with their OS type |
| `execute-command --command CMD --node NODE [--network-instance NI]` | Fetch gNMI state and return JSON for rendering |

`--node` accepts short names (`leaf1`, `dcgw1`) or FQDNs. `--network-instance` defaults to `default`.

## Supported commands

`show router bgp summary` is SROS CLI style. `show network-instance <ni> protocols bgp neighbor *` is SR Linux CLI style. The skill translates between them:

| User requests | On node type | YANG paths used | Rendered as |
|---|---|---|---|
| `show router bgp summary` | SR Linux | SR Linux YANG | SROS CLI output |
| `show network-instance <ni> protocols bgp neighbor *` | SROS | SROS YANG | SR Linux CLI output |

The `--command` argument must exactly match one of the command strings in `scripts/commands.yaml`.

## Router / network-instance name mapping

| SROS router name | SR Linux network-instance |
|---|---|
| `Base` | `default` |
| `management` | `mgmt` |

## Adding new commands

Add an entry to `scripts/commands.yaml`:

```yaml
- command: "show router isis summary"
  node_os: srlinux
  target_format: sros
  router_mapping:
    Base: default
  paths:
    - path: "/network-instance[name={network_instance}]/protocols/isis"
      fields: ["admin-state", "instance"]
  example_file: sros_isis_summary.txt
```

Then add a matching `sros_isis_summary.txt` example file in `scripts/sros_output_examples/`.

## Topology context

- SR Linux leaves: `clab-evpn-leaf1` through `clab-evpn-leaf4` (also accessible as `leaf1`–`leaf4`)
- SR Linux spines: `clab-evpn-spine1`, `clab-evpn-spine2`
- SROS DCGWs: `clab-evpn-dcgw1`, `clab-evpn-dcgw2`
- gNMI port: `57400` on all nodes
- Node list is auto-discovered from `containerlab/nokia-evpn.clab.yml`
