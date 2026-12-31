"""Page operations of the WALL feature Tool (decision_06defc47e960)."""

from management_portal.hatg.declarations import FIXED, On, P, R
from management_portal.tools.tool_contracts import ToolDeclaration

PROJECT = R("project", description="WALL 工程键，与 Portal Project ID 分开")
BLOCK = R("block", description="当前工程的点地址")
REVISION = R("read_revision", description="详情上次返回的内容标记")
ROUTE = P("backend_route_id", description="工程支持的执行路由")
POINT = (P("title", description="显示标题"), P("content", description="本次操作的正文"), P("importance", "integer", "点的重要程度"), P("related", "array", "关联点的地址列表", items={"type": "string"}))
JOB = (PROJECT, R("search_id", description="语义检索任务的稳定 ID"))


def capability(name, description, parameters, *, mutates=False, result=(), decides=FIXED):
    return ToolDeclaration(
        tool="wall", name=name, discovery_group="application", description=description,
        parameters=(*parameters, P("lineage_id", description="Resident 调用时必填；按当前成员身份核实")),
        result=result, decides=decides, mutates=mutates,
    )


DECLARATIONS = (
    capability("ListWallProjects", "列出当前身份可见的 WALL 工程及登记能力。", (),
               result=(R("projects", "array", "当前主体可见的 WALL 工程"), R("capabilities", "object", "当前主体可执行的工程操作"))),
    capability("GetWallBoard", "读取工程墙面。传上次签名可得 unchanged；refresh 请求重扫。",
               (PROJECT, P("signature", description="上次读取的墙面签名，相同时可返回 unchanged"), P("refresh", "boolean", "是否请求重新加载当前数据")), result=(R("board", "object", "工程墙面及其当前签名"),)),
    capability("GetWallBlock", "按当前工程和权限读取点全文与阅读标记。", (PROJECT, BLOCK),
               result=(R("block", "object", "工程内的点或其点地址"), R("warnings", "array", "读取该点时产生的提示列表"))),
    capability("GetWallTestBinding", "按 Test Case 的当前设计点引用核查其 WALL 绑定。",
               (R("case_id", description="具有设计点引用的测试用例 ID"),), result=(R("case_id", description="具有设计点引用的测试用例 ID"), R("status", description="当前操作或任务的状态"), R("ref", "any", "已核对的设计点引用"), P("title", description="显示标题"), P("reason", description="绑定无法使用时的原因"), P("url", description="可打开该设计点的页面地址"))),
    capability("GetWallSource", "校验当前工程索引后读取授权的来源。", (PROJECT, R("source", description="工程索引中的来源引用")),
               result=(R("source_id", description="经校验的来源标识"), R("title", description="显示标题"), R("content", description="本次操作的正文"))),
    capability("PreviewWallDocumentation", "重新校验来源并生成文档下载预览。", (PROJECT,),
               result=(R("manifest", "object", "纳入文档预览的来源清单"), R("markdown", description="可下载的 Markdown 正文"), R("filename", description="建议的下载文件名"), R("document_sha256", description="文档内容的 SHA-256 摘要"))),
    capability("UnregisterWallProject", "注销当前 WALL 工程；活动任务须先停止，清理失败可重试。",
               (PROJECT, P("orphaned_project_id", description="清理父 Project 已不存在的登记时填写原 Project ID，需要 Portal 管理权限")),
               mutates=True, result=(R("removed", "boolean", "工程已注销"),)),
    capability("RegisterWallProject", "登记已有工程目录，需有目标 Project 的修改权限。",
               (R("root", description="要登记为 WALL 工程的已有目录"), R("project_id", description="所属 Project 的登记 ID"), P("title", description="显示标题")), mutates=True,
               result=(R("project", "object", "登记后的 WALL 工程记录"),), decides=(On("project_id", "project"),)),
    capability("CreateWallBlock", "在工程文档内创建点并维护索引。",
               (PROJECT, R("kind", description="新点的类别", enum=("design","improvement","inconsistency","direction")), *POINT),
               mutates=True, result=(R("block", "object", "工程内的点或其点地址"),)),
    capability("UpdateWallBlock", "修改现有点，保留来源文档结构。", (PROJECT, BLOCK, *POINT),
               mutates=True, result=(R("updated", "boolean", "点的内容是否已更新"), R("block", "object", "工程内的点或其点地址"))),
    capability("ApplyWallAction", "在当前工程发起、停止、讨论或处置指定工作。",
               (PROJECT, R("action", description="在该工程内执行的工作动作"), P("block", description="工程内的点或其点地址"), P("job_id", description="要处理的工程任务标识"), ROUTE), mutates=True,
               result=(P("job", "object", "后台任务及其当前状态"), P("accepted", "boolean", "任务是否已受理"), P("removed", "boolean", "是否移除了所选工作"),
                       P("cleanup", description="本次处置的清理结果", replay=True), P("resident_id", description="Resident 的稳定 ID"), P("lineage_id", description="所属 Lineage 的稳定 ID"), P("title", description="显示标题"))),
    capability("UpdateWallAutomation", "保存该工程的自动推进设置及独立计划。未提交的配置保留原值，首次启用默认不授权自动修复。",
               (PROJECT, R("enabled", "boolean", "是否启用该设置"), P("auto_fix", "boolean", "是否自动处理可修复的问题"), P("interval_minutes", "integer", "自动推进间隔，10 至 10080 分钟"),
                ROUTE, P("schedules", "object", "工程各项独立调度计划")), mutates=True,
               result=(R("automation", "object", "保存后的工程自动推进设置"), R("schedules", "object", "工程各项独立调度计划"))),
    capability("MarkWallBlockRead", "按当前主体及内容标记登记阅读。", (PROJECT, BLOCK, REVISION),
               mutates=True, result=(R("read", "boolean", "当前主体是否已读该版本"), R("block", description="工程内的点或其点地址", replay=True), P("read_revision", description="已读或审核操作对应的内容版本", replay=True))),
    capability("SetWallBlockReviewed", "按当前主体审核或撤销审核指定版本。", (PROJECT, BLOCK, REVISION, R("reviewed", "boolean", "当前主体是否已审核此点")),
               mutates=True, result=(R("reviewed", "boolean", "当前主体是否已审核此点"), R("block", description="工程内的点或其点地址", replay=True), R("read_revision", description="已读或审核操作对应的内容版本", replay=True))),
    capability("ListWallSearches", "列出该工程中当前身份可见的搜索任务。", (PROJECT,), result=(R("searches", "array", "当前工程中可见的搜索任务"),)),
    capability("StartWallSearch", "在当前工程创建本人的后台语义搜索。", (PROJECT, R("query", description="用于匹配候选项的查询文本")),
               mutates=True, result=(R("search_id", description="语义检索任务的稳定 ID"), R("status", description="当前操作或任务的状态"))),
    capability("RefreshWallSearch", "按当前权限在原工程重跑搜索。", JOB,
               mutates=True, decides=(On("search_id", "search"),), result=(R("search_id", description="语义检索任务的稳定 ID"), R("status", description="当前操作或任务的状态"))),
    capability("DeleteWallSearch", "按当前权限在原工程软删除搜索。", JOB,
               mutates=True, decides=(On("search_id", "search"),), result=(R("ok", "boolean", "是否已完成删除"), R("search_id", description="语义检索任务的稳定 ID"))),
)
