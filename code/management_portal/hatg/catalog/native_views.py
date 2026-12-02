"""Named native page projections. The declaration retains the admission of its original owner."""
from ..declarations import CURSOR, NEXT_CURSOR, FIXED, InstructionDeclaration, P, R, page_view as view


ADDRESS = R("address", description="资源地址")
NAMESPACE = R("namespace", description="当前调用者的关联命名空间")
KEY = R("key", description="命名空间内的关联键")
PREFERENCES = R("preferences", "object", "个人设置", replay=True)

DECLARATIONS = (
    view("GetPortalPreferences", "读取当前调用者的 Portal 设置。", (), (PREFERENCES,)),
    view("UpdatePortalPreferences", "合并当前调用者的设置并返回保存值。", (R("preferences", "object", "需要合并到当前用户设置的字段"),), (PREFERENCES,), write=True),
    view("ListUIAssociations", "读取调用者指定命名空间内的界面关联。", (NAMESPACE,), (R("namespace", description="当前用户存放界面关联的命名空间"), R("items", "array", "当前命名空间内的界面关联列表"))),
    view("PutUIAssociation", "保存调用者的一项界面关联。", (NAMESPACE, KEY, R("value", "object", "写入指定关联键的结构化值")), (R("association", "object", "已保存的界面关联记录", replay=True),), write=True),
    view("RemoveUIAssociation", "移除调用者的一项界面关联。", (NAMESPACE, KEY), (R("removed", "boolean", "是否移除了该关联", replay=True),), write=True),
    view("GetResourceReference", "读取资源引用及其可导航入口，包括 Resident 门面。", (P("address", description="单个资源地址，与 addresses 二选一"),
          P("addresses", "array", "按输入顺序读取，最多 100 个；逐项失败返回 null", max_length=100, items={"type": "string"})),
         (P("items", "array", "与 addresses 一一对应的原单项对象或 null"), P("resource_id", description="目录中已登记的统一资源 ID"), P("title", description="显示标题"), P("url", description="打开资源详情的页面地址")), category="resource"),
    view("ListResourceFavorites", "读取当前调用者的收藏，保留已失效或不可访问的占位。", (), (R("items", "array", "当前用户的资源收藏"),)),
    view("SetResourceFavorite", "收藏或取消收藏一个资源。", (ADDRESS, R("favorite", "boolean", "是否已收藏该对象")),
         (R("address", description="收藏对象的统一资源地址", replay=True), R("favorite", "boolean", "是否已收藏该对象", replay=True)), write=True, target="address"),
    view("ListNavigationPages", "列出当前安装的原生页面路径。", (), (R("paths", "array", "可以导航到的已安装页面路径"),)),
    view("QueryResourceCatalog", "读取带属性和分面的资源目录页。",
         (P("q", description="匹配资源标题或属性的搜索文本"), P("resource_types", "array", "包含在目录查询中的资源类型"), P("facets", "array", "结果必须同时具有的资源分面"), P("projects", "array", "按所属 Project 过滤的 ID 列表"), P("statuses", "array", "按资源状态过滤的值列表"),
          P("attribute_filters", "object", "按属性名指定的目录筛选条件"), CURSOR(), P("offset", "integer", "从排序后第几项开始读取，从 0 起算"), P("limit", "integer", "本次最多返回的条目数"), P("include_attributes", "boolean", "是否返回资源的展示属性")),
         (NEXT_CURSOR(), R("resources", "array", "当前可见并符合筛选条件的资源记录"), P("total", "integer", "满足条件的可见资源总数")), owner="resource", category="resource"),
    view("SuggestCatalogResources", "在调用者可见的资源中补全输入。",
         (P("q", description="匹配资源标题或属性的搜索文本"), P("resource_type", description="限定候选项的资源类型键"), P("limit", "integer", "本次最多返回的条目数")), (R("resources", "array", "当前可见并符合筛选条件的资源记录"),), owner="resource", category="resource"),
    view("GetCatalogRecord", "读取目录记录及其展示属性。", (R("resource_id", description="目录中已登记的统一资源 ID"),), (R("resource_id", description="目录中已登记的统一资源 ID"),), owner="resource", category="resource"),
    view("GetResourceIndexStatus", "读取当前资源索引状态。", (), (P("status", description="当前操作或任务的状态"),), owner="resource", category="resource"),
    view("RefreshResourceIndex", "请求刷新资源索引并按需等待。", (P("adapters", "array", "需要刷新的索引适配器名称", items={"type": "string"}), P("wait", "boolean", "等待知识索引刷新的秒数"), P("timeout", "number", "等待索引刷新的最长秒数")),
         (P("status", description="当前操作或任务的状态"),), owner="resource", category="resource", write=True),
)

DECLARATIONS += (
    view("GetPortalAvatarSettings", "读取自己的头像与可选头像。", (), (P("avatar", "object", "当前选定的头像描述"), R("sprites", "array", "可选的头像素材列表"))),
    view("GetDisplayAvatar", "读取主体或范围的公开展示头像。",
         (R("kind", description="头像所属对象的种类", enum=("principal", "lineage", "project")),
          P("id", description="单个主体、Lineage 或 Project 标识，与 ids 互斥"),
          P("ids", "array", "仅限 principal，按输入顺序批量读取，最多 100 个", items={"type": "string"}, max_length=100)),
         (P("avatar", "object", "当前选定的头像描述"), P("title", description="显示标题"),
          P("items", "array", "批量时按输入顺序返回单项对象或 null"))),
    view("ListMentionPrincipals", "列出原生提及目录中的人类和智能体。", (), (R("items", "array", "可被提及的主体列表"),)),
    view("ListBackpackPrincipals", "列出当前用户背包目录中的主体。", (P("query", description="用于匹配候选项的查询文本"), CURSOR(), P("offset", "integer", "从排序后第几项开始读取，从 0 起算"), P("limit", "integer", "本次最多返回的条目数")), (NEXT_CURSOR(), R("users", "array", "符合查询的用户列表，Resident 分页独立"), R("residents", "array", "当前调用者可见的 Resident 列表")), session=True),
    view("GetPrincipalBackpack", "读取选中主体对当前用户可见的背包。", (R("principal", description="要查看背包的主体标识"),), (P("possessions", "array", "该主体背包中可见的持有物"),), session=True),
    view("GetAgentStatusSummary", "读取当前调用者的代理状态摘要。", (), (P("status", description="当前操作或任务的状态"),), category="environment"),
    view("RefreshAgentStatusSummary", "立即刷新当前用户的代理状态摘要。", (), (P("status", description="当前操作或任务的状态"),), category="environment", session=True),
    view("GetAgentUsageSummary", "读取当前用户的用量汇总，可显式刷新。", (P("refresh", "boolean", "是否请求重新加载当前数据"),), (P("status", description="当前操作或任务的状态"),), category="environment", session=True),
    view("GetActiveAgentOverview", "读取当前用户可见的活跃执行。", (), (P("running_runs", "array", "活跃执行的摘要列表"),), category="environment", session=True),
    view("GetScheduledTriggerOverview", "读取计划与触发执行的状态。", (P("fresh", "boolean", "是否要求最新的调度摘要"), P("refresh", "boolean", "是否请求重新加载当前数据")), (P("items", "array", "可见的计划与触发执行"),), category="environment", session=True),
    view("GetAccountResidentOverview", "读取单个执行或 Model API 账户上的 Resident 摘要。",
         (R("account_id", description="执行账号或模型接口的登记 ID"), P("account_scope", description="账号属于执行后端或模型接口", enum=("execution", "model_api"))), (R("account_id", description="执行账号或模型接口的登记 ID"),), category="environment", session=True),
    view("GetResidentSidebar", "读取当前调用者的 Resident 侧栏。", (), (P("residents", "array", "当前调用者可见的 Resident 列表"),), category="resident"),
    view("GetResidentShortcuts", "读取当前调用者的 Resident 快捷入口。", (), (P("shortcuts", "array", "当前主体的 Resident 快捷入口"),), category="resident"),
    view("GetResidentNavigationTarget", "读取 Resident 的导航身份。", (R("resident_id", description="Resident 的稳定 ID"),), (R("resident_id", description="Resident 的稳定 ID"), R("lineage_id", description="所属 Lineage 的稳定 ID")), category="resident"),
    view("GetResidentChatProjection", "读取当前调用者可见的 Resident 会话投影。", (R("resident_id", description="Resident 的稳定 ID"),), (P("resident_id", description="Resident 的稳定 ID"),), category="resident"),
    view("GetNavigationFavoriteStatuses", "读取收藏目标的当前状态并清理已删除目标。", (), (P("items", "array", "收藏目标的当前状态"),)),
    view("GetResidentRuntimeCatalog", "读取 Resident 路由或指定账户的运行配置目录。",
         (P("resident_id", description="Resident 的稳定 ID"), P("backend", description="筛选运行目录的 Backend 名称"), P("account_id", description="执行账号或模型接口的登记 ID"), P("include_backends", "boolean", "是否附带可用后端目录")), (P("models", "array", "所选运行配置下的可用模型"), P("backends", "array", "当前安装支持的后端信息")), category="resident"),
    view("SearchResidentDiscoveries", "按需求搜索合适的 Resident。", (R("query", description="用于匹配候选项的查询文本"), P("limit", "integer", "本次最多返回的条目数"), P("resident_ids", "array", "将检索限制到这些候选 Resident")), (P("results", "array", "匹配需求的 Resident 及匹配信息"),), category="resident"),
    view("StartResidentRecommendation", "请求推荐 Resident。", (R("query", description="用于匹配候选项的查询文本"), P("limit", "integer", "本次最多返回的条目数"), P("resident_ids", "array", "将检索限制到这些候选 Resident")), (P("resident_id", description="Resident 的稳定 ID"), P("message_id", description="消息的稳定 ID")), write=True, category="resident"),
    view("GetLatestResidentRecommendation", "读取当前调用者最近的推荐。", (), (R("status", description="当前操作或任务的状态"),), category="resident"),
    view("GetResidentRecommendationResult", "读取推荐请求的结果。", (R("resident_id", description="Resident 的稳定 ID"), R("message_id", description="消息的稳定 ID")), (R("status", description="当前操作或任务的状态"),), category="resident"),
    view("SearchRoutingEvalResidents", "查询路由校正使用的 Resident 目录。", (P("query", description="用于匹配候选项的查询文本"), P("limit", "integer", "本次最多返回的条目数")), (P("residents", "array", "当前调用者可见的 Resident 列表"),), category="resident"),
    view("SubmitRoutingEvalCorrection", "保存路由评估的校正。", (R("query", description="用于匹配候选项的查询文本"), P("predicted", "array", "需要校正的原始预测列表"), P("ground_truth_resident_id", description="校正后应选择的 Resident"), P("ground_truth_action", description="校正后应执行的动作"), P("rationale", description="给出本次校正的理由")), (P("status", description="当前操作或任务的状态"),), write=True, category="resident"),
)

RESIDENT = R("resident_id", description="Resident 的稳定 ID")
LINEAGE = R("lineage_id", description="所属 Lineage 的稳定 ID")
DECLARATIONS += (
    InstructionDeclaration(name="GetResidentToolSettings", owner="web", category="resident", decides=FIXED,
                           description="读取 Resident 的当前工具配置与编辑能力。", parameters=(RESIDENT,),
                           result=(R("resident", "object", "Resident 的工具配置及当前调用者可用操作"), R("missing_tool_refs", "array", "已配置但未能解析的工具引用"))),
    view("ListResidentForwardTargets", "列出调用者可以转发到的目标。",
         (P("scope_id", description="转发目录的范围 ID", allow_empty=True),
          P("lineage_id", description="限制候选项的 Lineage", allow_empty=True),
          P("resident_id", description="发起转发的 Resident", allow_empty=True),
          P("preferred_lineage_id", description="优先展示的 Lineage", allow_empty=True)),
         (P("residents", "array", "当前调用者可见的 Resident 列表"),), category="resident"),
    view("GetResidentRestartOptions", "读取 Resident 可用的会话重启选项。", (RESIDENT,), (P("options", "array", "可用于此 Resident 的重启选项"),), category="resident"),
    view("GetResidentWatchboard", "读取 Resident 观察面板及安装描述。", (RESIDENT,), (R("watchboard", "object", "该 Resident 的观察面板及安装信息"),), category="resident"),
    view("RunWatchboardApplicationAction", "运行已安装观察面板声明的操作。", (RESIDENT, R("application_id", description="面板上已安装应用的标识"), R("operation", description="要执行的应用操作名称"), P("args", "object", "所选操作的业务参数")),
         (P("result", "object", "应用操作返回的结果"),), write=True, category="resident", target="resident_id"),
    view("GetLineageDirectory", "读取调用者可见的 Lineage 目录。", (), (P("lineages", "array", "当前调用者可见的 Lineage 列表"),), category="lineage_definition"),
    view("GetLineageNodeMessageCounts", "读取 Lineage 的节点消息数。", (LINEAGE,), (P("counts", "object", "按节点索引的消息数量"),), category="lineage_definition"),
    view("GetLineageNodeMetadata", "读取 Lineage 中指定 Resident 的节点资料。", (LINEAGE, RESIDENT), (P("schema", description="结果采用的结构版本标识"),), category="lineage_definition"),
    view("GetConversationIndexPage", "按当前调用者读取一页会话摘要或指定 Resident 的最新摘要。",
         (P("resident_id", description="Resident 的稳定 ID"), CURSOR(), P("limit", "integer", "每页最多读取的会话摘要数量", minimum=1), P("page_token", description="上一页返回的会话索引续读令牌"), P("page_size", "integer", "本次最多读取的会话摘要数量")), (NEXT_CURSOR(), R("entries", "array", "本页可见会话的索引摘要"), P("next_page_token", description="下一页会话索引的令牌")), category="conversation"),
    view("GetDailyNews", "读取指定版别的今日新闻。", (P("edition", description="要读取的新闻版别"),), (P("content", description="本次操作的正文"), P("status", description="当前操作或任务的状态"))),
)


def knowledge(name, description, parameters, result, write=False, *, target=""):
    return view(name, description, parameters, result, write=write, category="resource", session=True, target=target)


KB = R("kb_id", description="知识条目的统一标识")
ARCHIVE = R("archive_id", description="当前用户的知识归档任务 ID")
SCOPE = P("resource_scope", description="资源目录类别 knowledge、skill、repo、article、experiment 或已启用的 paper，省略时读取 knowledge")
SEARCH = R("search_id", description="语义检索任务的稳定 ID")
DECLARATIONS += (
    knowledge("GetKnowledgeIndex", "读取可见知识的索引页。",
              (P("active_only", "boolean", "是否仅列出现行知识条目"), P("exclude_specialized", "boolean", "是否排除 Skill 与实验类条目"), P("semantic", description="使用已有语义检索的任务 ID"), CURSOR(), P("offset", "integer", "从排序后第几项开始读取，从 0 起算"), P("limit", "integer", "本次最多返回的条目数"), P("refresh", "boolean", "是否请求重新加载当前数据"), P("wait", "number", "等待知识索引刷新的秒数")), (NEXT_CURSOR(), R("items", "array", "当前页的可见知识条目"), P("page", "object", "当前知识页的位置和分页信息"))),
    knowledge("GetKnowledgeItem", "按 ID 读取知识条目。", (KB,), (R("kb_id", description="知识条目的统一标识"),)),
    knowledge("GetKnowledgeGraph", "读取整个可见知识图或条目邻接图。", (P("kb_id", description="知识条目的统一标识"), P("refresh", "boolean", "是否请求重新加载当前数据")), (R("nodes", "array", "知识图中可见的节点"), R("edges", "array", "连接可见节点的知识引用关系"))),
    knowledge("GetKnowledgeDetail", "读取知识文件详情。", (KB,), (P("text", description="条目正文文本"),)),
    knowledge("SaveKnowledgeDetail", "保存知识文件并通知目录。text 和 body 必须且只能提供一个，均允许空字符串。",
              (KB, P("text", description="包含元数据的完整文本", allow_empty=True),
               P("body", description="仅替换知识主文件正文，保留元数据", allow_empty=True),
               P("expected_version", "any", "打开正文时的知识版本；保存时由知识服务比较")),
              (P("text", description="条目正文文本"),), True, target="kb_id"),
    knowledge("DeleteKnowledgeDetail", "移除知识条目及其所属文件。", (KB,), (R("deleted", "boolean", "是否已删除目标对象", replay=True), P("kb_id", description="知识条目的统一标识", replay=True)), True, target="kb_id"),
    knowledge("GetKnowledgeChat", "读取知识条目绑定的聊天。", (KB, P("project_id", description="所属 Project 的登记 ID")), (P("resident_id", description="Resident 的稳定 ID"),)),
    knowledge("PrepareKnowledgeChat", "准备条目聊天的发送或设置操作。", (KB, P("message", description="准备发送给条目聊天的消息"), P("purpose", description="准备发送消息或设置会话", enum=("send", "settings")), P("project_id", description="所属 Project 的登记 ID")), (P("resident_id", description="Resident 的稳定 ID"),), True, target="kb_id"),
    knowledge("ListKnowledgeArchives", "列出当前用户的知识归档任务。", (P("limit", "integer", "本次最多返回的条目数"),), (R("jobs", "array", "当前可见的任务及其状态"),)),
    knowledge("GetKnowledgeArchive", "读取一个归档任务的状态。", (ARCHIVE,), (R("job", "object", "后台任务及其当前状态"),)),
    knowledge("CreateKnowledgeArchive", "提交原始材料建立归档任务。",
              (P("source_kind", description="归档原材料的来源类别"), P("title", description="显示标题", allow_empty=True), P("project_hint", description="建议归档到的 Project", allow_empty=True), P("archive_policy", description="本次归档使用的条目整理策略"), P("user_hint", description="用户对归档内容的补充要求", allow_empty=True), P("source_text", description="用于归档的原始材料文本", allow_empty=True), P("source_items", "array", "提交归档的结构化材料列表")),
              (R("job", "object", "后台任务及其当前状态"),), True),
    knowledge("SendKnowledgeArchiveMessage", "向归档任务发送消息。", (ARCHIVE, R("content", description="本次操作的正文"), P("message_id", description="消息的稳定 ID"), P("input_media", "array", "附加到归档消息的媒体引用")), (R("job", "object", "后台任务及其当前状态"),), True, target="archive_id"),
    knowledge("UpdateArchiveCandidates", "更新归档候选条目。", (ARCHIVE, R("candidates", "array", "更新后的归档候选条目列表")), (R("job", "object", "后台任务及其当前状态"),), True, target="archive_id"),
    knowledge("GenerateArchiveDrafts", "生成所选条目的归档草稿。", (ARCHIVE,), (R("job", "object", "后台任务及其当前状态"),), True, target="archive_id"),
    knowledge("SaveArchiveDraft", "保存指定归档草稿。", (ARCHIVE, R("draft_id", description="归档任务内的草稿标识"), R("content", description="本次操作的正文", allow_empty=True)), (R("job", "object", "后台任务及其当前状态"),), True, target="archive_id"),
    knowledge("ApplyArchiveDrafts", "正式应用所选归档草稿并更新索引。", (ARCHIVE, R("draft_ids", "array", "本次应用的归档草稿标识列表")), (P("job", "object", "后台任务及其当前状态"),), True, target="archive_id"),
    knowledge("DeleteKnowledgeArchive", "删除当前用户的指定归档任务。", (ARCHIVE,), (P("deleted", "boolean", "是否已删除目标对象"),), True, target="archive_id"),
    view("ListCatalogSemanticSearches", "列出当前调用者可见的目录语义检索。", (SCOPE,), (R("searches", "array", "当前主体在该目录内可见的检索任务"),), category="resource"),
    view("StartCatalogSemanticSearch", "在所选资源目录启动语义检索。", (SCOPE, R("query", description="用于匹配候选项的查询文本"), P("project_id", description="Paper 检索可选的工程筛选")), (SEARCH,), category="resource", write=True),
    view("RefreshCatalogSemanticSearch", "刷新已有目录语义检索。", (SCOPE, SEARCH), (SEARCH,), category="resource", write=True, target="search_id"),
    view("DeleteCatalogSemanticSearch", "取消并删除一个目录语义检索。", (SCOPE, SEARCH), (SEARCH,), category="resource", write=True, target="search_id"),
)

DECLARATIONS += (
    view("ReadLinkedWorkspaceFile", "按现有路径授权读取预览及知识元数据。", (R("path", description="目标文件或目录的路径"), P("meta_only", "boolean", "仅返回文件元数据")), (R("path", description="目标文件或目录的路径"), P("kind", description="文件预览的内容种类")), category="resource"),
)
