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


OWNER = P("owner", description="自建档案所属的用户 ID；Resident 协作时指定，省略使用本人空间")
ARCHIVE = P("archive", description="自建仓库名称", required=True)
PAPER_ID = P("paper_id", description="论文统一 ID", required=True)
FOLDER = P("folder_id", description="目录 ID，省略表示根目录")
DECLARATIONS += (
    _paper("RegisterPaper", "以调用者身份登记论文元数据，已有文献沿用其统一 ID。重试复用 idempotency_key。",
           (P("title", description="显示标题", required=True), P("authors", description="用于论文登记的作者文字"), P("venue", description="期刊或会议名称"), P("year", "integer", "论文发表年份"),
            P("abstract", description="论文摘要"), P("doi", description="文献的 DOI"), P("arxiv", description="文献的 arXiv 标识"), P("tags", "array", "登记在论文上的标签列表", items={"type": "string"}),
            P("project_ids", "array", "论文关联的 Project ID 列表", items={"type": "string"})), (R("paper_id", description="论文统一资源 ID"),), mutates=True),
    D(name="SetResidentPaperArchiveCollaboration", category="resource", owner="web",
      description="设置全站 Resident 对用户自建 Paper 档案的协作；默认收藏及近期阅读独立。",
      discovery_group="operations", decides=FIXED, mutates=True,
      parameters=(P("enabled", "boolean", "是否启用该设置", required=True),), result=(R("enabled", "boolean", "是否启用该设置"),)),
    _paper("ListPaperArchives", "列出所选空间的档案及指定论文的收藏状态。",
           (OWNER, P("paper_id", description="论文统一资源 ID")), (R("archives", "array", "指定用户空间的档案及收藏状态"),)),
    _paper("CreatePaperArchive", "创建指定空间的自建仓库。", (OWNER, ARCHIVE,), (R("name", description="仓库或目录的名称"),), mutates=True),
    _paper("GetPaperArchiveTree", "读取指定空间的目录及论文指针。", (OWNER, ARCHIVE,),
           (R("folders", "array", "档案的目录树"), R("placements", "object", "论文指针及其所在目录"))),
    _paper("CreatePaperArchiveFolder", "在指定空间的仓库建目录。", (OWNER, ARCHIVE, P("parent_id", description="父目录标识，根目录下省略"), P("name", description="仓库或目录的名称", required=True)),
           (R("id", description="新建档案目录的标识"), R("parent_id", description="父目录标识，根目录下省略"), R("name", description="仓库或目录的名称")), mutates=True),
    _paper("PlacePaperInArchive", "在指定空间的仓库添加或移动论文指针。", (OWNER, ARCHIVE, PAPER_ID, FOLDER),
           (R("paper_id", description="论文统一资源 ID"), R("folder_id", description="存放论文指针的目录标识")), mutates=True, target="paper_id"),
    _paper("SetPaperFavorite", "更新指定档案的论文指针；默认收藏仅本人可操作。",
           (OWNER, PAPER_ID, P("archive", description="放置论文指针的仓库名称"), P("favorite", "boolean", "是否已收藏该对象", required=True)),
           (R("paper_id", description="论文统一资源 ID"), R("favorite", "boolean", "是否已收藏该对象")), mutates=True, target="paper_id"),
)
