"""Named native page projections. The declaration retains the admission of its original owner."""
from ..declarations import FIXED, InstructionDeclaration, P, R, page_view as view


ADDRESS = R("address", description="资源地址")
NAMESPACE = R("namespace", description="当前调用者的关联命名空间")
KEY = R("key", description="命名空间内的关联键")
PREFERENCES = R("preferences", "object", "个人设置", replay=True)

DECLARATIONS = (
    view("GetPortalPreferences", "读取当前调用者的 Portal 设置。", (), (PREFERENCES,)),
    view("UpdatePortalPreferences", "合并当前调用者的设置并返回保存值。", (R("preferences", "object"),), (PREFERENCES,), write=True),
    view("ListUIAssociations", "读取调用者指定命名空间内的界面关联。", (NAMESPACE,), (R("namespace"), R("items", "array"))),
    view("PutUIAssociation", "保存调用者的一项界面关联。", (NAMESPACE, KEY, R("value", "object")), (R("association", "object", replay=True),), write=True),
    view("RemoveUIAssociation", "移除调用者的一项界面关联。", (NAMESPACE, KEY), (R("removed", "boolean", replay=True),), write=True),
    view("GetResourceReference", "读取资源引用及其可导航入口，包括 Resident 门面。", (ADDRESS,),
         (R("resource_id"), P("title"), P("url")), category="resource"),
    view("ListResourceFavorites", "读取当前调用者的收藏，保留已失效或不可访问的占位。", (), (R("items", "array"),)),
    view("SetResourceFavorite", "收藏或取消收藏一个资源。", (ADDRESS, R("favorite", "boolean")),
         (R("address", replay=True), R("favorite", "boolean", replay=True)), write=True),
    view("ListNavigationPages", "列出当前安装的原生页面路径。", (), (R("paths", "array"),)),
    view("QueryResourceCatalog", "读取带属性和分面的资源目录页。",
         (P("q"), P("resource_types", "array"), P("facets", "array"), P("projects", "array"), P("statuses", "array"),
          P("attribute_filters", "object"), P("offset", "integer"), P("limit", "integer"), P("include_attributes", "boolean")),
         (R("resources", "array"), P("total", "integer")), owner="resource", category="resource"),
    view("SuggestCatalogResources", "在调用者可见的资源中补全输入。",
         (P("q"), P("resource_type"), P("limit", "integer")), (R("resources", "array"),), owner="resource", category="resource"),
    view("GetCatalogRecord", "读取目录记录及其展示属性。", (R("resource_id"),), (R("resource_id"),), owner="resource", category="resource"),
    view("GetResourceIndexStatus", "读取当前资源索引状态。", (), (P("status"),), owner="resource", category="resource"),
    view("RefreshResourceIndex", "请求刷新资源索引并按需等待。", (P("adapters", "array", items={"type": "string"}), P("wait", "boolean"), P("timeout", "number")),
         (P("status"),), owner="resource", category="resource", write=True),
)

DECLARATIONS += (
    view("GetPortalAvatarSettings", "读取自己的头像与可选头像。", (), (P("avatar", "object"), R("sprites", "array"))),
    view("GetDisplayAvatar", "读取主体或范围的公开展示头像。", (R("kind", enum=("principal", "lineage", "project")), R("id")), (P("avatar", "object"), P("title"))),
    view("ListMentionPrincipals", "列出原生提及目录中的人类和智能体。", (), (R("items", "array"),)),
    view("ListBackpackPrincipals", "列出当前用户背包目录中的主体。", (P("query"), P("offset", "integer"), P("limit", "integer")), (R("users", "array"), R("residents", "array")), session=True),
    view("GetPrincipalBackpack", "读取选中主体对当前用户可见的背包。", (R("principal"),), (P("possessions", "array"),), session=True),
    view("GetAgentStatusSummary", "读取当前调用者的代理状态摘要。", (), (P("status"),), category="environment"),
    view("RefreshAgentStatusSummary", "立即刷新当前用户的代理状态摘要。", (), (P("status"),), category="environment", session=True),
    view("GetAgentUsageSummary", "读取当前用户的用量汇总，可显式刷新。", (P("refresh", "boolean"),), (P("status"),), category="environment", session=True),
    view("GetActiveAgentOverview", "读取当前用户可见的活跃执行。", (), (P("running_runs", "array"),), category="environment", session=True),
    view("GetScheduledTriggerOverview", "读取计划与触发执行的状态。", (P("fresh", "boolean"), P("refresh", "boolean")), (P("items", "array"),), category="environment", session=True),
    view("GetAccountResidentOverview", "读取单个执行或 Model API 账户上的 Resident 摘要。",
         (R("account_id"), P("account_scope", enum=("execution", "model_api"))), (R("account_id"),), category="environment", session=True),
    view("GetResidentSidebar", "读取当前调用者的 Resident 侧栏。", (), (P("residents", "array"),), category="resident"),
    view("GetResidentShortcuts", "读取当前调用者的 Resident 快捷入口。", (), (P("shortcuts", "array"),), category="resident"),
    view("GetResidentNavigationTarget", "读取 Resident 的导航身份。", (R("resident_id"),), (R("resident_id"), R("lineage_id")), category="resident"),
    view("GetResidentChatProjection", "读取当前调用者可见的 Resident 会话投影。", (R("resident_id"),), (P("resident_id"),), category="resident"),
    view("GetNavigationFavoriteStatuses", "读取收藏目标的当前状态并清理已删除目标。", (), (P("items", "array"),)),
    view("GetResidentRuntimeCatalog", "读取 Resident 路由或指定账户的运行配置目录。",
         (P("resident_id"), P("backend"), P("account_id"), P("include_backends", "boolean")), (P("models", "array"), P("backends", "array")), category="resident"),
    view("SearchResidentDiscoveries", "按需求搜索合适的 Resident。", (R("query"), P("limit", "integer"), P("resident_ids", "array")), (P("results", "array"),), category="resident"),
    view("StartResidentRecommendation", "请求推荐 Resident。", (R("query"), P("limit", "integer"), P("resident_ids", "array")), (P("resident_id"), P("message_id")), write=True, category="resident"),
    view("GetLatestResidentRecommendation", "读取当前调用者最近的推荐。", (), (R("status"),), category="resident"),
    view("GetResidentRecommendationResult", "读取推荐请求的结果。", (R("resident_id"), R("message_id")), (R("status"),), category="resident"),
    view("SearchRoutingEvalResidents", "查询路由校正使用的 Resident 目录。", (P("query"), P("limit", "integer")), (P("residents", "array"),), category="resident"),
    view("SubmitRoutingEvalCorrection", "保存路由评估的校正。", (R("query"), P("predicted", "array"), P("ground_truth_resident_id"), P("ground_truth_action"), P("rationale")), (P("status"),), write=True, category="resident"),
)

RESIDENT = R("resident_id")
LINEAGE = R("lineage_id")
DECLARATIONS += (
    InstructionDeclaration(name="GetResidentToolSettings", owner="web", category="resident", decides=FIXED,
                           description="读取 Resident 的当前工具配置与编辑能力。", parameters=(RESIDENT,),
                           result=(R("resident", "object"), R("missing_tool_refs", "array"))),
    view("ListResidentForwardTargets", "列出调用者可以转发到的目标。",
         tuple(P(key, allow_empty=True) for key in ("scope_id", "lineage_id", "resident_id", "preferred_lineage_id")),
         (P("residents", "array"),), category="resident"),
    view("GetResidentRestartOptions", "读取 Resident 可用的会话重启选项。", (RESIDENT,), (P("options", "array"),), category="resident"),
    view("GetResidentWatchboard", "读取 Resident 观察面板及安装描述。", (RESIDENT,), (R("watchboard", "object"),), category="resident"),
    view("RunWatchboardApplicationAction", "运行已安装观察面板声明的操作。", (RESIDENT, R("application_id"), R("operation"), P("args", "object")),
         (P("result", "object"),), write=True, category="resident"),
    view("GetLineageDirectory", "读取调用者可见的 Lineage 目录。", (), (P("lineages", "array"),), category="lineage_definition"),
    view("GetLineageNodeMessageCounts", "读取 Lineage 的节点消息数。", (LINEAGE,), (P("counts", "object"),), category="lineage_definition"),
    view("GetLineageNodeMetadata", "读取 Lineage 中指定 Resident 的节点资料。", (LINEAGE, RESIDENT), (P("schema"),), category="lineage_definition"),
    view("GetConversationIndexPage", "按当前调用者读取一页会话摘要或指定 Resident 的最新摘要。",
         (P("resident_id"), P("page_token"), P("page_size", "integer")), (R("entries", "array"), P("next_page_token")), category="conversation"),
    view("GetDailyNews", "读取指定版别的今日新闻。", (P("edition"),), (P("content"), P("status"))),
)


def knowledge(name, description, parameters, result, write=False):
    return view(name, description, parameters, result, write=write, category="resource", session=True)


KB = R("kb_id")
ARCHIVE = R("archive_id")
SCOPE = P("resource_scope")
SEARCH = R("search_id")
DECLARATIONS += (
    knowledge("GetKnowledgeIndex", "读取可见知识的索引页。",
              (P("active_only", "boolean"), P("exclude_specialized", "boolean"), P("semantic"), P("offset", "integer"), P("limit", "integer"), P("refresh", "boolean"), P("wait", "number")), (R("items", "array"), P("page", "object"))),
    knowledge("GetKnowledgeItem", "按 ID 读取知识条目。", (KB,), (R("kb_id"),)),
    knowledge("GetKnowledgeGraph", "读取整个可见知识图或条目邻接图。", (P("kb_id"), P("refresh", "boolean")), (R("nodes", "array"), R("edges", "array"))),
    knowledge("GetKnowledgeDetail", "读取知识文件详情。", (KB,), (P("text"),)),
    knowledge("SaveKnowledgeDetail", "保存知识文件并通知目录。", (KB, R("text", allow_empty=True), P("expected_version", "any")), (P("text"),), True),
    knowledge("DeleteKnowledgeDetail", "移除知识条目及其所属文件。", (KB,), (R("deleted", "boolean", replay=True), P("kb_id", replay=True)), True),
    knowledge("GetKnowledgeChat", "读取知识条目绑定的聊天。", (KB, P("project_id")), (P("resident_id"),)),
    knowledge("PrepareKnowledgeChat", "准备条目聊天的发送或设置操作。", (KB, P("message"), P("purpose", enum=("send", "settings")), P("project_id")), (P("resident_id"),), True),
    knowledge("ListKnowledgeArchives", "列出当前用户的知识归档任务。", (P("limit", "integer"),), (R("jobs", "array"),)),
    knowledge("GetKnowledgeArchive", "读取一个归档任务的状态。", (ARCHIVE,), (R("job", "object"),)),
    knowledge("CreateKnowledgeArchive", "提交原始材料建立归档任务。",
              (P("source_kind"), P("title", allow_empty=True), P("project_hint", allow_empty=True), P("archive_policy"), P("user_hint", allow_empty=True), P("source_text", allow_empty=True), P("source_items", "array")),
              (R("job", "object"),), True),
    knowledge("SendKnowledgeArchiveMessage", "向归档任务发送消息。", (ARCHIVE, R("content"), P("message_id"), P("input_media", "array")), (R("job", "object"),), True),
    knowledge("UpdateArchiveCandidates", "更新归档候选条目。", (ARCHIVE, R("candidates", "array")), (R("job", "object"),), True),
    knowledge("GenerateArchiveDrafts", "生成所选条目的归档草稿。", (ARCHIVE,), (R("job", "object"),), True),
    knowledge("SaveArchiveDraft", "保存指定归档草稿。", (ARCHIVE, R("draft_id"), R("content", allow_empty=True)), (R("job", "object"),), True),
    knowledge("ApplyArchiveDrafts", "正式应用所选归档草稿并更新索引。", (ARCHIVE, R("draft_ids", "array")), (P("job", "object"),), True),
    knowledge("DeleteKnowledgeArchive", "删除当前用户的指定归档任务。", (ARCHIVE,), (P("deleted", "boolean"),), True),
    view("ListCatalogSemanticSearches", "列出当前调用者可见的目录语义检索。", (SCOPE,), (R("searches", "array"),), category="resource"),
    view("StartCatalogSemanticSearch", "在所选资源目录启动语义检索。", (SCOPE, R("query")), (SEARCH,), category="resource", write=True),
    view("RefreshCatalogSemanticSearch", "刷新已有目录语义检索。", (SCOPE, SEARCH), (SEARCH,), category="resource", write=True),
    view("DeleteCatalogSemanticSearch", "取消并删除一个目录语义检索。", (SCOPE, SEARCH), (SEARCH,), category="resource", write=True),
)

DECLARATIONS += (
    view("ReadLinkedWorkspaceFile", "按现有路径授权读取预览及知识元数据。", (R("path"), P("meta_only", "boolean")), (R("path"), P("kind")), category="resource"),
)
