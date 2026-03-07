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

## Agent Script

The agent is a self-contained Google ADK script (no external src/ imports):

```bash
cd /home/giancarlo3g/claude-srl
uv run --project python-agent python .claude/skills/nokia-cli-translator/scripts/nokia_cli_translator.py
```

Or via ADK:

```bash
cd /home/giancarlo3g/claude-srl/.claude/skills/nokia-cli-translator/scripts
uv run --project /home/giancarlo3g/claude-srl/python-agent adk run .
uv run --project /home/giancarlo3g/claude-srl/python-agent adk web .
```

Credentials are read from a `.env` file next to the script:
- `OPENAI_API_KEY` — LLM key
- `SRL_PASSWORD` — SR Linux gNMI password (default: `NokiaSrl1!`)
- `SROS_PASSWORD` — SROS gNMI password (default: `admin`)

## Supported Commands

| Command | Query node OS | Output format |
|---|---|---|
| `show router bgp summary` | SR Linux | SROS |
| `show network-instance <ni> protocols bgp neighbor *` | SR Linux | SR Linux |
| `show router bgp neighbor *` | SROS | SR Linux |

## Router / Network-Instance Name Mapping

| SROS router name | SR Linux network-instance |
|---|---|
| Base | default |
| management | mgmt |

## Workflow

When the user asks for a CLI translation:

1. **Resolve the node** — accept short names (`leaf1`, `dcgw1`); call `list_nodes()` if unclear.
2. **Identify the command** — map the user's intent to a catalog entry.
3. **Determine the network-instance** — default to `default` (SROS: `Base`) unless specified.
4. **Call `execute_command()`** — returns raw JSON gNMI state.
5. **Render the output** — format the JSON into the target CLI style, wrapped in a code fence.

## Adding New Commands

To extend the catalog, add an entry to the `COMMANDS` list in `scripts/nokia_cli_translator.py`:

```python
{
    "command": "show router isis summary",   # CLI pattern; use {network_instance} as placeholder
    "node_os": "srlinux",                    # which node to query: "srlinux" or "sros"
    "target_format": "sros",                 # rendered output style: "sros" or "srlinux"
    "router_mapping": {"Base": "default"},   # router name -> network-instance mapping
    "paths": [
        {
            "path": "/network-instance[name={network_instance}]/protocols/isis",
            "fields": ["admin-state", "instance"],
        },
    ],
    "example_key": "sros_isis_summary",      # key into the EXAMPLES dict for format reference
}
```

Then add a matching entry to the `EXAMPLES` dict in the same file with a verbatim sample of the target output format.
