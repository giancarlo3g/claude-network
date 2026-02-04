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
        gc = gNMIclient(target=(router, 57400), username=user, password=passwd, skip_verify=True)
        print("Successfully connected to", router)
        
    except Exception as error:
        print("Failed to connect to", router, ":", error)
        pass

    return gc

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

            # Handle jsonIetfVal (base64 encoded)
            if "jsonIetfVal" in val:
                decoded = base64.b64decode(val["jsonIetfVal"]).decode('utf-8')
                parsed = json.loads(decoded)
                # Return the value directly if it's a dict with single key
                if isinstance(parsed, dict) and len(parsed) == 1:
                    return list(parsed.values())[0]
                return parsed

            # Handle other value types (uintVal, stringVal, etc.)
            for val_type in ["uintVal", "intVal", "stringVal", "boolVal"]:
                if val_type in val:
                    return val[val_type]
        return None
    except (KeyError, json.JSONDecodeError, base64.binascii.Error) as e:
        print(f"Error extracting value: {e}")
        return None


def sub_path(gc, path, mode="sample", sample_interval=1000000000):
    """
    Subscribe to a gNMI path and print updates.

    Args:
        gc: gNMI client connection
        path: gNMI path to subscribe to (e.g., "/interface[name=ethernet-1/1]/statistics/in-octets")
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
        path: gNMI path to query (e.g., "/interface[name=ethernet-1/1]/statistics")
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


def get_stats(gc):
    """Legacy function - subscribes to ethernet-1/1 in-octets."""
    sub_path(gc, "/interface[name=ethernet-1/1]/statistics/in-octets")

            

def main():
    routers = [
        "clab-evpn-leaf1",
        "clab-evpn-leaf2",
        "clab-evpn-leaf3",
        "clab-evpn-leaf4",
        "clab-evpn-spine1",
        "clab-evpn-spine2",
    ]

    print("Routers available:")
    for i, router in enumerate(routers, 1):
        print(f"  {i}. {router}")
    mgmtip = input("Choose router (insert number): ").strip()

    gc = get_connection(routers[int(mgmtip) - 1])

    print("\nSelect operation:")
    print("  1. GET (one-time request)")
    print("  2. SUBSCRIBE (continuous updates)")
    operation = input("Choose operation (1 or 2): ").strip()

    print("\nExample paths:")
    print("  /interface[name=ethernet-1/1]/statistics")
    print("  /interface[name=ethernet-1/1]/statistics/in-octets")
    print("  /system/information")
    print("  /network-instance[name=default]/protocols/bgp/afi-safi[afi-safi-name=evpn]/active-routes")
    print("  /platform/chassis")
    print("  /network-instance[name=default]/protocols/bgp/neighbor[peer-address=10.0.0.21]/afi-safi[afi-safi-name=evpn]")

    path = input("\nEnter gNMI path (or press Enter for default): ").strip()
    if not path:
        path = "/interface[name=ethernet-1/1]/statistics"

    match operation:
        case "1":
            get_path(gc, path)
        case "2":
            sub_path(gc, path)
        case _:
            print("Invalid option. Defaulting to GET.")
            get_path(gc, path)


if __name__ == "__main__":
    main()