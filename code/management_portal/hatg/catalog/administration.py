"""Portal Web operations confined to an authenticated browser session."""
from ..declarations import InstructionDeclaration, P, R


def _operation(name, description, *parameters, mutates=False):
    return InstructionDeclaration(
        name=name, owner="web", category="environment", discovery_group="operations",
        description=description, parameters=parameters, mutates=mutates, page_access="session",
        result=(R("administration", "object", "领域操作的结果"),),
    )


DECLARATIONS = (
    _operation("ListPortalInstances", "读取实例与控制任务列表，限网页登录管理员。"),
    _operation("SubmitPortalInstanceAction", "受理实例启动或停止任务，限网页登录管理员。",
               R("name"), R("action", enum=("start", "stop")), mutates=True),
    _operation("GetPortalNetworkSettings", "读取本实例监听信息和代理设置，限网页登录管理员。"),
    _operation("UpdatePortalNetworkProxy", "按版本保存代理设置，限网页登录管理员。null 恢复继承。",
               R("proxy", "any"), R("expected_revision"), mutates=True),
    _operation("GetPortalDataDirectories", "读取本实例的数据区域和固定目录，限网页登录管理员。"),
    _operation("MeasurePortalDataDirectory", "测量清单中具名数据目录的用量，限网页登录管理员。", R("name")),
    _operation("SubmitPortalDataAreaMove", "受理本实例数据区域移动任务，限网页登录管理员。",
               R("area"), R("target", description="新数据区域的绝对路径"), mutates=True),
    _operation("GetPortalInstanceOperation", "读取本实例最新控制任务，限网页登录管理员。"),
    _operation("GetPortalWallScheduling", "读取 WALL 调度状态，限网页登录管理员。"),
    _operation("SetPortalWallScheduling", "切换 WALL 调度，限网页登录管理员。", R("enabled", "boolean"), mutates=True),
    _operation("GetPortalFeatureSwitch", "读取具名 Portal 功能开关，限网页登录管理员。", R("name")),
    _operation("SetPortalFeatureSwitch", "修改具名 Portal 功能开关，限网页登录管理员。",
               R("name"), R("enabled", "boolean"), mutates=True),
    _operation("GetPortalAccessControl", "读取管理页的账号控制及审计摘要，限网页登录管理员或获授权的用户管理者。"),
    _operation("DiscoverProviderAccountDirectories", "查找指定 Provider 的本机订阅目录，沿用账号注册权限。", R("provider")),
    _operation("BrowseProviderAccountDirectories", "分页选择本机账号目录，沿用账号注册权限。",
               P("path"), P("cursor"), P("limit", "integer")),
    _operation("GetKnowledgeTagsBinding", "读取知识标签资源及更新能力，沿用共享资源权限。"),
)
