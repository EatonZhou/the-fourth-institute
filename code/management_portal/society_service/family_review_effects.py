"""Built-in Family review Effects and their shared-state bindings."""

# The leading newline distinguishes this activity script from journals whose
# writes were admitted before retention was installed.
RECORD_ACTIVITY = r'''
member="${event.subject_resident_id}"
mid="${event.payload.message_id}"
if [ -z "$member" ] || [ -z "$mid" ]; then
  output status="skipped"
  exit
fi
input=$(GetInputState resident_id="$member" message_id="$mid")
if [ "${input.input_state.state}" != "completed" ]; then
  output status="skipped"
  exit
fi
input=$(GetInputState resident_id="$member" message_id="$mid" include_input_facts:=true)
cursor="${input.input_state.input_facts.completed_cursor}"
if [ "${input.input_state.state}" != "completed" ] || [ "${input.input_state.input_facts.role}" != "user" ] || [ "${input.input_state.input_facts.is_info}" = "true" ] || [ "${input.input_state.input_facts.business_ref:0:5}" = "duty/" ] || [ -z "$cursor" ]; then
  output status="skipped"
  exit
fi
for attempt in 1 2 3 4; do
  ledger=$(GetSharedState lineage_id="${arguments.lineage_id}" key="${arguments.review_key}")
  previous=$(json_get value:=${ledger.value} path:=["activity",${member}])
  if [ -n "${previous.value.0}" ] && [ "${previous.value.0}" -ge "$cursor" ]; then
    output status="recorded"
    exit
  fi
  next=$(json_set value:=${ledger.value} path:=["activity",${member}] item:=[${cursor},${mid}])
  committed=$(UpdateSharedState lineage_id="${arguments.lineage_id}" key="${arguments.review_key}" value:=${next.value} expected_value:=${ledger.value})
  if [ "${committed.matched}" = "true" ]; then
    output status="recorded"
    exit
  fi
done
fail "并发更新 Family 回顾活动，请重查原完成输入"'''


NOTICE = r'''
lineage="${arguments.lineage_id}"
key="${arguments.review_key}"
steward="${arguments.steward}"
ledger=$(GetSharedState lineage_id="$lineage" key="$key")
pending:=${ledger.value.pending}
if [ -z "${pending.message_id}" ]; then
  if [ -z "${ledger.value.activity}" ] || [ "${ledger.value.activity}" = "${ledger.value.reviewed}" ]; then
    output status="unchanged"
    exit
  fi
  facade_state=$(ListResidentStates resident_ids:=[${arguments.facade}] include_viewer_state:=false)
  if [ "${facade_state.states.0.state.intake_state}" != "open" ]; then
    output status="paused"
    exit
  fi
  steward_state=$(ListResidentStates resident_ids:=[$steward] include_viewer_state:=false)
  if [ "${steward_state.states.0.state.work_state}" != "idle" ] || [ "${steward_state.states.0.state.queued_count}" -gt 0 ]; then
    output status="busy"
    exit
  fi
  mid="msg_d066000000000007${event.id:6}"
  instruction_text="${arguments.family_tasks.review.prompt}\n${arguments.family_tasks.review.guide}"
  brief="Family 门面 ${arguments.facade} 的周期回顾。活动位置：${ledger.value.activity}。${instruction_text}"
  pending:={"message_id":${mid},"steward":${steward},"activity":${ledger.value.activity},"instruction_text":${instruction_text},"envelope":{"message_id":${mid},"content_parts":[{"type":"text","text":${brief}}]}}
  reserved="false"
  for retry in 1 2; do
    if [ "$reserved" != "true" ]; then
      base:=${ledger.value}
      if [ -z "${base.reviewed}" ]; then
        initialized=$(json_set value:=${base} path:=["reviewed"] item:={})
        base:=${initialized.value}
      fi
      next=$(json_set value:=${base} path:=["pending"] item:=${pending})
      committed=$(UpdateSharedState lineage_id="$lineage" key="$key" value:=${next.value} expected_value:=${ledger.value})
      reserved="${committed.matched}"
      if [ "$reserved" != "true" ]; then
        ledger=$(GetSharedState lineage_id="$lineage" key="$key")
        if [ -n "${ledger.value.pending.message_id}" ] || [ "${ledger.value.activity}" != "${pending.activity}" ]; then
          output status="busy"
          exit
        fi
      fi
    fi
  done
  if [ "$reserved" != "true" ]; then
    output status="busy"
    exit
  fi
fi
mid="${pending.message_id}"
if [ "${pending.steward}" != "$steward" ]; then
  output status="target_changed"
  exit
fi
checkpoint:=${pending.activity}
historical:=${ledger.value.pending_checkpoint}
if [ -n "${historical.intent.message_id}" ]; then
  if [ "${historical.intent}" != "${pending}" ]; then
    fail "历史回顾事实与冻结请求不符"
  fi
  checkpoint:=${historical.positions}
fi
if [ -n "${pending.envelope.message_id}" ]; then
  instructions="${pending.instruction_text}"
  if [ -z "$instructions" ]; then
    instructions="${arguments.family_tasks.review.prompt}\n${arguments.family_tasks.review.guide}"
  fi
  expected="Family 门面 ${arguments.facade} 的周期回顾。活动位置：${checkpoint}。${instructions}"
  original="Family 门面 ${arguments.facade} 的周期回顾。活动位置：${pending.activity}。${instructions}"
  if [ "${pending.envelope.message_id}" != "$mid" ]; then
    fail "回顾投递 ID 与冻结请求不符"
  fi
  if [ "${pending.envelope.content_parts.0.text}" != "$expected" ] && [ "${pending.envelope.content_parts.0.text}" != "$original" ]; then
    fail "回顾活动与冻结投递内容不符"
  fi
  facade_state=$(ListResidentStates resident_ids:=[${arguments.facade}] include_viewer_state:=false)
  if [ "${facade_state.states.0.state.intake_state}" != "open" ]; then
    output status="paused"
    exit
  fi
  DeliverMessage resident_id="$steward" business_ref="duty/family-review" message:=${pending.envelope}
else
  if [ -z "${historical.intent.message_id}" ]; then
    fail "历史回顾缺少已核对的活动快照"
  fi
  GetInputState resident_id="$steward" message_id="$mid"
fi
for attempt in 1 2 3 4; do
  ledger=$(GetSharedState lineage_id="$lineage" key="$key")
  if [ "${ledger.value.pending.message_id}" != "$mid" ]; then
    output status="requested" message_id="$mid"
    exit
  fi
  if [ "${ledger.value.pending}" != "${pending}" ] || [ "${ledger.value.pending_checkpoint}" != "${historical}" ]; then
    fail "投递后的回顾快照已改变"
  fi
  cleaned=$(json_set value:=${ledger.value} path:=["pending_checkpoint"] item:=null)
  consumed=$(json_set value:=${cleaned.value} path:=["reviewed"] item:=${checkpoint})
  next=$(json_set value:=${consumed.value} path:=["pending"] item:=null)
  committed=$(UpdateSharedState lineage_id="$lineage" key="$key" value:=${next.value} expected_value:=${ledger.value})
  if [ "${committed.matched}" = "true" ]; then
    output status="requested" message_id="$mid"
    exit
  fi
done
output status="accepted_pending_checkpoint" message_id="$mid"'''


PERSONAL_REVIEW = r'''activity=$(GetSharedState lineage_id="${arguments.lineage_id}" key="${arguments.activity_key}")
if [ -z "${activity.value}" ]; then
  output status="inactive"
  exit
fi
review=$(GetSharedState lineage_id="${arguments.lineage_id}" key="${arguments.review_key}")
if [ "${activity.value}" = "${review.value}" ]; then
  output status="unchanged"
  exit
fi
state=$(ListResidentStates resident_ids:=[${arguments.steward}] include_viewer_state:=false)
if [ "${state.states.0.state.work_state}" != "idle" ]; then
  output status="busy"
  exit
fi
if [ "${state.states.0.state.queued_count}" -gt 0 ]; then
  output status="busy"
  exit
fi
notice_id="msg_d066000000000005${activity.value:4:32}"
brief="回顾私人助手的分工与近期新对话。门面 ${arguments.facade}，活动输入 ${activity.value}。${arguments.family_tasks.review.prompt}\n${arguments.family_tasks.review.guide}"
sent=$(DeliverMessage resident_id="${arguments.steward}" business_ref="duty/family-review" message:={"message_id":${notice_id},"content_parts":[{"type":"text","text":${brief}}]})
UpdateSharedState lineage_id="${arguments.lineage_id}" key="${arguments.review_key}" value="${activity.value}" expected_value:=${review.value}
output status="requested" message_id="${sent.message_id}"'''


def bindings(lineage_id, family_id, family):
    return {key: {"value": value} for key, value in {
        "lineage_id": lineage_id, "review_key": f"family.{family_id}.review",
        "facade": family["facade"], "steward": family["steward"],
    }.items()}
