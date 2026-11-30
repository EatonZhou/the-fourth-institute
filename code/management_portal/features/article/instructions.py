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
