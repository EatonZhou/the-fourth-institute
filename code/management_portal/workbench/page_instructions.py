"""Native workbench page declarations of the installed Workbench owner."""
from management_portal.hatg.declarations import P, R, page_view as view


WORKBENCH = R("workbench_id")
JOB = R("job_id")
REVISION = R("expected_revision", "integer")
DECLARATIONS = (
    view("ListWorkbenchEntries", "读取当前调用者可见的工作台目录，可按 Lineage 过滤。",
         (P("lineage_id"),), (R("workbenches", "array"), R("favorites", "array"), R("actor"), P("builtins", "array"))),
    view("GetNativeWorkbench", "解析已安装的原生工作台。", (R("name"), P("panel")), (R("workbench", "any"), P("installation_view", "any"))),
    view("InitializeNativeWorkbench", "初始化已安装的原生工作台。", (R("name"),), (P("workbench_id"),), write=True),
    view("GetWorkbenchDefinition", "读取可见工作台的定义及编辑能力。", (WORKBENCH, P("published", "boolean"), P("panel", allow_empty=True)), (R("workbench_id"),)),
    view("GetWorkbenchActivationReport", "核对可管理工作台的启用条件。", (WORKBENCH,), (R("revision", "integer"),)),
    view("GetWorkbenchGeneration", "读取当前用户的工作台生成任务。", (JOB,), (R("id"),)),
    view("SetWorkbenchFavorite", "保存调用者的工作台收藏。", (WORKBENCH, R("favorite", "boolean")), (R("favorites", "array", replay=True),), write=True),
    view("UpdateWorkbenchDefinition", "按版本更新工作台定义。", (WORKBENCH, REVISION, R("fields", "object")), (R("workbench_id"), R("revision", "integer")), write=True),
    view("PublishWorkbenchRevision", "发布指定工作台版本。", (WORKBENCH, REVISION), (R("workbench_id"), R("revision", "integer")), write=True),
    view("DeleteWorkbenchDefinition", "删除可管理的工作台。", (WORKBENCH,), (R("deleted", replay=True),), write=True),
    view("GenerateWorkbench", "提交工作台生成任务。", (R("request_id"), R("lineage_id"), R("requirements"), P("title", allow_empty=True), P("workbench_id", allow_empty=True)), (R("id"),), write=True),
    view("StartWorkbenchReverse", "从工作台生成反向修改计划。", (WORKBENCH, R("request_id"), P("requirements", allow_empty=True)), (R("id"),), write=True),
    view("ReviseWorkbenchPlan", "按计划摘要保存变更。", (JOB, R("expected_plan_hash", allow_empty=True), R("plan", "object")), (R("id"),), write=True),
    view("ApplyWorkbenchPlan", "确认并应用指定版本的计划。", (JOB, R("plan_hash"), R("confirm", "boolean")), (R("id"),), write=True),
    view("ListReleaseConfigurations", "列出发行面板中可见的配置。", (), (R("configs", "array"),)),
    view("SaveReleaseConfiguration", "保存命名的发行配置。", (R("name"), R("snapshot", "object")), (P("config", "object"),), write=True),
)

PANEL = P("panel", allow_empty=True)
PREVIEW = P("preview", "boolean")
DECLARATIONS += (
    view("GetWorkbenchFacade", "解析当前页面或功能区绑定的门面。", (WORKBENCH, PANEL, PREVIEW), (R("resident_id"), R("lineage_id"))),
    view("GetWorkbenchPanelState", "读取工作台中当前用户的功能区状态。", (WORKBENCH, PANEL), (P("value", "any"),)),
    view("SaveWorkbenchPanelState", "保存工作台中当前用户的功能区状态。", (WORKBENCH, PANEL, R("value", "object")), (P("value", "any"),), write=True),
    view("ResolveWorkbenchObject", "在可读工作台中解析语义对象。", (WORKBENCH, PREVIEW, R("object", "any")), (P("ref"),)),
    view("ObserveWorkbenchReferences", "读取可见工作台的一批对象引用。", (WORKBENCH, PREVIEW, R("refs", "array")), (R("references", "array"),)),
    view("BrowseWorkbenchDirectories", "按工作台与目录的读取授权浏览目录。", (WORKBENCH, P("path"), P("after", allow_empty=True)), (R("directories", "array"),)),
)
