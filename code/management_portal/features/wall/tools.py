"""Page operations of the WALL feature Tool (decision_06defc47e960)."""

from management_portal.hatg.declarations import FIXED, On, P, R
from management_portal.tools.tool_contracts import ToolDeclaration

PROJECT = R("project", description="WALL 工程键，与 Portal Project ID 分开")
BLOCK = R("block", description="当前工程的点地址")
REVISION = R("read_revision", description="详情上次返回的内容标记")
ROUTE = P("backend_route_id", description="工程支持的执行路由")
POINT = (P("title"), P("content"), P("importance", "integer"), P("related", "array", items={"type": "string"}))
JOB = (PROJECT, R("search_id"))


def capability(name, description, parameters, *, mutates=False, result=(), decides=FIXED):
    return ToolDeclaration(
        tool="wall", name=name, discovery_group="application", description=description,
        parameters=(*parameters, P("lineage_id", description="Resident 调用时必填；按当前成员身份核实")),
        result=result, decides=decides, mutates=mutates,
    )


DECLARATIONS = (
    capability("ListWallProjects", "列出当前身份可见的 WALL 工程及登记能力。", (),
               result=(R("projects", "array"), R("capabilities", "object"))),
    capability("GetWallBoard", "读取工程墙面。传上次签名可得 unchanged；refresh 请求重扫。",
               (PROJECT, P("signature"), P("refresh", "boolean")), result=(R("board", "object"),)),
    capability("GetWallBlock", "按当前工程和权限读取点全文与阅读标记。", (PROJECT, BLOCK),
               result=(R("block", "object"), R("warnings", "array"))),
    capability("GetWallTestBinding", "按 Test Case 的当前设计点引用核查其 WALL 绑定。",
               (R("case_id"),), result=(R("case_id"), R("status"), R("ref", "any"), P("title"), P("reason"), P("url"))),
    capability("GetWallSource", "校验当前工程索引后读取授权的来源。", (PROJECT, R("source")),
               result=(R("source_id"), R("title"), R("content"))),
    capability("PreviewWallDocumentation", "重新校验来源并生成文档下载预览。", (PROJECT,),
               result=(R("manifest", "object"), R("markdown"), R("filename"), R("document_sha256"))),
    capability("RegisterWallProject", "登记已有工程目录，需有目标 Project 的修改权限。",
               (R("root"), R("project_id"), P("title")), mutates=True,
               result=(R("project", "object"),), decides=(On("project_id", "project"),)),
    capability("CreateWallBlock", "在工程文档内创建点并维护索引。",
               (PROJECT, R("kind", enum=("design","improvement","inconsistency","direction")), *POINT),
               mutates=True, result=(R("block", "object"),)),
    capability("UpdateWallBlock", "修改现有点，保留来源文档结构。", (PROJECT, BLOCK, *POINT),
               mutates=True, result=(R("updated", "boolean"), R("block", "object"))),
    capability("ApplyWallAction", "在当前工程发起、停止、讨论或处置指定工作。",
               (PROJECT, R("action"), P("block"), P("job_id"), ROUTE), mutates=True,
               result=(P("job", "object"), P("accepted", "boolean"), P("removed", "boolean"),
                       P("cleanup", replay=True), P("resident_id"), P("lineage_id"), P("title"))),
    capability("UpdateWallAutomation", "保存该工程的自动推进设置及独立计划。",
               (PROJECT, R("enabled", "boolean"), P("auto_fix", "boolean"), P("interval_minutes", "integer"),
                ROUTE, P("schedules", "object")), mutates=True,
               result=(R("automation", "object"), R("schedules", "object"))),
    capability("MarkWallBlockRead", "按当前主体及内容标记登记阅读。", (PROJECT, BLOCK, REVISION),
               mutates=True, result=(R("read", "boolean"), R("block", replay=True), P("read_revision", replay=True))),
    capability("SetWallBlockReviewed", "按当前主体审核或撤销审核指定版本。", (PROJECT, BLOCK, REVISION, R("reviewed", "boolean")),
               mutates=True, result=(R("reviewed", "boolean"), R("block", replay=True), R("read_revision", replay=True))),
    capability("ListWallSearches", "列出该工程中当前身份可见的搜索任务。", (PROJECT,), result=(R("searches", "array"),)),
    capability("StartWallSearch", "在当前工程创建本人的后台语义搜索。", (PROJECT, R("query")),
               mutates=True, result=(R("search_id"), R("status"))),
    capability("RefreshWallSearch", "按当前权限在原工程重跑搜索。", JOB,
               mutates=True, decides=(On("search_id", "search"),), result=(R("search_id"), R("status"))),
    capability("DeleteWallSearch", "按当前权限在原工程软删除搜索。", JOB,
               mutates=True, decides=(On("search_id", "search"),), result=(R("ok", "boolean"), R("search_id"))),
)
