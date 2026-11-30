"""Shared test fixtures for live provider ingress."""



def frame(typ, *, agent='main', **payload):
    return {'type': typ, 'session_id': 's', 'epoch': 'e', 'payload': {'agentId': agent, 'turnId': 1, **payload}}
