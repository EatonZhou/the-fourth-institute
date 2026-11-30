"""Shared test fixtures for provider usage native."""



def varint(n):
    out = b''
    while n >= 128:
        out += bytes([(n & 127) | 128]); n >>= 7
    return out + bytes([n])


def pb(field, value):
    if isinstance(value, str):
        value = value.encode()
    if isinstance(value, bytes):
        return varint(field * 8 + 2) + varint(len(value)) + value
    return varint(field * 8) + varint(value)
