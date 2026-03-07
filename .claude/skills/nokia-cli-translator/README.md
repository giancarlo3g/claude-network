# Nokia CLI Translator Skill

Bidirectionally translates Nokia network CLI output between SR Linux and SROS format by fetching live gNMI state from the target node.

## What it does

- Query an **SR Linux** node → renders output in **SROS CLI style**
- Query an **SROS** node → renders output in **SR Linux CLI style**

This lets you work with either platform using the CLI syntax you're familiar with, regardless of the underlying node type.

## How to trigger

Just describe what you want in natural language. Examples:

- "Show me the BGP summary on leaf1 in SROS format"
- "Translate the BGP summary from dcgw1 to SR Linux style"
- "Run `show router bgp summary` on leaf2"
- "What does dcgw1 look like in SR Linux format?"
- "Compare BGP output between leaf1 and dcgw1"

## Running the agent directly

### Interactive CLI

```bash
cd /home/giancarlo3g/claude-srl
uv run --project python-agent python .claude/skills/nokia-cli-translator/scripts/nokia_cli_translator.py
```

### ADK CLI or web UI

```bash
cd /home/giancarlo3g/claude-srl/.claude/skills/nokia-cli-translator/scripts
uv run --project /home/giancarlo3g/claude-srl/python-agent adk run .
uv run --project /home/giancarlo3g/claude-srl/python-agent adk web .
```

### Credentials

Create a `.env` file next to `nokia_cli_translator.py`:

```env
OPENAI_API_KEY=<your key>
SRL_PASSWORD=NokiaSrl1!      # SR Linux gNMI password (this is the default)
SROS_PASSWORD=admin          # SROS gNMI password (this is the default)
```

## Supported commands

| Command | Queries | Output format |
|---|---|---|
| `show router bgp summary` | SR Linux node | SROS style |
| `show network-instance <ni> protocols bgp neighbor *` | SR Linux node | SR Linux style |
| `show router bgp neighbor *` | SROS node | SR Linux style |

## Router / network-instance name mapping

| SROS router name | SR Linux network-instance |
|---|---|
| `Base` | `default` |
| `management` | `mgmt` |

## Adding new commands

To extend the command catalog, add an entry to the `COMMANDS` list in `scripts/nokia_cli_translator.py`:

```python
{
    "command": "show router isis summary",   # CLI pattern; use {network_instance} as placeholder
    "node_os": "srlinux",                    # node to query: "srlinux" or "sros"
    "target_format": "sros",                 # rendered output style: "sros" or "srlinux"
    "router_mapping": {"Base": "default"},   # SROS router name -> SR Linux network-instance
    "paths": [
        {
            "path": "/network-instance[name={network_instance}]/protocols/isis",
            "fields": ["admin-state", "instance"],
        },
    ],
    "example_key": "sros_isis_summary",      # key into the EXAMPLES dict for format reference
}
```

Then add a matching entry to the `EXAMPLES` dict with a verbatim sample of the target output format. The LLM uses this sample as a formatting reference when rendering the translated output.

## Topology context

- SR Linux leaves: `clab-evpn-leaf1` through `clab-evpn-leaf4` (also accessible as `leaf1`–`leaf4`)
- SR Linux spines: `clab-evpn-spine1`, `clab-evpn-spine2`
- SROS DCGWs: `clab-evpn-dcgw1`, `clab-evpn-dcgw2`
- gNMI port: `57400` (SR Linux), `57400` with `insecure=True` (SROS)
- Node list is auto-discovered from `containerlab/nokia-evpn.clab.yml`
