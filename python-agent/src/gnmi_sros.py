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


def get_stats(gc):
    with gc:
        # Subscribe to interface counters
        port = "1/1/c1/1"
        sub = {
            "subscription": [
                {
                    "path": f"/state/port[port-id={port}]/ethernet/statistics/in-octets",
                    "mode": "sample",
                    "sample_interval": 1000000000  # 10 seconds
                }
            ]
        }

        print(
            "\nTime".ljust(25),
            "Port".ljust(20),
            "in-octets".ljust(20),
        )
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
                print(date_time.ljust(24), port.ljust(20), str(value).ljust(19))

            

def main():
    routers = []
    routers.append("172.20.20.10")
    routers.append("172.20.20.11")

    print("Routers available:")
    for router in routers:
        print(router)
    mgmtip = input("Choose router (insert IP):")

    gc = get_connection(mgmtip)
    get_stats(gc)


if __name__ == "__main__":
    main()