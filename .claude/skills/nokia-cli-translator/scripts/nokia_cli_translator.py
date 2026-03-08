"""
Nokia CLI Translator — standalone CLI tool.

Fetches live gNMI state from SR Linux or SROS nodes and returns raw JSON data.
The Claude Code skill handles formatting the JSON into the target CLI style.

Credentials are read from environment variables:
  SRL_PASSWORD   — SR Linux gNMI password (default: NokiaSrl1!)
  SROS_PASSWORD  — SROS gNMI password (default: NokiaSros1!)

Usage:
    uv run python nokia_cli_translator.py list-nodes
    uv run python nokia_cli_translator.py execute-command \\
        --command "show router bgp summary" --node leaf1 [--network-instance default]
"""

import argparse
import contextlib
import io
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pygnmi.client import gNMIclient

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GNMI_PORT = 57400
GNMI_USER = "admin"

# Topology YAML — 5 levels up from scripts/ to repo root
_TOPOLOGY_FILE = (
    Path(__file__).parent.parent.parent.parent.parent
    / "containerlab"
    / "nokia-evpn.clab.yml"
)

# ---------------------------------------------------------------------------
# Node registry — dynamically discovered from the containerlab topology YAML
# ---------------------------------------------------------------------------

def _load_nodes_from_topology() -> dict[str, dict]:
    """
    Parse the containerlab YAML and return node metadata for all gNMI-capable nodes.

    Returns:
        {fqdn: {"short": short_name, "os": "srlinux"|"sros"}}
    """
    if not _TOPOLOGY_FILE.exists():
        return {
            "clab-evpn-leaf1": {"short": "leaf1", "os": "srlinux"},
            "clab-evpn-leaf2": {"short": "leaf2", "os": "srlinux"},
            "clab-evpn-leaf3": {"short": "leaf3", "os": "srlinux"},
            "clab-evpn-leaf4": {"short": "leaf4", "os": "srlinux"},
            "clab-evpn-spine1": {"short": "spine1", "os": "srlinux"},
            "clab-evpn-spine2": {"short": "spine2", "os": "srlinux"},
            "clab-evpn-dcgw1": {"short": "dcgw1", "os": "sros"},
            "clab-evpn-dcgw2": {"short": "dcgw2", "os": "sros"},
        }
    with open(_TOPOLOGY_FILE) as f:
        topo = yaml.safe_load(f)
    topo_name = topo["name"]
    result = {}
    for node_name, node_cfg in topo.get("topology", {}).get("nodes", {}).items():
        kind = node_cfg.get("kind", "")
        if kind == "linux":
            continue
        fqdn = f"clab-{topo_name}-{node_name}"
        os_type = "sros" if "sros" in kind else "srlinux"
        result[fqdn] = {"short": node_name, "os": os_type}
    return result


NODES = _load_nodes_from_topology()

# ---------------------------------------------------------------------------
# gNMI helpers
# ---------------------------------------------------------------------------

def _get_path(gc: gNMIclient, path: str, encoding: str = "json_ietf") -> Any:
    with gc:
        try:
            result = gc.get(path=[path], encoding=encoding)
            if result:
                values = []
                for notif in result.get("notification", []):
                    for update in notif.get("update", []):
                        val = update.get("val")
                        if val:
                            values.append(val)
                if len(values) == 1:
                    return values[0]
                elif len(values) > 1:
                    return values
            return None
        except Exception:
            return None


def _make_gc(host: str, node_os: str = "srlinux") -> gNMIclient:
    if node_os == "sros":
        password = os.environ.get("SROS_PASSWORD", "NokiaSros1!")
        return gNMIclient(
            target=(host, GNMI_PORT),
            username=GNMI_USER,
            password=password,
            insecure=True,
        )
    else:
        password = os.environ.get("SRL_PASSWORD", "NokiaSrl1!")
        return gNMIclient(
            target=(host, GNMI_PORT),
            username=GNMI_USER,
            password=password,
            skip_verify=True,
        )


@contextlib.contextmanager
def _suppress_output():
    """Suppress stdout at the OS fd level to capture C-level gRPC output."""
    devnull_fd = os.open(os.devnull, os.O_WRONLY)
    saved_fd = os.dup(1)
    os.dup2(devnull_fd, 1)
    os.close(devnull_fd)
    saved_py = sys.stdout
    sys.stdout = io.StringIO()
    try:
        yield
    finally:
        sys.stdout = saved_py
        os.dup2(saved_fd, 1)
        os.close(saved_fd)


def _format_updown(last_established) -> str:
    if not last_established:
        return "N/A"
    try:
        # SR Linux returns an ISO 8601 date-time string; SROS may return nanoseconds int
        if isinstance(last_established, str):
            # Strip trailing 'Z' and parse
            s = last_established.rstrip("Z")
            established_dt = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        else:
            established_dt = datetime.fromtimestamp(int(last_established) / 1e9, tz=timezone.utc)
        delta = datetime.now(tz=timezone.utc) - established_dt
        total_s = int(delta.total_seconds())
        if total_s < 0:
            return "N/A"
        d, rem = divmod(total_s, 86400)
        h, rem = divmod(rem, 3600)
        m, s = divmod(rem, 60)
        if d:
            return f"{d}d {h:02d}h{m:02d}m{s:02d}s"
        return f"{h:02d}h{m:02d}m{s:02d}s"
    except (ValueError, OSError, OverflowError, AttributeError):
        return "N/A"


def _get_nested(data: Any, field_path: str) -> Any:
    """Traverse a nested dict using a slash-separated field path."""
    val = data
    for part in field_path.split("/"):
        if isinstance(val, dict):
            val = val.get(part)
        else:
            return None
    return val


def _set_nested(d: dict, field_path: str, value: Any) -> None:
    """Write a value into a nested dict using a slash-separated field path."""
    parts = field_path.split("/")
    for part in parts[:-1]:
        d = d.setdefault(part, {})
    d[parts[-1]] = value


def _extract_fields(data: Any, fields: list[str]) -> Any:
    """
    Return a new dict/list containing only the specified fields.

    - If data is a list: apply recursively to each element.
    - If data is a dict: extract each slash-separated field path.
      When a field value is itself a list or dict it is kept as-is
      (no further deep filtering at this stage).
    """
    if isinstance(data, list):
        return [_extract_fields(item, fields) for item in data]
    if not isinstance(data, dict):
        return data
    result: dict = {}
    for field_path in fields:
        val = _get_nested(data, field_path)
        if val is not None:
            _set_nested(result, field_path, val)
    return result


def _apply_field_filter(raw_data: Any, fields: list[str]) -> Any:
    """
    Apply _extract_fields to raw gNMI data, handling three patterns:

    1. Direct list (SROS pattern): [{"nokia-state:ip-address": ...}, ...]
    2. Wrapped list (SR Linux pattern): {"neighbor": [...]}  or {"afi-safi": [...]}
       — detected when the dict has exactly one key whose value is a list of dicts.
    3. Plain dict (BGP global stats): {"router-id": ..., "statistics": {...}, ...}
    """
    if not fields:
        return raw_data

    # Pattern 1: direct list
    if isinstance(raw_data, list):
        return _extract_fields(raw_data, fields)

    if isinstance(raw_data, dict):
        # Pattern 2: single wrapper key whose value is a list of dicts
        list_keys = [
            k for k, v in raw_data.items()
            if isinstance(v, list) and v and isinstance(v[0], dict)
        ]
        if len(list_keys) == 1:
            wrapper_key = list_keys[0]
            return {wrapper_key: _extract_fields(raw_data[wrapper_key], fields)}

        # Pattern 3: plain dict
        return _extract_fields(raw_data, fields)

    return raw_data


def _apply_format_updown(data: Any) -> Any:
    if isinstance(data, dict):
        return {
            k: (_format_updown(v) if k == "last-established" else _apply_format_updown(v))
            for k, v in data.items()
        }
    if isinstance(data, list):
        return [_apply_format_updown(item) for item in data]
    return data


def _fetch_gnmi_paths(host: str, paths: list[str], node_os: str) -> dict[str, Any]:
    result = {}
    for path in paths:
        gc = _make_gc(host, node_os)
        with _suppress_output():
            data = _get_path(gc, path)
        result[path] = data
    return result


# ---------------------------------------------------------------------------
# Command catalog — loaded from commands.yaml
# ---------------------------------------------------------------------------

_COMMANDS_FILE = Path(__file__).parent / "commands.yaml"


def _load_commands() -> list[dict]:
    with open(_COMMANDS_FILE) as f:
        data = yaml.safe_load(f)
    commands = data.get("commands", [])
    for cmd in commands:
        if "example_file" in cmd and "example_key" not in cmd:
            cmd["example_key"] = Path(cmd["example_file"]).stem
        if "target_format" not in cmd:
            hint = cmd.get("output_format", cmd.get("example_key", ""))
            cmd["target_format"] = "sros" if hint.startswith("sros") else "srlinux"
    return commands


COMMANDS: list[dict] = _load_commands()

# ---------------------------------------------------------------------------
# Subcommand implementations
# ---------------------------------------------------------------------------

def cmd_list_nodes() -> str:
    lines = [
        f"  - {fqdn}  (short: {meta['short']}, OS: {meta['os']})"
        for fqdn, meta in NODES.items()
    ]
    return "Available nodes:\n" + "\n".join(lines)


def cmd_execute_command(command: str, node: str, network_instance: str = "default") -> str:
    def _cmd_to_pattern(s: str) -> re.Pattern:
        s = re.sub(r'[{<][^}>]*[}>]', r'\\S+', s)
        s = re.sub(r'\\\*|\*', r'.*', s)
        return re.compile(r'^\s*' + r'\s+'.join(s.split()) + r'\s*$', re.IGNORECASE)

    cmd_def = None
    for cmd in COMMANDS:
        if _cmd_to_pattern(cmd["command"]).match(command):
            cmd_def = cmd
            break
    if cmd_def is None:
        available = ", ".join(f'"{c["command"]}"' for c in COMMANDS)
        return f"Error: unknown command {command!r}. Supported: {available}"

    router_map = cmd_def.get("router_mapping", {})
    mapped_ni = router_map.get(network_instance, network_instance)

    resolved = None
    if node in NODES:
        resolved = node
    else:
        for fqdn, meta in NODES.items():
            if meta["short"] == node or fqdn.endswith(f"-{node}"):
                resolved = fqdn
                break
    if resolved is None:
        available = ", ".join(NODES.keys())
        return f"Error: node {node!r} not found. Available: {available}"

    node_os = cmd_def.get("node_os", NODES[resolved]["os"])

    path_defs = cmd_def.get("paths", [])
    resolved_paths = [
        p["path"].replace("{network_instance}", mapped_ni)
        for p in path_defs
    ]

    fetched = _fetch_gnmi_paths(resolved, resolved_paths, node_os)
    if not fetched or all(v is None for v in fetched.values()):
        return (
            f"Error: could not fetch data from {resolved} "
            f"(network-instance: {mapped_ni}, OS: {node_os}). "
            "Check that the node is reachable and the network-instance exists."
        )

    processed = {}
    for path_def, raw_path in zip(path_defs, resolved_paths):
        data = fetched.get(raw_path)
        if data is None:
            processed[raw_path] = None
            continue
        formatted = _apply_format_updown(data)
        fields = path_def.get("fields", [])
        processed[raw_path] = _apply_field_filter(formatted, fields)

    return json.dumps({
        "node": resolved,
        "node_os": node_os,
        "target_format": cmd_def.get("target_format"),
        "network_instance": mapped_ni,
        "command": command,
        "fields_hint": path_defs,
        "data": processed,
    }, indent=2)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Nokia CLI Translator — fetch gNMI state and return raw JSON for CLI formatting."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("list-nodes", help="List all available nodes in the topology.")

    exec_p = sub.add_parser("execute-command", help="Fetch gNMI data for a CLI command.")
    exec_p.add_argument("--command", required=True, help='CLI command to execute (e.g. "show router bgp summary")')
    exec_p.add_argument("--node", required=True, help="Node FQDN or short name (e.g. leaf1, dcgw1)")
    exec_p.add_argument("--network-instance", default="default", help="Network-instance / router context (default: default)")

    args = parser.parse_args()

    if args.subcommand == "list-nodes":
        print(cmd_list_nodes())
    elif args.subcommand == "execute-command":
        print(cmd_execute_command(args.command, args.node, args.network_instance))


if __name__ == "__main__":
    main()
