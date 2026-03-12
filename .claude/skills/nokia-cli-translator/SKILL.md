---
name: nokia-cli-translator
description: >
  Bidirectional Nokia CLI format translator: queries live gNMI state from SR Linux
  or SROS nodes and renders the output in the opposite platform's CLI style.
  Use this skill whenever the user wants to see SR Linux data in SROS format,
  SROS data in SR Linux format, asks for "show router bgp summary" on an SR Linux
  node, asks for SR Linux-style output from an SROS node, or wants to compare
  CLI output between Nokia platforms. Also trigger for requests like "translate
  the BGP summary to SROS format", "show me leaf1 BGP in SROS style", or
  "what does dcgw1 look like in SR Linux format".
---

# Nokia CLI Translator Skill

Bidirectionally translates Nokia network CLI output between SR Linux and SROS format
by fetching live gNMI state from the target node.

- **SR Linux node** → renders output in **SROS CLI style**
- **SROS node** → renders output in **SR Linux CLI style**

## MCP Tools (preferred)

When the `nokia-cli-translator` MCP server is connected, use these tools directly instead of the CLI:

| Tool | Purpose |
|---|---|
| `nokia_list_nodes` | List all nodes in the topology with their OS type |
| `nokia_execute_command(command, node, network_instance)` | Fetch raw gNMI JSON for a CLI command |

`node` accepts short names (`leaf1`, `dcgw1`) or FQDNs.
`network_instance` defaults to `"default"` (SROS equivalent: `Base`).

## CLI Tool (fallback)

If the MCP server is not available, use `scripts/nokia_cli_translator.py` directly.
Run from the **repository root** (so it can find `containerlab/nokia-evpn.clab.yml`):

```bash
cd /home/giancarlo3g/claude-network
uv run python .claude/skills/nokia-cli-translator/scripts/nokia_cli_translator.py <subcommand> [options]
```

Credentials are read from environment variables (defaults shown):
- `SRL_PASSWORD` — SR Linux gNMI password (default: `NokiaSrl1!`)
- `SROS_PASSWORD` — SROS gNMI password (default: `NokiaSros1!`)

### Subcommands

| Subcommand | Purpose |
|---|---|
| `list-nodes` | List all nodes in the topology with their OS type |
| `execute-command --command CMD --node NODE [--network-instance NI]` | Fetch raw gNMI JSON for a CLI command |

`--node` accepts short names (`leaf1`, `dcgw1`) or FQDNs.
`--network-instance` defaults to `default` (SROS equivalent: `Base`).

## Supported Commands

`show router bgp summary` is SROS CLI style. `show network-instance <ni> protocols bgp neighbor *` is SR Linux CLI style. The skill translates between them:

| User requests | On node type | YANG paths used | Rendered as |
|---|---|---|---|
| `show router bgp summary` | SR Linux | SR Linux YANG | SROS CLI output |
| `show network-instance <ni> protocols bgp neighbor *` | SROS | SROS YANG | SR Linux CLI output |

The `--command` argument to `execute-command` must exactly match one of the command strings in `scripts/commands.yaml`. Pass the command the user requested — do **not** translate it to the native command of the target OS before passing it.

## Router / Network-Instance Name Mapping

| SROS router name | SR Linux network-instance |
|---|---|
| Base | default |
| management | mgmt |

## Workflow

When the user asks for a CLI translation:

1. **Resolve the node** — accept short names (`leaf1`, `dcgw1`); run `list-nodes` if unclear.
2. **Identify the command** — map the user's intent to a catalog entry.
3. **Determine the network-instance** — default to `default` (SROS: `Base`) unless specified.
4. **Run `execute-command`** — returns raw JSON with gNMI state and field hints.
5. **Render the output** — use the `fields_hint` and `target_format` in the JSON to format the data into the target CLI style, wrapped in a code fence. Reference examples are in `scripts/sros_output_examples/`.

## Output Format Examples

Examples of the expected output format live in `scripts/sros_output_examples/`. Read the relevant file to match column alignment, separator lines, and spacing exactly.

## Adding New Commands

To extend the catalog, add an entry to `scripts/commands.yaml`:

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
