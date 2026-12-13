"""Family graph facts, event sources and scripts."""
from __future__ import annotations

from . import roles as family_roles
from .roles import REVIEW_ELEMENT_KEYS
from .relay_reference import MAX_RELAY_HOPS, MESSAGE_SEPARATOR, RESIDENT_ID_LENGTH, ROUTE_PREFIX, script_slice

FAMILY_KEY = "family"
REVIEW_DUTY = "review"
REVIEW_BLOCK_KEY = "duty:" + REVIEW_DUTY


def has_independent_review(family):
    return REVIEW_DUTY in family.get("independent_duties", [])


def _direct_review_duty(body, parent):
    duty_id = next((e["id"] for e in parent["elements"] if e.get("key") == REVIEW_BLOCK_KEY), None)
    return next((block for block in body["function_blocks"] if block["id"] == duty_id
                 and block.get("duty", {}).get("holder_id") == parent["family"]["steward"]), None)


def find_review_duty(body, parent):
    family = parent["family"]
    for role in family_roles.role_blocks(body, parent):
        metadata = role["role"]
        if metadata["key"] != "steward" or metadata["family_id"] != parent["id"]:
            continue
        review_id = metadata["duties"].get(REVIEW_DUTY)
        for block in family_roles.duties(body, role):
            duty = block.get("duty", {})
            if (block["id"] == review_id and duty.get("holder_id") == family["steward"]
                    and duty.get("parameters", {}).get("standalone_arguments")):
                return block
    return _direct_review_duty(body, parent)


def review_task(body, parent):
    """The task entry the independent review duty's notice wire carries, if one is installed."""
    block = find_review_duty(body, parent)
    if not block:
        return None
    return block['duty'].get('parameters', {}).get('review_task')


def family_elements(body, parent):
    review = _direct_review_duty(body, parent)
    return [*parent.get("elements", []), *family_roles.elements(body, parent), *(review["elements"] if review else [])]


# The Family Router (decision_44cf587c1721) is a Resident with two Effects
# around it: the Router Effect gathers what the choice needs and asks the
# Router Resident; the Resident answers with a Packet; the relay Effect
# hands the facade message to the member it names.  The model work is the
# Router Resident's own turn, so its Provider, account and model are its own
# settings: switching it to Codex or another model is a
# RestartSession or settings change on that Resident, not a script edit.
# The Router keeps its session and reads current candidate facts as needed.
# Two kinds of request need no choice and skip the Router Resident: a quote
# of a member's message goes back to that member, and a Resident's next
# request goes to the member that took its latest one (family_facade).

FAMILY_ROUTER_SCRIPT = r'''facade="${event.payload.resident_id}"
mid="${event.payload.message_id}"
if [ "${event.payload.relay_depth}" -ge ''' + str(MAX_RELAY_HOPS) + r''' ]; then
  fail "经过的门面数超过上限"
fi
# The triggering Event fixes the identity of this routing attempt. The
# business reference continues to name the original request across attempts.
if [ -n "${event.payload.direct_member_id}" ]; then
  context=$(GetRelayContext resident_id="$facade" message_id="$mid" section="request")
else
  context:={"request":${arguments.arrival_request}}
fi
if [ "${context.request.input_state.state}" = "cancelled" ]; then
  output state="withdrawn"
  exit
fi
if [ -z "${context.request.author_id}" ]; then
  fail "门面原请求缺少作者"
fi
# Addressed requests skip model selection, but use the same target policy
# as a Router choice. The relay owner retains the original request's author.
chosen="${event.payload.direct_member_id}"
reason="按发送者的直连目标转交"
if [ -n "$chosen" ]; then
  target_state=$(CheckRelayTarget resident_id="$facade" member_id="$chosen" message_id="$mid")
  review_ref="family-review/$facade/message/$mid"
  if [ "${target_state.status}" = "unavailable" ]; then
    if [ "${target_state.reason}" = "quota_threshold" ]; then
      output target="$chosen" state="waiting_for_quota" confidence:=100 reason="$reason"
      exit
    fi
    recruit_id="msg_d066000000000003${event.id:6}"
    brief="为门面 $facade 原请求 $mid 安排承接者。所选成员 $chosen，转交理由：$reason。可用性缺口：${target_state.reason}"
    held=$(DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${recruit_id},"content_parts":[{"type":"text","text":${brief}}]})
    output target="$chosen" state="waiting_for_steward" confidence:=100 reason="$reason" gap="${target_state.reason}" steward_message_id="${held.message_id}"
    exit
  fi
  if [ "${target_state.status}" != "ready" ] && [ "${target_state.status}" != "unknown" ]; then
    fail "成员状态不可转交"
  fi
  relayed=$(RelayRequest resident_id="$facade" message_id="$mid" member_id="$chosen")
  output target="$chosen" state="${relayed.status}" confidence:=100 reason="$reason"
  exit
fi
ref="''' + ROUTE_PREFIX + '$facade' + MESSAGE_SEPARATOR + r'''$mid"
dispatch_id="msg_d066000000000001${event.id:6}"
facts:={"facade":${facade},"message_id":${mid},"sender":${context.request.author_id},"content":${context.request.content_parts},"quote":${context.request.quote}}
brief="根据原请求选择承接者。按需用 GetRelayContext 读取当前候选。\n${facts}"
asked=$(DeliverMessage resident_id="${arguments.router}" business_ref="$ref" message:={"message_id":${dispatch_id},"content_parts":[{"type":"text","text":${brief}}]})
output router="${arguments.router}" request_message_id="${asked.message_id}"'''

# A Router completion starts its own path. Resolve the original request from
# the immutable business reference on the Router's accepted input message.
_SEPARATOR_START = len(ROUTE_PREFIX) + RESIDENT_ID_LENGTH
FAMILY_ROUTE_RELAY_SCRIPT = f'''ref="${{event.payload.input_business_ref}}"
if [ "{script_slice('ref', 0, len(ROUTE_PREFIX))}" != "{ROUTE_PREFIX}" ]; then
  fail "Router 输入缺少 Family 请求引用"
fi
if [ "{script_slice('ref', _SEPARATOR_START, len(MESSAGE_SEPARATOR))}" != "{MESSAGE_SEPARATOR}" ]; then
  fail "Router 输入的 Family 请求引用无效"
fi
facade="{script_slice('ref', len(ROUTE_PREFIX), RESIDENT_ID_LENGTH)}"
mid="{script_slice('ref', _SEPARATOR_START + len(MESSAGE_SEPARATOR))}"
''' + r'''review_ref="family-review/$facade/message/$mid"
review_id="msg_d066000000000002${event.id:6}"
recruit_id="msg_d066000000000003${event.id:6}"
raw_facts="${packet.message.data}"
# Preserve the Packet value's JSON type: string "true" must never opt in.
continuation="${packet.message.data.continue_previous}"
continuation_type:=[${continuation}]
if [ "$continuation_type" != '[true]' ]; then
  if [ "$continuation_type" != '[false]' ]; then
    if [ "$continuation_type" != '[""]' ]; then
      brief="复核 Family 路由。门面 $facade 原请求 $mid。continue_previous 必须为布尔值。"
      DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${review_id},"content_parts":[{"type":"text","text":${brief}}]}
      fail "Family Router 输出格式或字段无效：continue_previous 必须为布尔值"
    fi
  fi
fi
if [ "${packet.message.data.disposition}" = "notice" ]; then
  if [ "$continuation_type" = '[true]' ]; then
    fail "notice 不能同时声明 continue_previous"
  fi
  # A result report or plain notice: the facade keeps it and no member works on it.
  kept=$(KeepFacadeNotice resident_id="$facade" message_id="$mid" reason="${packet.message.text}")
  output state="${kept.status}" disposition="notice" reason="${packet.message.text}"
  exit
fi
target="${packet.message.data.target}"
if [ -z "$target" ]; then
  brief="复核 Family 路由。门面 $facade 原请求 $mid。Router 缺少 target。"
  DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${review_id},"content_parts":[{"type":"text","text":${brief}}]}
  fail "Family Router 输出格式或字段无效：缺少 message.data.target"
fi
chosen="$target"
target_state=$(CheckRelayTarget resident_id="$facade" member_id="$chosen")
# A Router may name a descendant. Only the direct child facade may receive
# this request. Recheck that facade and let its own Router choose the next hop.
if [ -n "${target_state.via_facade_id}" ]; then
  chosen="${target_state.via_facade_id}"
  target_state=$(CheckRelayTarget resident_id="$facade" member_id="$chosen")
fi
if [ "${target_state.reason}" = "not_member" ]; then
  brief="复核 Family 路由。门面 $facade 原请求 $mid。Router 所选成员已不在名册。"
  DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${review_id},"content_parts":[{"type":"text","text":${brief}}]}
  fail "无法核验 Family 转交目标"
fi
if [ "${packet.message.data.scope}" = "out" ] || [ "${target_state.status}" = "unavailable" ]; then
  # No member's duties cover it: the steward decides whether a new member takes it.
  gap="${packet.message.data.gap}"
  if [ -z "$gap" ]; then
    gap="${target_state.reason}"
  fi
  if [ -z "$gap" ]; then
    gap="Router 未写明"
  fi
  brief="为门面 $facade 原请求 $mid 安排承接者。所选成员 $chosen，职责或可用性缺口：$gap。Router 输出：$raw_facts"
  held=$(DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${recruit_id},"content_parts":[{"type":"text","text":${brief}}]})
  output target="$chosen" state="waiting_for_steward" scope="out" gap="$gap" steward_message_id="${held.message_id}"
  exit
fi
if [ "${target_state.status}" != "ready" ] && [ "${target_state.status}" != "unknown" ]; then
  fail "CheckRelayTarget 返回无效状态"
  exit
fi
if [ "$continuation_type" = '[true]' ]; then
  relayed=$(RelayRequest resident_id="$facade" message_id="$mid" member_id="$chosen" continue_previous:=true)
else
  relayed=$(RelayRequest resident_id="$facade" message_id="$mid" member_id="$chosen")
fi
if [ "${relayed.status}" = "withdrawn" ]; then
  # Stopped while the Router was choosing: nobody gets it, and there is nothing to review.
  output target="$chosen" state="withdrawn"
  exit
fi
confidence="${packet.message.data.confidence}"
if [ -z "$confidence" ]; then
  confidence="0"
fi
if [ "$confidence" -lt "${arguments.threshold}" ]; then
  brief="复核门面 $facade 的低置信度原请求 $mid。该原请求已转交 $chosen。Router 输出：$raw_facts"
  DeliverMessage resident_id="${arguments.steward}" business_ref="$review_ref" message:={"message_id":${review_id},"content_parts":[{"type":"text","text":${brief}}]}
fi
output target="$chosen" confidence="$confidence" reason="${packet.message.text}"'''
