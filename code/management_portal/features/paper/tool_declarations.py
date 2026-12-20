"""Tool declarations for Paper."""

from management_portal.tools.tool_contracts import ToolDeclaration as D
from management_portal.hatg.declarations import FIXED, P, R


DECLARATIONS = (
    D(tool="paper", name='GetPaperTranslationBinding', description='读取已发布Paper主Lineage与翻译绑定，不创建对象。',
      mutates=False, decides=FIXED, parameters=(), result=(R('workbench_id', description='Paper 工作台 ID'),
      R('lineage_id', description='已发布主 Lineage ID；未绑定时为空'),
      R('resident_id', description='历史翻译角色 Resident ID；未绑定时为空'))),
    D(tool="paper", name="ExportPaperBibtex",
      description="按指定 Paper ID 或当前认证主体的收藏导出 BibTeX；不可读或缺失条目返回 warnings。",
      mutates=False, decides=FIXED, parameters=(
          P("paper_ids", "array", "Paper ID 数组，与 favorites=true 二选一", items={"type": "string"}),
          P("favorites", "boolean", "导出当前认证主体的收藏，与 paper_ids 二选一"),
      ), result=(R("bibtex", description="UTF-8 BibTeX 正文"),
                 R("paper_ids", "array", "实际导出的 ID"), R("warnings", "array", "省略项和缺失字段"))),
)

LINEAGE = P("lineage_id", "string", "Resident 的所属 Lineage，由服务端核验；登录用户省略")

PAGE_READS = {
    "ListPaperLibrary": "查询可读论文列表，沿用筛选、排序、分页、紧凑及行视图。",
    "GetPaperDetail": "按 id 和 sections 读取论文详情。",
    "GetPaperRegistrationDraft": "按 upload_id 查看当前账户提交的 PDF 登记草稿。",
    "ListRecentPaperReading": "按 limit 和 cursor 读取当前账户最近阅读的可见论文。",
    "ListPaperResearchChats": "获取当前账户的研究助手、旧会话与选择状态。",
    "GetPaperReviewStatus": "按 paper_id 或 job_id 读取评审进展。",
    "ListPaperCollectionJobs": "列出当前主体的采集任务。",
    "GetPaperApiDocs": "读取 Paper API 说明。",
    "ListPaperDeepReadProvenanceCandidates": "列出可见论文的深读来源候选。",
    "GetPaperDeepReadStatus": "读取指定论文或任务的深读状态。",
    "GetPaperExperimentStatus": "读取指定论文或任务的实验状态。",
    "ListPaperCCFVenues": "读取 CCF 会议列表，可请求刷新缓存。",
    "ListPaperCCFYears": "按 venue 读取年份列表。",
    "ListPaperCCFPapers": "按 venue 和 year 查询 CCF 论文。",
    "SyncPaperLibrary": "按页面已有版本、游标和主体同步增量目录。",
    "GetPaperChatWorkspace": "读取指定 Paper 工作区的会话，包含当前驻留的 Resident。",
}

PAGE_WRITES = {
    "CreatePaperResearchChat": "用 expected_principal 和 operation_id 创建或恢复当前用户的研究助手。",
    "SelectPaperResearchChat": "核对 expected_principal 后选择 slot_id 或旧 workspace_key。",
    "RetryPaperResearchChat": "核对 expected_principal 后重试未完成绑定的 slot_id。",
    "EnrichPaperCCFEntry": "查询或启动 CCF 条目补全，支持原 web 与 retry 字段。",
    "StartPaperReview": "为论文启动评审。",
    "StartPaperExperiment": "为论文启动实验。",
    "CreatePaperNote": "为论文新建笔记。",
    "DeletePaperNote": "删除指定论文笔记。",
    "ExtractPaperReferences": "从指定论文提取参考文献。",
    "RegisterPaperReference": "登记所选参考文献。",
    "ExtractPaperFigures": "提取论文插图。",
    "ExplainPaperFigure": "提交指定插图的解释任务。",
    "GeneratePaperFigure": "按当前草稿提交生成插图任务。",
    "DeleteGeneratedPaperFigure": "删除论文的一张生成图。",
    "StartPaperCollection": "为当前认证主体启动采集任务。",
    "DeletePaperCollectionJob": "删除指定采集任务。",
    "RefreshPaperDeepReadProvenance": "刷新已完成深读记录的来源。input 指定 paper_id、job_id 和 expected_analysis_sha256。",
    "RecoverPaperDeepRead": "恢复已失败的深读任务。input 指定 paper_id、job_id、input_message_id、source_resident_id、source_message_id 和 content_sha256；只采用已生成的正文。",
    "StartPaperDeepRead": "启动指定论文的深读任务。",
    "RecordPaperReaderOpen": "核对 expected_principal 后登记当前账户的阅读记录。",
    "RegisterPaperFromPage": "登记论文并通知资源索引，registration_key 标识同一次表单提交。",
    "RegisterPaperCCFEntry": "从 CCF 条目登记论文并通知资源索引。",
    "PreparePaperChatWorkspace": "在发送或只读预览前解析 Paper 讨论的绑定与引用。",
}

DECLARATIONS += tuple(
    D(tool="paper", name=name, description=description,
      mutates=name in PAGE_WRITES, decides=FIXED,
      parameters=(P("input", "object", "页面为该 Paper 操作提交的参数", required=True), LINEAGE),
      result=(R("value", "object", "Paper 领域响应"),))
    for name, description in (PAGE_READS | PAGE_WRITES).items()
)

PRINCIPAL = P("expected_principal", "string", "打开阅读器时的账户，用于检测账户切换", required=True)
TRANSLATION_RESULT = (R("task_id", description="选区翻译任务标识"), R("status", description="当前操作或任务的状态"), P("text", description="选中文本的译文"), P("error", "object", "翻译失败的原因"), P("provider", description="执行选区翻译的模型提供者"),
                      P("cache", description="翻译缓存命中状态"), R("total_ms", "number", "本次请求耗时，单位毫秒"), P("task_total_ms", "number", "整个翻译任务耗时，单位毫秒"))
for name, parameter, typ, title, writes, result in (
    ("OpenPaperReader", "paper_id", "string", "打开指定 Paper 的 PDF 版本", True,
     (R("document", "object", "绑定论文、附件及不可变版本的文档描述"), R("principal", description="打开阅读器的认证主体"))),
    ("ReadPaperAnnotations", "document", "object", "读取当前账户在指定附件版本的批注和 revision", False,
     (R("document", "object", "绑定论文、附件及不可变版本的文档描述"), R("revision", description="当前对象的修订版本"), R("annotations", "array", "当前主体在该文档版本上的批注列表"), R("deleted_annotations", "array", "已删除批注的 ID 和删除修订号"))),
    ("CommitPaperAnnotations", "batch", "object", "按 operation_id 和 expected_revision 原子保存批注", True,
     (R("document", "object", "绑定论文、附件及不可变版本的文档描述"), R("revision", description="当前对象的修订版本"), R("acknowledged_operation_id", description="服务端确认已提交的批注操作标识"))),
    ("RequestPaperReaderTranslation", "request", "object", "提交所选文本的翻译任务", True, TRANSLATION_RESULT),
    ("CancelPaperReaderTranslation", "task_id", "string", "取消当前用户提交的翻译任务", True, TRANSLATION_RESULT),
    ("GetPaperReaderTranslation", "task_id", "string", "读取已绑定任务的翻译状态", False, TRANSLATION_RESULT),
):
    DECLARATIONS += (D(tool="paper", name=name, description=title, mutates=writes, decides=FIXED,
                       parameters=(PRINCIPAL, P(parameter, typ, title, required=True), LINEAGE), result=result),)


OWNER = P("owner", description="自建档案所属用户。省略使用本人空间。跨用户协作须启用协作且对目标用户有管理权限")
ARCHIVE = P("archive", description="自建仓库名称", required=True)
PAPER_ID = P("paper_id", description="论文统一 ID", required=True)
FOLDER = P("folder_id", description="目录 ID，省略表示根目录")

def _archive(name, description, parameters, result, *, mutates=False, target=""):
    return D(tool="paper", name=name, description=description, decides=FIXED, mutates=mutates,
             parameters=parameters, result=result, target=target)


DECLARATIONS += (
    _archive("ListPaperArchives", "列出所选空间的档案及指定论文的收藏状态。",
           (OWNER, P("paper_id", description="论文统一资源 ID")), (R("archives", "array", "指定用户空间的档案及收藏状态"),)),
    _archive("CreatePaperArchive", "创建指定空间的自建仓库。", (OWNER, ARCHIVE,), (R("name", description="仓库或目录的名称"),), mutates=True),
    _archive("GetPaperArchiveTree", "读取指定空间的目录及论文指针。", (OWNER, ARCHIVE,),
           (R("folders", "array", "档案的目录树"), R("placements", "object", "论文指针及其所在目录"))),
    _archive("CreatePaperArchiveFolder", "在指定空间的仓库建目录。", (OWNER, ARCHIVE, P("parent_id", description="父目录标识，根目录下省略"), P("name", description="仓库或目录的名称", required=True)),
           (R("id", description="新建档案目录的标识"), R("parent_id", description="父目录标识，根目录下省略"), R("name", description="仓库或目录的名称")), mutates=True),
    _archive("PlacePaperInArchive", "在指定空间的仓库添加或移动论文指针。", (OWNER, ARCHIVE, PAPER_ID, FOLDER),
           (R("paper_id", description="论文统一资源 ID"), R("folder_id", description="存放论文指针的目录标识")), mutates=True, target="paper_id"),
    _archive("SetPaperFavorite", "更新指定档案的论文指针；默认收藏仅本人可操作。",
           (OWNER, PAPER_ID, P("archive", description="放置论文指针的仓库名称"), P("favorite", "boolean", "是否已收藏该对象", required=True)),
           (R("paper_id", description="论文统一资源 ID"), R("favorite", "boolean", "是否已收藏该对象")), mutates=True, target="paper_id"),
)
