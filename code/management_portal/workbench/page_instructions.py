"""Native workbench page declarations of the installed Workbench owner."""
from management_portal.hatg.declarations import P, R, page_view as view


WORKBENCH = R("workbench_id", description="已登记工作台的统一 ID")
JOB = R("job_id", description="工作台生成或反向修改任务的标识")
REVISION = R("expected_revision", "integer", "提交修改依据的版本，已变化时报告冲突")
DECLARATIONS = (
    view("ListWorkbenchEntries", "读取当前调用者可见的工作台目录，可按 Lineage 过滤。",
         (P("lineage_id", description="所属 Lineage 的稳定 ID"),), (R("workbenches", "array", "当前用户可见的工作台记录"), R("favorites", "array", "当前调用者的收藏列表"), R("actor", description="当前经过认证的操作主体"), P("builtins", "array", "可用的内置工作台定义"))),
    view("GetNativeWorkbench", "解析已安装的原生工作台。", (R("name", description="已登记的原生工作台名称"), P("panel", description="工作台内的功能区标识")), (R("workbench", "any", "工作台定义及其展示信息"), P("installation_view", "any", "当前安装状态与可执行的初始化操作"))),
    view("InitializeNativeWorkbench", "初始化已安装的原生工作台。", (R("name", description="已登记的原生工作台名称"),), (P("workbench_id", description="已登记工作台的统一 ID"),), write=True, target="name"),
    view("GetWorkbenchDefinition", "读取可见工作台的定义及编辑能力。", (WORKBENCH, P("published", "boolean", "是否读取已发布的版本"), P("panel", description="工作台内的功能区标识", allow_empty=True)), (R("workbench_id", description="已登记工作台的统一 ID"),)),
    view("GetWorkbenchActivationReport", "核对可管理工作台的启用条件。", (WORKBENCH,), (R("revision", "integer", "当前对象的修订版本"),)),
    view("GetWorkbenchGeneration", "读取当前用户的工作台生成任务。", (JOB,), (R("id", description="工作台生成或修改任务标识"),)),
    view("SetWorkbenchFavorite", "保存调用者的工作台收藏。", (WORKBENCH, R("favorite", "boolean", "是否已收藏该对象")), (R("favorites", "array", "当前调用者的收藏列表", replay=True),), write=True, target="workbench_id"),
    view("UpdateWorkbenchDefinition", "按版本更新工作台定义。", (WORKBENCH, REVISION, R("fields", "object", "要更新的工作台定义字段")), (R("workbench_id", description="已登记工作台的统一 ID"), R("revision", "integer", "当前对象的修订版本")), write=True, target="workbench_id"),
    view("PublishWorkbenchRevision", "发布指定工作台版本。", (WORKBENCH, REVISION), (R("workbench_id", description="已登记工作台的统一 ID"), R("revision", "integer", "当前对象的修订版本")), write=True, target="workbench_id"),
    view("DeleteWorkbenchDefinition", "删除可管理的工作台。", (WORKBENCH,), (R("deleted", description="是否已删除目标对象", replay=True),), write=True, target="workbench_id"),
    view("GenerateWorkbench", "提交工作台生成任务。", (R("request_id", description="发起生成或修改任务的请求标识"), R("lineage_id", description="所属 Lineage 的稳定 ID"), R("requirements", description="用户对工作台生成或修改的具体要求"), P("title", description="显示标题", allow_empty=True), P("workbench_id", description="已登记工作台的统一 ID", allow_empty=True)), (R("id", description="工作台生成或修改任务标识"),), write=True),
    view("StartWorkbenchReverse", "从工作台生成反向修改计划。", (WORKBENCH, R("request_id", description="发起生成或修改任务的请求标识"), P("requirements", description="用户对工作台生成或修改的具体要求", allow_empty=True)), (R("id", description="工作台生成或修改任务标识"),), write=True, target="workbench_id"),
    view("ReviseWorkbenchPlan", "按计划摘要保存变更。", (JOB, R("expected_plan_hash", description="修改所依据的计划内容摘要", allow_empty=True), R("plan", "object", "修改后的工作台计划")), (R("id", description="工作台生成或修改任务标识"),), write=True, target="job_id"),
    view("ApplyWorkbenchPlan", "确认并应用指定版本的计划。", (JOB, R("plan_hash", description="用户确认应用的计划摘要"), R("confirm", "boolean", "是否确认应用此计划")), (R("id", description="工作台生成或修改任务标识"),), write=True, target="job_id"),
    view("ListReleaseConfigurations", "列出发行面板中可见的配置。", (), (R("configs", "array", "当前可见的发行配置列表"),)),
    view("StartReleaseRun", "启动发布运行并冻结本次配置。", (
        R("request_key", description="由调用者固定的运行请求键"),
        R("mode", description="publish 或 full_test"), P("snapshot", "object", "本次运行的选择快照"),
        P("config_id", description="使用已保存的配置"), P("tau_validation", "boolean", "运行 TAU 验证"),
        P("provenance", "object", "运行来源")),
        (R("run_id", description="发布运行 ID"),), write=True, session=True, target="request_key"),
    view("SaveReleaseConfiguration", "保存命名的发行配置。", (R("config_id", description="由客户端分配的稳定发行配置 ID"), R("name", description="配置名称"), R("snapshot", "object", "要保存的发行配置快照")), (R("config_id", description="保存的配置 ID"), R("name", description="配置名称", replay=True)), write=True, target="config_id"),
)

PANEL = P("panel", description="工作台内的功能区标识", allow_empty=True)
PREVIEW = P("preview", "boolean", "是否使用工作台预览定义")
DECLARATIONS += (
    view("GetWorkbenchFacade", "解析当前页面或功能区绑定的门面。", (WORKBENCH, PANEL, PREVIEW), (R("resident_id", description="Resident 的稳定 ID"), R("lineage_id", description="所属 Lineage 的稳定 ID"))),
    view("GetWorkbenchPanelState", "读取工作台中当前用户的功能区状态。", (WORKBENCH, PANEL), (P("value", "any", "当前用户在此工作台功能区的状态"),)),
    view("SaveWorkbenchPanelState", "保存工作台中当前用户的功能区状态。", (WORKBENCH, PANEL, R("value", "object", "当前用户在此工作台功能区的状态")), (P("value", "any", "当前用户在此工作台功能区的状态"),), write=True, target="workbench_id"),
    view("ResolveWorkbenchObject", "在可读工作台中解析语义对象。", (WORKBENCH, PREVIEW, R("object", "any", "要解析的工作台语义对象")), (P("ref", description="解析后的对象引用"),)),
    view("ObserveWorkbenchReferences", "读取可见工作台的一批对象引用。", (WORKBENCH, PREVIEW, R("refs", "array", "要观察的对象引用列表")), (R("references", "array", "通过读取授权的引用状态"),)),
    view("BrowseWorkbenchDirectories", "按工作台与目录的读取授权浏览目录。", (WORKBENCH, P("path", description="目标文件或目录的路径"), P("after", description="上一页最后返回的目录位置", allow_empty=True)), (R("directories", "array", "当前页可见的目录"),)),
)
