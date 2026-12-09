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
         (R("id", description="Article 的统一资源 ID"), R("root", description="此 Article 的已登记根目录"), R("primary_file", description="当前构建使用的主文件"), R("record_primary_file", description="资源登记中的主文件路径"),
          R("entries", "array", "指定页内的文件和目录记录"), R("next_cursor", description="下一页的续读游标，末页为空"), R("truncated", "boolean", "是否还有未返回的匹配项"))),
    read("SearchArticleFiles", "搜索 Article 可编辑源码，沿完整递归树，最多 200 条；空查询返回空结果。",
         (ARTICLE, P("query", description="大小写不敏感的源码文字；最多 200 字符", max_length=200, allow_empty=True)),
         (R("id", description="Article 的统一资源 ID"), R("query", description="用于匹配候选项的查询文本"), R("results", "array", "path、line、column、preview"), R("truncated", "boolean", "是否还有未返回的匹配项"))),
)



def operation(name, description, parameters, field, *, mutates=False):
    return D(name=name, category="resource", owner="web", discovery_group="application",
             description=description, parameters=(ARTICLE, *parameters),
             result=(R(field, "object", "Article owner 原结果；重试返回首次结果", replay=mutates),),
             decides=(On("article_id", "article"),), target="article_id", mutates=mutates)


DECLARATIONS += (
    read("ListArticleComments", "读取 Article 评论及认证 actor、当前 can_write。",
         (ARTICLE,), (R("threads", "array", "评论线程及其消息与锚点"), R("actor", description="当前经过认证的操作主体"), R("can_write", "boolean", "当前主体能否修改该 Article"))),
    operation("ApplyArticleCommentAction", "创建/回复/解决/重开/编辑/删除评论。作者取认证主体；edit/delete/resolve/reopen 必须传线程 version，冲突409；锚点为UTF-16偏移。相同请求重试沿同一 idempotency_key。",
        (R("action", description="对评论线程或消息执行的操作", enum=("create", "reply", "resolve", "reopen", "edit", "delete")),
         P("thread_id", description="目标评论线程标识"), P("message_id", description="消息的稳定 ID"), P("version", "integer", "更新所依据的线程版本", minimum=1),
         P("path", description="目标文件或目录的路径"), P("start", "integer", "引用范围起点，按 UTF-16 代码单元计数", minimum=0), P("end", "integer", "引用范围的结束偏移，按 UTF-16 代码单元计数", minimum=1),
         P("quote", description="评论锚点对应的引用文本", max_length=8000, allow_empty=True), P("text", description="评论消息正文", max_length=6000)), "thread", mutates=True),
    operation("GetArticleBuildSettings", "读取 Article 当前构建设置及工具链信息。", (), "settings"),
    operation("UpdateArticleBuildSettings", "修改构建设置并通知资源索引；需协作权限。只填写需要改变的字段。",
        (P("compiler", description="构建文档时选用的 LaTeX 编译器"), P("primary_file", description="当前构建使用的主文件"), P("use_project_latexmkrc", "boolean", "是否加载项目的 latexmk 配置"),
         P("shell_escape", "boolean", "是否启用编译器的 shell escape 设置"), P("auto_compile", "boolean", "是否启用自动编译"), P("syntax_check", "boolean", "是否运行语法检查"),
         P("compile_mode", description="文档构建的编译模式"), P("error_handling", description="编译遇错时的处理方式")), "settings", mutates=True),
    operation("GetArticleBuildPreflight", "读取已登记 Article 的构建和依赖预检，不安装依赖。", (), "preflight"),
    operation("GetArticleBuild", "读取构建报告和可用PDF URL；下载保留认证HTTP。", (), "build"),
    operation("CompileArticle", "编译 Article；需协作权限。失败返回422及有限日志，同键重试不重新编译。新尝试使用新键。",
        (P("from_scratch", "boolean", "默认false；true重建缓存"),
         P("active_file", description="编辑器当前 TeX 文件的项目相对路径；独立文档直接编译，章节沿用主文档")), "build", mutates=True),
    operation("StopArticleBuild", "停止该 Article 的在途编译；需协作权限，保留原进程树停止行为。", (), "build", mutates=True),
    operation("InstallArticleDependencies", "安装由Article现有预检确定的缺失依赖；需协作权限，不接受包名或命令，同键重试不重复执行。",
        (), "installation", mutates=True),
)
