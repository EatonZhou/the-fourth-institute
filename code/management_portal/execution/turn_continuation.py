"""Provider facts describing the end of one turn and a possible next Execution."""
from __future__ import annotations


class ProviderTurnEnded(RuntimeError):
    """The observed turn ended. The caller may submit another execution."""

    error_code = "provider_turn_ended"

    def __init__(self, reason: str, *, input_received: bool, successor_turn_id: str = "",
                 can_continue: bool = True, **facts):
        if not reason or type(input_received) is not bool or type(can_continue) is not bool:
            raise ValueError("Turn end requires a reason and explicit acceptance and continuation facts")
        super().__init__(reason)
        self.error_details = {**facts, "reason": reason, "input_received": input_received,
                              "can_continue": can_continue, "successor_turn_id": successor_turn_id}
