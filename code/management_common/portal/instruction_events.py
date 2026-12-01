"""JSON event framing shared by the standalone User client and Resident CLI."""
import json


def events(response):
    """Server-sent events of a streaming instruction as (event name, JSON data)."""
    name, data = "message", []
    for raw in response:
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if data:
                try:
                    yield name, json.loads("\n".join(data))
                except json.JSONDecodeError:
                    pass
            name, data = "message", []
        elif line.startswith("event:"):
            name = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
