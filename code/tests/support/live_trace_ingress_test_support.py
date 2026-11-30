"""Shared test fixtures for live trace ingress."""



def _emit(projector, request, item, *, method="item/completed", child=""):
    event = {"method": method, "params": {"turnId": "turn", "item": item}}
    if child:
        event = {"method": "subagent/event", "params": {
            "traceKey": child, "parentToolUseId": "spawn", "event": event,
        }}
    projector.observe(provider=request.provider, backend_route_id="one", backend_session_id="thread-native",
                      execution_id=request.execution_id, event=event)
