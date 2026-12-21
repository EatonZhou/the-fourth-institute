(() => {
  "use strict";
  const execute = (name, args, options) => window.PortalToolClient.execute("builtin:repo", name, args, options);
  const read = async (name, args, options) => (await execute(name, args, options)).data;

  async function currentView(name, args, receipt, options) {
    const repo = { repo_id: args.repo_id };
    if (name === "UpdateRepoBranch") return read("GetRepoWorkspace", repo, options);
    if (name === "SyncRepo" || name === "DiscardRepoChanges") {
      return { ...receipt, workspace: await read("GetRepoWorkspace", repo, options) };
    }
    if (name === "CompileRepoLatex") {
      return read("GetRepoLatexBuild", { ...repo, path: args.path, compiler: args.compiler }, options);
    }
    if (name === "GenerateRepoDescriptions") {
      // A concurrent batch may already have saved a description we skipped.
      const ids = [...receipt.generated_ids, ...(receipt.skipped_ids || [])];
      const view = ids.length
        ? await read("GetRepoDescriptions", { repo_ids: ids }, options)
        : { repos: [] };
      return { ...view, errors: receipt.failed_ids.map(id => ({ id })) };
    }
    if (name === "AutoCommitRepo") {
      const [status, history] = await Promise.all([
        read("GetRepoAutomationStatus", { repo_ids: [args.repo_id] }, options),
        receipt.commit ? read("ListRepoCommits", { ...repo, revision: receipt.commit.sha, limit: 1 }, options) : null,
      ]);
      const commit = history?.commits[0];
      return { ...receipt, automation_status: status.repos[0], message: commit?.subject, reason: commit?.body };
    }
    return receipt;
  }

  function mutation(name, args, options = {}) {
    const { idempotencyKey = `repo:${name}:${globalThis.PortalUIPrimitives.randomUUID()}`, ...readOptions } = options;
    return async () => {
      let result;
      try {
        result = await execute(name, args, { ...readOptions, idempotencyKey });
      } catch (error) {
        const challenge = error.details?.auth_challenge;
        if (name === "SyncRepo" && error.body?.replayed && challenge && !challenge.remote) {
          const { remotes } = await read("ListRepoCredentials", { repo_id: args.repo_id }, readOptions);
          const remote = remotes.find(item => item.remote === args.remote) || (!args.remote && remotes.length === 1 && remotes[0]);
          if (remote) error.details.auth_challenge = { ...challenge, ...remote, repo_id: args.repo_id,
            operation: args.operation, branch: args.branch };
          else delete error.details.auth_challenge;
        }
        throw error;
      }
      const { receipt } = result;
      try {
        return await currentView(name, args, receipt, readOptions);
      } catch (error) {
        if (readOptions.signal?.aborted) throw error;
        const message = window.PortalI18n.text`操作已提交，读取最新状态失败：${error.message}`;
        throw Object.assign(new Error(message, { cause: error }), {
          code: error.code, status: error.status, details: error.details, receipt,
        });
      }
    };
  }

  window.PortalRepoTool = Object.freeze({ read, mutation });
})();
