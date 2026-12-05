"""Daily backup status reads contributed by the installed feature."""
from management_portal.hatg.declarations import FIXED, InstructionDeclaration, R

DECLARATIONS = (
    InstructionDeclaration(
        name="GetResourceBackupOverview",
        category="resource",
        owner="web",
        discovery_group="application",
        description="读取当前登录用户可见的每日数据库和文件的本地、云端副本状态及恢复指南。",
        decides=FIXED,
        result=(R("overview", "object", "备份页 tfi.resource-backup-overview.v2 的完整投影"),),
    ),
)
