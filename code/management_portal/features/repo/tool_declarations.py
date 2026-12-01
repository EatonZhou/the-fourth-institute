"""Repository workspace operations hosted by Portal Web."""

from management_portal.hatg.declarations import On, P, R
from management_portal.tools.tool_contracts import ToolDeclaration

REPO = R("repo_id", description="已登记的 Repo ID")
PATH = R("path", description="checkout 内的相对路径")
DIRECTORY = P("path", description="仓库内的目录；省略时为根", allow_empty=True)
HASH = P("expected_hash", description="编辑器打开时的 SHA-256；不匹配返回冲突")
COMPILER = P("compiler", description="LaTeX 编译器")
PROVIDER = P("provider_id", description="生成文字的模型提供者")


def operation(name, description, parameters, fields, *, write=False, batch_limit=0):
    target = "repo_ids" if batch_limit else "repo_id"
    identity = R(target, "array", "逐项核验的非空 Repo ID 列表", max_length=batch_limit,
                 items={"type": "string"}) if batch_limit else REPO
    return ToolDeclaration(tool="repo", owner="web", name=name, discovery_group="application",
                           description=description, parameters=(identity, *parameters),
                           result=(R("receipt" if write else "data", "object", fields, replay=write),), mutates=write,
                           decides=(On(target, "repo"),), target=target)


DECLARATIONS = (
    operation("GetRepoWorkspace", "读取仓库和 checkout 的能力、分支、状态与改动。", (), "仓库工作区概览"),
    operation("ListRepoTree", "分页读取指定目录；使用上一页 next_cursor。", (
        DIRECTORY, P("cursor", description="上一页返回的续读游标，首页省略"), P("limit", "integer", "本次最多返回的条目数", minimum=1)), "path、entries、next_cursor"),
    operation("GetRepoStatistics", "读取当前目录的文件与代码统计。", (DIRECTORY,), "目录统计"),
    operation("ReadRepoFile", "读取文件内容、编辑能力及摘要。", (PATH,), "content、hash、editable、binary 等"),
    operation("SearchRepoFiles", "搜索仓库文件。", (R("query", description="用于匹配候选项的查询文本"), P("limit", "integer", "本次最多返回的条目数", minimum=1)), "query、results"),
    operation("ListRepoCommits", "分页读取指定修订及路径的提交历史。", (
        DIRECTORY, P("revision", description="查询提交历史的 Git 修订"), P("offset", "integer", "从排序后第几项开始读取，从 0 起算", minimum=0),
        P("limit", "integer", "本次最多返回的条目数", minimum=1, maximum=100)), "commits、has_more"),
    operation("GetRepoCommit", "读取提交详情与文件差异。", (R("sha", description="要读取的 Git 提交 SHA"),), "提交详情"),
    operation("GetRepoBlame", "读取文件逐行提交归属。", (PATH,), "path、lines、truncated"),
    operation("GetRepoDiff", "读取指定改动的工作树差异。", (PATH,), "文件差异"),
    operation("ListRepoCredentials", "列出当前调用者保存的凭据元数据和远端；需要修改权限。", (), "credentials、remotes"),
    operation("GetRepoLatexBuild", "读取文档的编译状态和可用 PDF 地址。", (PATH, COMPILER), "编译报告"),
    operation("GetRepoAutomationStatus", "读取选中仓库的待提交状态。", (), "repos、dirty_count、actionable_count", batch_limit=500),
    operation("GetRepoDescriptions", "读取选中仓库当前登记的简介。", (), "repos 中含 id、description", batch_limit=120),
    operation("GenerateRepoDescriptions", "为指定仓库生成简介；先检查每个目标的写权限。", (
        P("force", "boolean", "是否为已有简介的仓库重新生成"), PROVIDER), "generated_ids、failed_ids、skipped_ids", write=True, batch_limit=120),
    operation("WriteRepoFile", "按文件摘要保存文本。", (
        PATH, R("content", description="文件的文本内容", allow_empty=True), HASH), "id、path、hash", write=True),
    operation("CreateRepoEntry", "创建文件或目录，目标已存在时返回冲突。", (
        PATH, P("kind", description="要创建文件还是目录", enum=("file", "directory")), P("content", description="文件的文本内容", allow_empty=True)), "id、path、kind、文件 hash（如有）", write=True),
    operation("DeleteRepoFile", "删除工作树中的文件。", (PATH,), "删除结果", write=True),
    operation("MoveRepoEntry", "按摘要移动工作树条目。", (PATH, R("destination", description="仓库内移动后的相对路径"), HASH), "id、path、destination", write=True),
    operation("CommitRepoChanges", "以认证调用者身份提交当前改动。", (
        R("message", description="Git 提交标题", max_length=200), P("description", description="Git 提交正文", allow_empty=True, max_length=8000)), "id、commit.sha、commit.short_sha", write=True),
    operation("AutoCommitRepo", "为当前改动生成提交说明并按照仓库策略推送。", (PROVIDER,), "提交 SHA、推送状态、目标与认证挑战字段", write=True),
    operation("UpdateRepoBranch", "创建或切换分支。", (
        R("operation", description="要执行的 Git 操作", enum=("create", "switch")), R("name", description="分支名称"), P("start_point", description="新分支的起始修订")), "id、current_branch", write=True),
    operation("SyncRepo", "执行指定远端的 Git 同步。认证挑战后可重新提交凭据。", (
        R("operation", description="要执行的 Git 操作", enum=("fetch", "pull", "push")), P("remote", description="同步的 Git 远端名"), P("branch", description="同步的 Git 分支名"),
        P("credential", "object", "一次性 username、secret；只传给 Git 凭据 owner",
          properties={"username": {"type": "string"}, "secret": {"type": "string"}}),
        P("remember_credential", "boolean", "是否保存本次提交的凭据")), "id、operation、credential.saved/used_saved/credential_id", write=True),
    operation("DiscardRepoChanges", "丢弃当前工作树中的改动。", (), "id、discarded_count", write=True),
    operation("DeleteRepoCredential", "经此 Repo 写权限删除当前调用者保存的指定 Git 凭据。", (R("credential_id", description="当前主体保存的 Git 凭据标识"),), "删除结果", write=True),
    operation("CompileRepoLatex", "编译仓库内文档。失败提供编译报告。", (
        PATH, COMPILER, P("from_scratch", "boolean", "是否清理构建缓存后重新编译")), "编译状态；用 GetRepoLatexBuild 读取当前报告和 PDF 地址", write=True),
)
