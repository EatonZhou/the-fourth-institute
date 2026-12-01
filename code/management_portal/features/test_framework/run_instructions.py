"""Tools for the Test workbench's run lifecycle and TAU controls."""
from management_portal.hatg.declarations import FIXED, P, R
from management_portal.tools.tool_contracts import ToolDeclaration

RESIDENT_LINEAGE = P("lineage_id", description="Resident 的当前 Lineage，用于核验成员身份")

_SELECTION = (
    P("select", "object", "Case ID 或现行目录筛选条件"),
    P("implementation", "object", "执行器、实施、环境与运行选项"),
)
_RUN_ID = R("run_id", description="正式 Test Run ID")


def operation(name, description, arguments, result, *, mutates=False, target=""):
    return ToolDeclaration(
        name=name, tool="test_framework", owner="web", discovery_group="application",
        description=description, parameters=(*arguments, RESIDENT_LINEAGE),
        result=(result,), decides=FIXED, mutates=mutates, target=target,
    )


DECLARATIONS = (
    operation("PreviewTestRun", "按现行目录和执行器计算运行计划。", _SELECTION, R("plan", "object", "按选择条件解析出的测试运行计划")),
    operation("StartTestRun", "接受运行并交给现行 Test 执行器。",
              (*_SELECTION, P("case_id", description="旧单 Case 选择简写")),
              R("run", "object", "测试运行记录和当前状态"), mutates=True),
    operation("GetTestRun", "读取正式运行、结果及证据。", (_RUN_ID,), R("run", "object", "测试运行记录和当前状态"), target="run_id"),
    operation("CancelTestRun", "由原发起者请求现行 Test 执行器取消运行。",
              (_RUN_ID,), R("run", "object", "测试运行记录和当前状态"), mutates=True, target="run_id"),
    operation("DeleteTestRuns", "原子删除已结束的运行报告，交现行目录属主清理产物。",
              (R("run_ids", "array", "要删除的测试运行标识列表", items={"type": "string"}),),
              R("deletion", "object", "逐项删除运行记录的结果", replay=True), mutates=True),
    operation("RotateTauResident", "轮换具名模块的 TAU Resident 槽位。",
              (R("module_id", description="要轮换测试 Resident 的模块标识"), P("backend_route_id", description="可选 Codex 账号路由")),
              R("assignment", "object", "轮换后的测试 Resident 分配", replay=True), mutates=True, target="module_id"),
    operation("GetTestAdmission", "读取 TAU 准入状态和当前主体的管理权限。", (), R("admission", "object", "测试运行的准入策略与当前版本")),
    operation("SetTestAdmission", "Portal 管理员按读取版本暂停或恢复 TAU 准入。",
              (R("paused", "boolean", "是否暂停新的测试运行"), R("expected_revision", "integer", "提交修改依据的版本，已变化时报告冲突")),
              R("admission", "object", "测试运行的准入策略与当前版本"), mutates=True),
)
