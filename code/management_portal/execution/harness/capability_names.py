"""Names shared by provider declarations and Harness policy."""
# The Adapter offers Portal-executed tools (Harness tools) to the model and
# hands every result to the Harness before the model reads it.
PORTAL_TOOLS = "portal_tools"
NATIVE_MCP = "native_mcp"
# The Adapter reports the Provider's own tool calls of a running turn to the
# Harness, in the common tool-event shape (see ``native_tool_events``).
NATIVE_TOOL_EVENTS = "native_tool_events"
# The Provider takes more input while a turn is running.
ACTIVE_TURN_INPUT = "active_turn_input"
# The Provider compacts by itself at a share of the context window that the
# Adapter can set.
AUTO_COMPACT_THRESHOLD = "auto_compact_threshold"
# The Adapter reports the current main-agent context during a running turn.
CONTEXT_USAGE_EVENTS = "context_usage_events"
# After a Provider error the Adapter continues the turn in the same session,
# under the recovery policy the Harness attached.
ERROR_CONTINUATION = "error_continuation"
# Input images reach the Adapter as local files, which the Harness may replace
# by smaller copies before the Adapter reads them.
NATIVE_IMAGE_INPUT = "native_image_input"
# The Adapter can ask the Provider for a bounded detail level of input images.
INPUT_IMAGE_DETAIL = "input_image_detail"
# The reasoning effort can change from one turn to the next without
# restarting the Provider session.
TURN_REASONING_EFFORT = "turn_reasoning_effort"
# The Provider's model can start subagents, and the Adapter makes the
# Resident's setting "允许开启 sub agent" the Provider's control: when it is
# off the model cannot start one.  Whether a new Resident starts with it on
# is ``AgentProvider.subagents_by_default``.
SUBAGENTS = "subagents"
# The Adapter reports the subagents the model starts in one shape, whatever
# the Provider's own mechanism: each item of a subagent's own steps as
# ``subagent/event`` (its trace key, the call that started it and its
# ancestors), its running card as ``subagent/progress`` and its finished card
# as an ``item/completed`` ``subagentRun`` (``provider_subagent_runs``).  A
# card says ``background`` when the model's call returned before the run
# ended.  Only the main agent's own subagents have cards.
SUBAGENT_EVENTS = "subagent_events"
# The Adapter stops one running subagent while its parent turn goes on: an
# Execution input control with a single ``subagent_stop`` item naming the
# card's ``tool_use_id``.  The Chat offers Stop on a running card only then.
SUBAGENT_STOP = "subagent_stop"

HARNESS_CAPABILITIES = frozenset({
    PORTAL_TOOLS,
    NATIVE_MCP,
    NATIVE_TOOL_EVENTS,
    ACTIVE_TURN_INPUT,
    AUTO_COMPACT_THRESHOLD,
    CONTEXT_USAGE_EVENTS,
    ERROR_CONTINUATION,
    NATIVE_IMAGE_INPUT,
    INPUT_IMAGE_DETAIL,
    TURN_REASONING_EFFORT,
    SUBAGENTS,
    SUBAGENT_EVENTS,
    SUBAGENT_STOP,
})
