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

def _paper(name, description, parameters, result, *, mutates=False):
    return D(name=name, category="resource", owner="web", description=description,
             discovery_group="application", decides=FIXED, parameters=parameters,
             result=result, mutates=mutates)


OWNER = P("owner", description="自建档案所属的用户 ID；Resident 协作时指定，省略使用本人空间")
ARCHIVE = P("archive", description="自建仓库名称", required=True)
PAPER_ID = P("paper_id", description="论文统一 ID", required=True)
FOLDER = P("folder_id", description="目录 ID，省略表示根目录")
DECLARATIONS += (
    _paper("RegisterPaper", "以调用者身份登记论文元数据，已有文献沿用其统一 ID。重试复用 idempotency_key。",
           (P("title", required=True), P("authors"), P("venue"), P("year", "integer"),
            P("abstract"), P("doi"), P("arxiv"), P("tags", "array", items={"type": "string"}),
            P("project_ids", "array", items={"type": "string"})), (R("paper_id"),), mutates=True),
    D(name="SetResidentPaperArchiveCollaboration", category="resource", owner="web",
      description="设置全站 Resident 对用户自建 Paper 档案的协作；默认收藏及近期阅读独立。",
      discovery_group="operations", decides=FIXED, mutates=True,
      parameters=(P("enabled", "boolean", required=True),), result=(R("enabled", "boolean"),)),
    _paper("ListPaperArchives", "列出所选空间的档案及指定论文的收藏状态。",
           (OWNER, P("paper_id")), (R("archives", "array"),)),
    _paper("CreatePaperArchive", "创建指定空间的自建仓库。", (OWNER, ARCHIVE,), (R("name"),), mutates=True),
    _paper("GetPaperArchiveTree", "读取指定空间的目录及论文指针。", (OWNER, ARCHIVE,),
           (R("folders", "array"), R("placements", "object"))),
    _paper("CreatePaperArchiveFolder", "在指定空间的仓库建目录。", (OWNER, ARCHIVE, P("parent_id"), P("name", required=True)),
           (R("id"), R("parent_id"), R("name")), mutates=True),
    _paper("PlacePaperInArchive", "在指定空间的仓库添加或移动论文指针。", (OWNER, ARCHIVE, PAPER_ID, FOLDER),
           (R("paper_id"), R("folder_id")), mutates=True),
    _paper("SetPaperFavorite", "更新指定档案的论文指针；默认收藏仅本人可操作。",
           (OWNER, PAPER_ID, P("archive"), P("favorite", "boolean", required=True)),
           (R("paper_id"), R("favorite", "boolean")), mutates=True),
)
