"""Core material-reference instruction contributed by the Paper feature."""
from management_portal.hatg.declarations import InstructionDeclaration as D, P, R, On, FIXED

DECLARATIONS = (
    D(name='ResolveMessageContextReferences', category='conversation', owner='web',
      description='受理前以实际调用主体解析结构化材料引用，不创建会话或授予资源权限。',
      mutates=False, decides=(On('target_resident_id', 'resident'),),
      parameters=(P('target_resident_id', description='接收材料的目标 Resident ID', required=True),
                  P('reference', 'object', '材料的结构化引用；来源、范围和访问权限由 owner 核验', required=True)),
      result=(R('snapshot', 'object', '已鉴权的不可变材料快照与来源信息'),)),
)

def _paper(name, description, parameters, result, *, mutates=False, target=""):
    return D(name=name, category="resource", owner="web", description=description,
             discovery_group="application", decides=FIXED, parameters=parameters,
             result=result, mutates=mutates, target=target)


DECLARATIONS += (
    _paper("RegisterPaper", "以调用者身份登记论文元数据，已有文献沿用其统一 ID。重试复用 idempotency_key。",
           (P("title", description="显示标题", required=True), P("authors", description="用于论文登记的作者文字"), P("venue", description="期刊或会议名称"), P("year", "integer", "论文发表年份"),
            P("abstract", description="论文摘要"), P("doi", description="文献的 DOI"), P("arxiv", description="文献的 arXiv 标识"), P("tags", "array", "登记在论文上的标签列表", items={"type": "string"}),
            P("project_ids", "array", "论文关联的 Project ID 列表", items={"type": "string"})), (R("paper_id", description="论文统一资源 ID"),), mutates=True),
)
