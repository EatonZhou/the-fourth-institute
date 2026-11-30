"""Configuration vocabulary shared by the ISA catalog and execution owners."""

TIMINGS = ("off", "session_start", "session_start_and_after_compaction", "every_turn")
ENVELOPE_CHOICES = ("off", "every_turn")
SKILL_CHOICES = ("off", "list", "with_rules")

# id -> (label, what it is, allowed choices), in the order the model gets them.
CATEGORIES: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "core_rules": (
        "Portal 核心规则",
        "Portal 核心 Skill 与 Resident 角色规则、提问卡片规范、子 agent 许可",
        TIMINGS,
    ),
    "resident_md": (
        "resident.md",
        "Resident 的长期身份说明",
        TIMINGS,
    ),
    "runtime_identity": (
        "运行身份",
        "resident_id、lineage_id 与以本 Resident 身份调用 HATG ISA 的说明",
        TIMINGS,
    ),
    "authorization_context": (
        "授权上下文",
        "本轮执行者、消息来源与工作目录参考",
        TIMINGS,
    ),
    "message_envelope": (
        "附加消息上下文",
        "会话说明以及从正文识别的资源引用。普通消息保留 <user-message> 正文边界",
        ENVELOPE_CHOICES,
    ),
    "turn_skills": (
        "任务 Skill 清单",
        "某条消息额外要求读取的 Skill",
        SKILL_CHOICES,
    ),
}

PRESET_LABELS = {
    "standard": "标准",
    "full": "每轮完整",
    "minimal": "精简",
    "pure": "纯 TUI",
    "custom": "自定义",
}

# Retention periods in days: (minimum, maximum, default). Harness evidence must
# cover the longest Harness evaluation window (a challenger runs up to 21 days;
# the offline replay reads 14), so a shorter period would starve evaluations.
RETENTION_DAYS = {
    'harness_retention_days': (21, 365, 30),
}
