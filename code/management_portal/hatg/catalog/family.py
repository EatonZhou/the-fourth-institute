"""Family lifecycle instructions (decision_44cf587c1721); the steps the Family's own
Effects, Router and steward run are in ``family_internal``."""
from ..declarations import ON_RESIDENT, ON_LINEAGE, PLACEMENT, InstructionDeclaration as D, P, R


def _d(name, decides, description, parameters, result):
    return D(name=name, category="family", owner="lineage", description=description,
             parameters=tuple(parameters), result=tuple(result), mutates=True, target="lineage_id",
             decides=decides)


DECLARATIONS = (
    _d("Familize", ON_LINEAGE, "将同一 Lineage 的 Resident 或选中的 Family 组合为 Family；新建门面、steward、Router，成员与专属工作流成为 Function Block 元素。", (
        R("lineage_id", description="要建立 Family 的 Lineage"),
        P("resident_ids", "array", "选区成员；scope=lineage 时省略", items={"type": "string"}),
        P("scope", "string", "selection（默认）或 lineage；后者覆盖整条 Lineage，可从空 Lineage 建立，后来新建的成员自动加入", enum=("selection", "lineage")),
        P("title", description="省略时：选区 Family 用随机一个成员的名称加 -family，整条 Lineage 的 Family 用 Lineage 标题；门面使用同一名称"),
        P("goal", description="Family 的共同目标，写入 steward 章程；省略时为空"),
        P("route_threshold", "integer", "路由置信度阈值", minimum=0, maximum=100),
        P("review_interval_seconds", "integer", "回顾间隔秒数", minimum=1),
        P("canvas", "object", "画布位置和节点尺寸", properties={p.name: p.schema() for p in PLACEMENT}),
        P("parameters", "object", "兼容既有调用的 Family 参数"),
        P("resident_settings", "object", "新建角色的起始设置：{router|steward: {provider, account, settings}}"), *PLACEMENT,
    ), (R("family_id", description="Family 正式资源 ID family_…"), R("function_block_id", description="画布区块 fbi_…"), R("resource_id", description="兼容字段，与 family_id 相同"),
        R("facade_resident_id", description="Family 门面"), R("steward_resident_id", description="Family steward"),
        R("router_resident_id", description="Family Router"),
        R("member_resident_ids", "array", "Family 成员"), R("leader_resident_id", description="完成后 Lineage 的 leader"),
        R("rewired_wire_ids", "array", "改接到门面的外部连线"),
        R("function_block_ids", "array", "Family 的 Function Block 键"),
        R("created", "object", "本次新建的对象：resident_ids、component_ids、wire_ids；Lineage 已有 Family 时为空"),
        R("delivered", "array", "模板通用结果字段；Familize 不经此投递，为空"),
        R("trigger_path_ids", "array", "模板通用结果字段；Familize 为空"),
        R("summary", description="结果说明，例如“已创建 Family「…」”"))),
    _d("Unfamilize", ON_LINEAGE, "停止门面、steward 和 Router，交还 leader、改接外部连线，删除 Family 内部结构并保留成员与子 Family。", (
        R("lineage_id", description="Family 所在的 Lineage"),
        R("family_id", description="Family 资源 ID family_… 或现有 Function Block 键 fbi_…"),
        P("successor_resident_id", description="门面是 Lineage leader 时接任的 leader；省略时交还 Familize 前的 leader"),
        P("rewire_to_resident_id", description="门面上的外部连线改接到的成员；省略时改接到接任的 leader"),
    ), (R("family_id", description="Family 正式资源 ID family_…"), R("function_block_id", description="画布区块 fbi_…"), R("resource_id", description="兼容字段，与 family_id 相同"),
        R("member_resident_ids", "array", "保留下来的成员"), R("deleted_resident_ids", "array", "删除的门面、steward 与 Router"),
        R("leader_resident_id", description="解除后 Lineage 的 leader"), R("rewired_wire_ids", "array", "从门面改接到成员的外部连线"))),
    _d("DeleteFamily", ON_LINEAGE, "停止并删除整个 Family，包含门面、Router、Steward、所有成员、子 Family 和内部工作流；删除其 Session、自有 Workspace 与图引用，对话和运行轨迹按 Resident 删除规则保留。", (
        R("lineage_id", description="Family 所在的 Lineage"),
        R("family_id", description="Family 资源 ID family_… 或 Function Block 键 fbi_…"),
    ), (R("family_id", description="Family 正式资源 ID family_…"), R("function_block_id", description="画布区块 fbi_…"), R("resource_id", description="兼容字段，与 family_id 相同"),
        R("deleted_resident_ids", "array", "删除的全部 Resident：门面、Router、Steward、成员及子 Family 内的"),
        R("deleted_element_ids", "array", "删除的工作流元素"), R("leader_resident_id", description="删除后 Lineage 的 leader"))),
    _d("UpdateFamily", ON_LINEAGE, "更新 Family 成员名册、名称、共同目标与路由参数；移出的成员保留，自动维护名册结构，并可收纳或移出普通工作流组件与内部连线。仅增删成员时，expected_version 只检查该 Family 的创建和所选成员的最近变更。", (
        R("lineage_id", description="Family 所在的 Lineage"),
        R("family_id", description="Family 资源 ID family_… 或现有 Function Block 键 fbi_…"),
        P("member_expansion_mode", description="人类单独设置成员自动扩展。关闭、先建议后确认或自动增员。未选择沿用原规则", enum=("off", "suggest", "auto")),
        P("member_proposal", "object", "仅本 Family Steward 单独提交长期需求。title、responsibility、reason、request_message_ids（至少两条门面用户输入）、member_gaps（每个直属成员 ID 到不能承接的原因）。建议模式待人确认，自动模式直接入册"),
        P("member_decision", "object", "人类单独处理本 Family 待确认建议，传 id 和 action（accept 或 decline）"),
        P("add_member_ids", "array", "要加入 Family 的 Resident", items={"type": "string"}),
        P("remove_member_ids", "array", "要移出 Family 的成员；移出后 Resident 保留", items={"type": "string"}),
        P("add_element_ids", "array", "收纳普通组件或内部连线；可从祖先 Family 移入，不接管其他 Block 或自动生成结构", items={"type": "string"}),
        P("remove_element_ids", "array", "移出直接收纳的工作流元素，回到父容器；不删除业务对象", items={"type": "string"}),
        P("title", description="新名称，门面同步改名；省略时不变"), P("goal", description="新的共同目标；省略时不变"),
        P("route_threshold", "integer", "Router 置信度低于此值时请 steward 复核；省略时不变", minimum=0, maximum=100),
        P("review_interval_seconds", "integer", "steward 周期回顾的间隔秒数；省略时不变", minimum=1),
    ), (R("family_id", description="Family 正式资源 ID family_…"), R("function_block_id", description="画布区块 fbi_…"), R("resource_id", description="兼容字段，与 family_id 相同"),
        R("function_block", "object", "更新后的 Function Block：id、title、elements，以及 family（成员名册、goal、路由参数）"))),
)


DECLARATIONS += (
    D(name='GetFamilyChatPreferences', category='family', owner='lineage',
      description='读取当前调用者在指定 Family 门面的 Solo 对话与 Mute 隐藏及自动路由偏好。', target='resident_id', decides=ON_RESIDENT,
      parameters=(R('resident_id', description='Family 门面 Resident'),),
      result=(R('muted_member_ids', 'array', 'Mute 成员：隐藏该成员的门面对话与进度，并排除后续自动路由；Mailbox 不变'),
              R('solo_member_id', description='调用者设为 Solo 的成员：网页消息只派给该成员；手机渠道独立路由；空字符串表示未设置'),
              P('solo_member_title', description='嵌套 Solo 成员的标题'),
              P('solo_notice_token', description='私人 Family 的 Solo 切换通知代次；手机渠道据此只提示一次'))),
    D(name='UpdateFamilyChatPreferences', category='family', owner='lineage', mutates=True,
      description='修改调用者自己的 Solo/Mute；两类设置独立，不改变成员接单状态、在途工作或其他用户偏好。',
      target='resident_id', decides=ON_RESIDENT,
      parameters=(R('resident_id', description='Family 门面 Resident'),
                  R('member_id', description='Mute 指定直属业务成员；Solo 指定直属或嵌套团队的实际业务成员；成员已移出时只能关闭已有设置'),
                  R('control', description='mute 隐藏门面对话并排除自动路由，solo 进入成员对话', enum=('mute','solo')),
                  R('enabled', 'boolean', 'true 开启、false 关闭；Mute 不退出 Solo，退出 Solo 不改变 Mute')),
      result=(R('muted_member_ids', 'array', '修改后调用者设为 Mute 的成员'),
              R('solo_member_id', description='修改后调用者设为 Solo 的成员；空字符串表示未设置'),
              P('solo_member_title', description='嵌套 Solo 成员的标题'))),
)
