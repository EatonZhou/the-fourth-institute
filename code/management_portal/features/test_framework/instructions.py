"""Read operations provided by the installed Test catalog."""
from management_portal.hatg.declarations import FIXED, P, R
from management_portal.tools.tool_contracts import ToolDeclaration

from .run_instructions import DECLARATIONS as RUN_DECLARATIONS, RESIDENT_LINEAGE

CASE = R("case_id", description="目录中的 Test Case ID")
LIST_FILTERS = tuple(
    P(name, "array", description, items={"type": "string"})
    for name, description in (
        ("importance", "重要级别"), ("modules", "模块"), ("features", "功能"),
        ("aspects", "维度"), ("lifecycle", "生命周期"), ("runners", "执行器"),
    )
)
FILTERS = (
    P("search", description="搜索词"), *LIST_FILTERS,
    P("design_point_ref", description="WALL 设计点的精确引用"), P("current", "boolean", "仅现行用例"),
    P("is_design_point", "boolean", "是否设计点"), P("has_live", "boolean", "是否有 Live 呈现"),
    P("has_design_point_ref", "boolean", "是否有设计点引用"),
)


def read(name, description, arguments, result):
    return ToolDeclaration(
        name=name, tool="test_framework", discovery_group="application",
        description=description, parameters=(*arguments, RESIDENT_LINEAGE),
        result=result, decides=FIXED,
    )


DECLARATIONS = (
    *RUN_DECLARATIONS,
    read("GetTestCatalog", "读取 Test 工作台的概览、完整工作区或目录分页。", (
        R("projection", description="需要概览、完整工作区还是分页目录", enum=("overview", "workspace", "page")), *FILTERS,
        P("offset", "integer", "分页偏移"), P("limit", "integer", "每页数量，属主最多返回 500 条"),
    ), (R("catalog", "object", "所选投影及当前主体的 access"),)),
    read("QueryTestCaseIds", "按目录筛选条件读取 Case ID 和总数。", FILTERS, (
        R("schema", description="结果采用的结构版本标识"), R("case_ids", "array", "符合筛选条件的测试用例 ID 列表"), R("count", "integer", "匹配的测试用例总数"),
    )),
    read("GetTestCase", "读取目录中指定用例的完整定义。", (CASE,), (R("case", "object", "指定用例的目录定义"),)),
    read("GetTestCaseSource", "读取已登记实施的源码；由 Test 属主校验该实施与用例的关系及读取权限。",
         (CASE, R("implementation_id", description="该用例登记的实施标识")), (R("source", "object", "已登记实施的源码和位置"),)),
    read("GetTestDemo", "读取指定用例的 Live 描述、修订和演示步骤。", (CASE,),
         (R("schema", description="结果采用的结构版本标识"), R("case_id", description="指定的测试用例 ID"), R("title", description="显示标题"), R("revision", description="当前对象的修订版本"), R("demo", "object", "用例演示的步骤及展示信息"))),
)
