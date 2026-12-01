"""Portal Web operations confined to an authenticated browser session."""
from ..declarations import NEXT_CURSOR, FIXED, InstructionDeclaration, P, R


def _operation(name, description, *parameters, mutates=False, target="", paged=False):
    return InstructionDeclaration(
        name=name, owner="web", category="environment", discovery_group="operations",
        description=description, parameters=parameters, mutates=mutates, page_access="session",
        decides=FIXED, target=target,
        result=(R("administration", "object", "领域操作的结果"),) + ((NEXT_CURSOR(),) if paged else ()),
    )


DECLARATIONS = (
    _operation("ListPortalInstances", "读取实例与控制任务列表，限网页登录管理员。"),
    _operation("SubmitPortalInstanceAction", "受理实例启动或停止任务，限网页登录管理员。",
               R("name", description="要操作的实例名称"), R("action", description="请求的实例生命周期动作", enum=("start", "stop")), mutates=True, target="name"),
    _operation("GetPortalNetworkSettings", "读取本实例监听信息和代理设置，限网页登录管理员。"),
    _operation("UpdatePortalNetworkProxy", "按版本保存代理设置，限网页登录管理员。null 恢复继承。",
               R("proxy", "any", "代理设置对象，传 null 恢复继承环境设置"), R("expected_revision", description="提交修改依据的版本，已变化时报告冲突"), mutates=True),
    _operation("GetPortalDataDirectories", "读取本实例的数据区域和固定目录，限网页登录管理员。"),
    _operation("MeasurePortalDataDirectory", "测量清单中具名数据目录的用量，限网页登录管理员。", R("name", description="清单中的数据目录名称")),
    _operation("SubmitPortalDataAreaMove", "受理本实例数据区域移动任务，限网页登录管理员。",
               R("area", description="实例清单中的数据区域名"), R("target", description="新数据区域的绝对路径"), mutates=True, target="area"),
    _operation("GetPortalInstanceOperation", "读取本实例最新控制任务，限网页登录管理员。"),
    _operation("GetPortalWallScheduling", "读取 WALL 调度状态，限网页登录管理员。"),
    _operation("SetPortalWallScheduling", "切换 WALL 调度，限网页登录管理员。", R("enabled", "boolean", "是否启用该设置"), mutates=True),
    _operation("GetPortalFeatureSwitch", "读取具名 Portal 功能开关，限网页登录管理员。", R("name", description="Portal 功能开关名称")),
    _operation("SetPortalFeatureSwitch", "修改具名 Portal 功能开关，限网页登录管理员。",
               R("name", description="Portal 功能开关名称"), R("enabled", "boolean", "是否启用该设置"), mutates=True, target="name"),
    _operation("GetPortalAccessControl", "读取管理页的账号控制及审计摘要，限网页登录管理员或获授权的用户管理者。"),
    _operation("DiscoverProviderAccountDirectories", "查找指定 Provider 的本机订阅目录，沿用账号注册权限。", R("provider", description="需要查找订阅目录的 Provider 名称")),
    _operation("BrowseProviderAccountDirectories", "分页选择本机账号目录，沿用账号注册权限。",
               P("path", description="要浏览的本机账号目录"), P("cursor", description="上一页返回的续读游标，首页省略"), P("limit", "integer", "本次最多返回的条目数"), paged=True),
    _operation("GetKnowledgeTagsBinding", "读取知识标签资源及更新能力，沿用共享资源权限。"),
)
