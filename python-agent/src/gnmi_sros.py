from pygnmi.client import gNMIclient
from getpass import getpass
import json
from google.protobuf.json_format import MessageToDict, MessageToJson
import base64
import pandas as pd

def get_connection(router):
    # Connect to device

    user = "admin"
    passwd = getpass("Enter router password:")
    try:
        gc = gNMIclient(target=(router, 57400), username=user, password=passwd, insecure=True)
        print("Successfully connected to", router)
        return gc
    except Exception as error:
        print("Failed to connect to", router, ":", error)
        return None

def proto_to_dict(pb_msg):
    """
    Convert a protobuf message (the `resp` you printed) into a plain Python dict.
    """
    return MessageToDict(pb_msg, preserving_proto_field_name=True)


def extract_value(notif_dict):
    """Safely extract value from gNMI notification."""
    try:
        updates = notif_dict.get("update", {}).get("update", [])
        for update in updates:
            val = update.get("val", {})

            # Handle jsonVal or jsonIetfVal (base64 encoded)
            for json_type in ["jsonVal", "jsonIetfVal"]:
                if json_type in val:
                    decoded = base64.b64decode(val[json_type]).decode('utf-8')
                    # Try parsing as JSON first
                    try:
                        parsed = json.loads(decoded)
                        if isinstance(parsed, dict) and len(parsed) == 1:
                            return list(parsed.values())[0]
                        return parsed
                    except json.JSONDecodeError:
                        # If not valid JSON, return the raw decoded string
                        return decoded.strip('"')

            # Handle other value types (uintVal, stringVal, etc.)
            for val_type in ["uintVal", "intVal", "stringVal", "boolVal"]:
                if val_type in val:
                    return val[val_type]
        return None
    except (KeyError, base64.binascii.Error) as e:
        print(f"Error extracting value: {e}")
        return None


def sub_path(gc, path, mode="sample", sample_interval=1000000000):
    """
    Subscribe to a gNMI path and print updates.

    Args:
        gc: gNMI client connection
        path: gNMI path to subscribe to (e.g., "/state/port[port-id=1/1/c1/1]/ethernet/statistics/in-octets")
        mode: Subscription mode - "sample", "on_change", or "target_defined"
        sample_interval: Sample interval in nanoseconds (default 1 second)
    """
    with gc:
        sub = {
            "subscription": [
                {
                    "path": path,
                    "mode": mode,
                    "sample_interval": sample_interval
                }
            ]
        }

        print(f"\nSubscribing to: {path}")
        print(f"Mode: {mode}, Sample interval: {sample_interval / 1e9}s")
        print("-" * 80)
        print(
            "Time".ljust(25),
            "Path".ljust(40),
            "Value".ljust(20),
        )
        print("-" * 80)

        try:
            for resp in gc.subscribe(sub):
                notif_dict = MessageToDict(resp)

                if "update" not in notif_dict:
                    continue

                timestamp = int(notif_dict["update"].get("timestamp", 0))
                date_time = pd.to_datetime(timestamp, unit='ns', utc=True) \
                    .tz_convert('America/New_York') \
                    .strftime('%Y-%m-%d %H:%M:%S')

                value = extract_value(notif_dict)
                if value is not None:
                    # Truncate path for display if too long
                    display_path = path if len(path) <= 38 else "..." + path[-35:]
                    print(date_time.ljust(24), display_path.ljust(40), str(value).ljust(19))
        except KeyboardInterrupt:
            print("\n\nSubscription stopped.")


def get_path(gc, path, encoding="json_ietf"):
    """
    Get data from a gNMI path (one-time request).

    Args:
        gc: gNMI client connection
        path: gNMI path to query (e.g., "/state/system/information")
        encoding: Data encoding - "json_ietf", "json", or "proto"

    Returns:
        The retrieved data or None if failed
    """
    with gc:
        print(f"\nGetting data from: {path}")
        print("-" * 80)

        try:
            result = gc.get(path=[path], encoding=encoding)

            if result:
                # Extract only the "val" content
                notifications = result.get("notification", [])
                for notif in notifications:
                    updates = notif.get("update", [])
                    for update in updates:
                        val = update.get("val")
                        if val:
                            print(json.dumps(val, indent=2))
                            return val

                print("No value found in response")
                return None
            else:
                print("No data returned")
                return None

        except Exception as e:
            print(f"Error getting path: {e}")
            return None


def set_path(gc, path, value, operation="update", encoding="json"):
    """
    Set configuration at a gNMI path.

    Args:
        gc: gNMI client connection
        path: gNMI path to configure (e.g., "/configure/router[router-name=Base]/interface[interface-name=test]/description")
        value: Configuration value (dict for containers, primitive for leaves)
               For leaf nodes, provide the value directly wrapped in a dict with the leaf name.
               Example: {"description": "my description"} for /configure/router[router-name=Base]/interface[interface-name=test]
        operation: Set operation - "update" (merge), "replace" (overwrite), or "delete"
        encoding: gNMI encoding - "json" (default for SROS) or "json_ietf"

    Returns:
        dict: Response from the set operation, or None if failed
    """
    with gc:
        print(f"\nSetting configuration at: {path}")
        print(f"Operation: {operation}")
        print(f"Encoding: {encoding}")
        print(f"Value: {json.dumps(value, indent=2) if isinstance(value, dict) else value}")
        print("-" * 80)

        # For primitive (non-dict) values, promote path to parent and wrap in a dict.
        # This is required because pygnmi does not correctly encode bare string/int
        # values at leaf paths (produces invalid JSON).
        # For replace: replacing the parent container is destructive (wipes all other
        # fields), so we silently convert to update — at a leaf level both operations
        # are semantically equivalent (they both set that single leaf value).
        if operation != "delete" and not isinstance(value, dict):
            path_parts = path.rstrip('/').split('/')
            leaf_name = path_parts[-1].split('[')[0]  # Remove any key predicates
            value = {leaf_name: value}
            path = '/'.join(path_parts[:-1])
            if operation == "replace":
                print("Note: 'replace' converted to 'update' for a leaf-level path "
                      "(equivalent at leaf level, avoids wiping sibling config).")
                operation = "update"
            print(f"Adjusted path: {path}")
            print(f"Wrapped value: {json.dumps(value, indent=2)}")

        try:
            if operation == "update":
                result = gc.set(update=[(path, value)], encoding=encoding)
            elif operation == "replace":
                result = gc.set(replace=[(path, value)], encoding=encoding)
            elif operation == "delete":
                result = gc.set(delete=[path])
            else:
                print(f"Invalid operation: {operation}. Use 'update', 'replace', or 'delete'.")
                return None

            if result:
                print("Configuration applied successfully")
                print(json.dumps(result, indent=2))
                return result
            else:
                print("No response from set operation")
                return None

        except Exception as e:
            print(f"Error setting path: {e}")
            return None


def get_stats(gc):
    """Legacy function - subscribes to port 1/1/c1/1 in-octets."""
    sub_path(gc, "/state/port[port-id=1/1/c1/1]/ethernet/statistics/in-octets")

            

def main():
    routers = [
        "clab-evpn-dcgw1",
        "clab-evpn-dcgw2",
    ]

    print("Routers available:")
    for i, router in enumerate(routers, 1):
        print(f"  {i}. {router}")
    mgmtip = input("Choose router (insert number): ").strip()

    gc = get_connection(routers[int(mgmtip) - 1])

    print("\nSelect operation:")
    print("  1. GET (one-time request)")
    print("  2. SUBSCRIBE (continuous updates)")
    print("  3. SET (configure path)")
    operation = input("Choose operation (1, 2, or 3): ").strip()

    print("\nExample paths:")
    print("  /state/port[port-id=1/1/c1/1]/ethernet/statistics")
    print("  /state/port[port-id=1/1/c1/1]/ethernet/statistics/in-octets")
    print("  /state/system/licensing")
    print("  /state/router[router-name=Base]/bgp")
    print("  /state/chassis[chassis-class=router][chassis-number=1]")
    print("  /state/router[router-name=Base]/bgp/neighbor[ip-address=10.0.0.21]/statistics/family-prefix")
    if operation == "3":
        print("\nExample SET paths and values:")
        print("  Path: /configure/router[router-name=Base]/interface[interface-name=test]/description  Value: Link to leaf")
        print("  Path: /configure/router[router-name=Base]/interface[interface-name=test]/admin-state  Value: enable")
        print("  Path: /configure/router[router-name=Base]/interface[interface-name=test]  Value: {\"description\": \"test\", \"admin-state\": \"enable\"}")

    path = input("\nEnter gNMI path (or press Enter for default): ").strip()
    if not path:
        path = "/state/port[port-id=1/1/c1/1]/ethernet/statistics"

    match operation:
        case "1":
            get_path(gc, path)
        case "2":
            sub_path(gc, path)
        case "3":
            print("\nSet operation type:")
            print("  1. update (merge with existing config)")
            print("  2. replace (overwrite existing config)")
            print("  3. delete (remove config)")
            op_type = input("Choose (1, 2, or 3): ").strip()
            op_map = {"1": "update", "2": "replace", "3": "delete"}
            set_operation = op_map.get(op_type, "update")

            print("\nEnter value:")
            print("  - For leaf nodes (description, admin-state): just type the value")
            print("  - For containers: use JSON format, e.g. {\"description\": \"test\"}")
            value_input = input("Value: ").strip()
            try:
                value = json.loads(value_input)
            except json.JSONDecodeError:
                value = value_input  # Treat as string for leaf nodes

            if set_operation != "delete":
                set_path(gc, path, value, operation=set_operation)
            else:
                set_path(gc, path, None, operation="delete")
        case _:
            print("Invalid option. Defaulting to GET.")
            get_path(gc, path)


if __name__ == "__main__":
    main()