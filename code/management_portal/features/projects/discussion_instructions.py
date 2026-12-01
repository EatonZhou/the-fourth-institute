"""Project discussion discovery on the authenticated Project."""
from management_portal.hatg.declarations import CURSOR, NEXT_CURSOR, InstructionDeclaration, On, P, R

DECLARATIONS = (
    InstructionDeclaration(
        name="GetProjectDiscussions",
        category="resource",
        owner="web",
        target="project_id",
        decides=(On("project_id", "project"),),
        discovery_group="application",
        description="读取当前调用者已有且仍可见的项目资源讨论。",
        parameters=(
            R("project_id", description="目标 Project"),
            CURSOR(),
            P("limit", "integer", "每页讨论数，默认 50", minimum=1, maximum=50),
            P("offset", "integer", "从排序后的列表偏移，默认 0", minimum=0),
        ),
        result=(
            R("items", "array", "讨论记录，含 resource_id、resource_type、title、url、resident_id 和 lineage_id"),
            NEXT_CURSOR(),
            R("total", "integer", "当前可见的讨论总数"),
            R("offset", "integer", "当前页偏移"),
            R("limit", "integer", "每页最多 50 项"),
        ),
    ),
)
