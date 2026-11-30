"""Article workspace read contracts; binary/media routes remain HTTP."""
from management_portal.hatg.declarations import InstructionDeclaration as D, FIXED, On, P, R

ARTICLE = R("article_id", description="Article 稳定 ID")


def read(name, description, parameters, result, *, catalog=False):
    return D(name=name, category="resource", owner="web", discovery_group="application",
             description=description, parameters=parameters, result=result,
             decides=FIXED if catalog else (On("article_id", "article"),),
             target="" if catalog else "article_id")


DECLARATIONS = (
    read("ListArticles", "列出调用者可读的 Article 登记及已编译 PDF 元数据；PDF URL 保持 HTTP 下载权限。",
         (), (R("articles", "array", "原登记字段及 compiled_pdf：available；可用时另有 size、modified_at、url"),), catalog=True),
    read("ListArticleFiles", "分页列出 Article 递归文件树及构建/登记主文件；每页核验当前权限与根绑定。",
         (ARTICLE, P("cursor", description="同 Article 上页 next_cursor；首页省略"),
          P("limit", "integer", "默认 2500，无全目录数量上限", minimum=1)),
         (R("id"), R("root"), R("primary_file"), R("record_primary_file"),
          R("entries", "array"), R("next_cursor"), R("truncated", "boolean"))),
    read("SearchArticleFiles", "搜索 Article 可编辑源码，沿完整递归树，最多 200 条；空查询返回空结果。",
         (ARTICLE, P("query", description="大小写不敏感的源码文字；最多 200 字符", max_length=200, allow_empty=True)),
         (R("id"), R("query"), R("results", "array", "path、line、column、preview"), R("truncated", "boolean"))),
)



def operation(name, description, parameters, field, *, mutates=False):
    return D(name=name, category="resource", owner="web", discovery_group="application",
             description=description, parameters=(ARTICLE, *parameters),
             result=(R(field, "object", "Article owner 原结果；重试返回首次结果", replay=mutates),),
             decides=(On("article_id", "article"),), target="article_id", mutates=mutates)


DECLARATIONS += (
    read("ListArticleComments", "读取 Article 评论及认证 actor、当前 can_write。",
         (ARTICLE,), (R("threads", "array"), R("actor"), R("can_write", "boolean"))),
    operation("ApplyArticleCommentAction", "创建/回复/解决/重开/编辑/删除评论。作者取认证主体；edit/delete/resolve/reopen 必须传线程 version，冲突409；锚点为UTF-16偏移。相同请求重试沿同一 idempotency_key。",
        (R("action", enum=("create", "reply", "resolve", "reopen", "edit", "delete")),
         P("thread_id"), P("message_id"), P("version", "integer", minimum=1),
         P("path"), P("start", "integer", minimum=0), P("end", "integer", minimum=1),
         P("quote", max_length=8000, allow_empty=True), P("text", max_length=6000)), "thread", mutates=True),
    operation("GetArticleBuildSettings", "读取 Article 当前构建设置及工具链信息。", (), "settings"),
    operation("UpdateArticleBuildSettings", "修改构建设置并通知资源索引；需协作权限。只填写需要改变的字段。",
        (P("compiler"), P("primary_file"), P("use_project_latexmkrc", "boolean"),
         P("shell_escape", "boolean"), P("auto_compile", "boolean"), P("syntax_check", "boolean"),
         P("compile_mode"), P("error_handling")), "settings", mutates=True),
    operation("GetArticleBuildPreflight", "读取已登记 Article 的构建和依赖预检，不安装依赖。", (), "preflight"),
    operation("GetArticleBuild", "读取构建报告和可用PDF URL；下载保留认证HTTP。", (), "build"),
    operation("CompileArticle", "编译 Article；需协作权限。失败返回422及有限日志，同键重试不重新编译。新尝试使用新键。",
        (P("from_scratch", "boolean", "默认false；true重建缓存"),), "build", mutates=True),
    operation("StopArticleBuild", "停止该 Article 的在途编译；需协作权限，保留原进程树停止行为。", (), "build", mutates=True),
    operation("InstallArticleDependencies", "安装由Article现有预检确定的缺失依赖；需协作权限，不接受包名或命令，同键重试不重复执行。",
        (), "installation", mutates=True),
)
