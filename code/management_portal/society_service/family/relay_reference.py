"""Wire format for the Router's reference to a Family request."""

MAX_RELAY_HOPS = 4
ROUTE_PREFIX = "family-route/"
MESSAGE_SEPARATOR = "/message/"
RESIDENT_ID_LENGTH = len("resident_") + 12


def script_slice(variable, start, length=None):
    end = "" if length is None else f":{length}"
    return "${" + variable + f":{start}{end}" + "}"
