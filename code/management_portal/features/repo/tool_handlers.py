"""Repo Tool adapters to the existing checkout, Git, model and build owners."""

import re

from management_portal import permission_system
from management_portal.hatg.contracts import InstructionError
from management_portal.resources import resource_identity_backend
from management_portal.resources.git import checkout, git, history, network
from management_portal.web import web_resources

from . import (workspace_ai, workspace_auto_commit, workspace_descriptions, workspace_files,
               workspace_latex, workspace_operations, workspace_overview, workspace_statistics)

OWNER = "web"


def _require_repo(repo_id, actor, *, write):
    if not isinstance(repo_id, str) or not re.fullmatch(r"repo_[0-9a-f]{12}", repo_id):
        raise ValueError("invalid repo ID")
    web_resources._require_resource(repo_id, actor)
    if write and not permission_system.allows(actor, "UpdateResource", {"resource_id": repo_id}):
        raise PermissionError("没有修改此 Repo 的权限")


# Only bounded operation facts enter the execution store. Source, diffs, build
# logs, generated prose and network output stay with their respective owners.
def _fields(values, names):
    return {key: values[key] for key in names if key in values}


def _receipt(name, result):
    receipt = _fields(result, ("id", "path", "destination", "kind", "hash", "deleted",
                               "current_branch", "discarded_count", "credential_id", "operation"))
    if name == "CompileRepoLatex":
        receipt["status"] = result["status"]
    if result.get("commit"):
        receipt["commit"] = _fields(result["commit"], ("sha", "short_sha"))
    if name == "SyncRepo":
        receipt["credential"] = _fields(result.get("credential") or {}, ("used_saved", "saved", "credential_id"))
    if name == "AutoCommitRepo":
        receipt.update(_fields(result, ("committed", "pushed", "outcome")))
        receipt["push"] = _fields(result.get("push") or {}, ("attempted", "ok", "branch", "remote"))
        receipt["ai"] = _fields(result.get("ai") or {}, ("provider", "model"))
        if challenge := result.get("auth_challenge"):
            receipt["auth_challenge"] = _fields(challenge, (
                "kind", "repo_id", "remote", "branch", "operation", "protocol", "host", "path",
                "auth_type", "provider", "secret_label", "help_text", "rejected", "remember_default"))
    return receipt


def _model_failure():
    return InstructionError("instruction.bad_gateway", "Repo 模型服务生成失败", http_status=502,
                            details={"reason": "repo.model_generation_failed"})


def _workspace(function, *, with_actor=False):
    def invoke(inv):
        args = {key: value for key, value in inv.arguments.items() if value is not None}
        repo_id = args["repo_id"]
        _require_repo(repo_id, inv.caller, write=inv.declaration.mutates or inv.name == "ListRepoCredentials")
        if credential := args.get("credential"):
            if set(credential) - {"username", "secret"} or not all(isinstance(v, str) for v in credential.values()):
                raise ValueError("credential accepts only username and secret strings")
        if with_actor:
            args["actor"] = inv.caller
        try:
            result = function(**args)
        except git.GitAuthenticationRequired as exc:
            raise InstructionError("instruction.conflict", str(exc), details={"auth_challenge": exc.challenge}) from exc
        except checkout.RepoWorkspaceConflict as exc:
            raise InstructionError("instruction.conflict", str(exc)) from exc
        except workspace_latex.RepoLatexError as exc:
            raise InstructionError("instruction.unprocessable", str(exc), details={"report": exc.report},
                                   commit_state="unknown") from exc
        except git.GitOperationError as exc:
            raise InstructionError("instruction.unprocessable", str(exc), commit_state="unknown") from exc
        except workspace_ai.CommitMessageGenerationError as exc:
            raise _model_failure() from exc
        if inv.declaration.mutates and inv.name != "CompileRepoLatex":
            web_resources._notify_resource_index(resource_id=repo_id, resource_type="repo", kind="updated")
        if inv.declaration.mutates:
            return {"receipt": _receipt(inv.name, result)}
        return {"data": result}

    return invoke


def _batch(inv):
    ids = inv.argument("repo_ids")
    if not ids:
        raise ValueError("repo_ids must contain at least one repo")
    for repo_id in ids:
        _require_repo(repo_id, inv.caller, write=inv.declaration.mutates)
    if inv.name == "GetRepoDescriptions":
        return {"data": {"repos": [{"id": repo_id, "description": resource_identity_backend.get_repo_record(repo_id).get("description", "")}
                                   for repo_id in ids]}}
    if not inv.declaration.mutates:
        return {"data": workspace_overview.repo_automation_status(ids)}
    try:
        result = workspace_descriptions.generate_repo_descriptions(
            ids, force=inv.argument("force", False), provider_id=inv.argument("provider_id", ""), actor=inv.caller)
    except workspace_ai.RepoDescriptionGenerationError as exc:
        raise _model_failure() from exc
    if result["generated_count"]:
        web_resources._notify_resource_index(resource_type="repo", kind="updated")
    return {"receipt": {"generated_ids": [row["id"] for row in result["repos"]],
                        "failed_ids": [row["id"] for row in result["errors"]], "skipped_ids": result["skipped"]}}


HANDLERS = {
    "GetRepoWorkspace": _workspace(workspace_overview.repo_overview),
    "ListRepoTree": _workspace(workspace_files.list_repo_tree),
    "GetRepoStatistics": _workspace(workspace_statistics.repo_statistics),
    "ReadRepoFile": _workspace(workspace_files.read_repo_file),
    "SearchRepoFiles": _workspace(workspace_files.search_repo_files),
    "ListRepoCommits": _workspace(history.list_repo_commits),
    "GetRepoCommit": _workspace(history.read_commit),
    "GetRepoBlame": _workspace(history.blame_repo_file),
    "GetRepoDiff": _workspace(history.working_diff),
    "ListRepoCredentials": _workspace(network.list_repo_credentials, with_actor=True),
    "GetRepoLatexBuild": _workspace(workspace_latex.repo_latex_status),
    "GetRepoAutomationStatus": _batch,
    "GenerateRepoDescriptions": _batch,
    "GetRepoDescriptions": _batch,
    "WriteRepoFile": _workspace(workspace_files.write_repo_file),
    "CreateRepoEntry": _workspace(workspace_files.create_repo_entry),
    "DeleteRepoFile": _workspace(workspace_files.delete_repo_file),
    "MoveRepoEntry": _workspace(workspace_files.move_repo_entry),
    "CommitRepoChanges": _workspace(workspace_operations.commit_repo_changes, with_actor=True),
    "AutoCommitRepo": _workspace(workspace_auto_commit.auto_commit_repo, with_actor=True),
    "UpdateRepoBranch": _workspace(workspace_operations.update_repo_branch),
    "SyncRepo": _workspace(workspace_operations.sync_repo, with_actor=True),
    "DiscardRepoChanges": _workspace(workspace_operations.discard_repo_changes),
    "DeleteRepoCredential": _workspace(network.delete_repo_credential, with_actor=True),
    "CompileRepoLatex": _workspace(workspace_latex.compile_repo_latex),
}
