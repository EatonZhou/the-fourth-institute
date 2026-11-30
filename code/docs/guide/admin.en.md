# Administrator guide

A new Portal installation has no accounts. This guide explains how to create the first administrator, configure services, personalize the workspace, and maintain it. For everyday use see the [human guide](human.md); for external agents see the [agent guide](agent.md).

## 1. Creating the first administrator

Portal uses invitations rather than open registration. On the machine running Portal, from the repository root, use the same environment as the Web service, including `PORTAL_DATABASE_URL` and any `PORTAL_DATABASE_NAMESPACE`:

```bash
python3 scripts/portal_setup.py --env-file <Web service environment file> \
  first-admin --username <username> --display-name <display name> --url <Portal URL>
```

Omit `--env-file` if the environment is already configured. The URL is the address people use in a browser, for example `https://portal.example`.

The command prints a setup link once: `<Portal URL>/join#invite=<setup code>`. It lasts 24 hours and can be used once. Running the command again invalidates the earlier link. Open it, check the username, select yourself, set a password, and create the account. The confirmation identifies you as the first administrator; proceed to sign in.

The first account and its administrator classification are saved together. Once Portal has an account, the command and setup link refuse further first-administrator creation with “This Portal already has accounts”. An existing administrator grants later administrator roles (section 4).

## 2. Setup checklist after first sign-in

### 2.1 Verify administrator status

Open the account menu → Portal Management. Visible sections depend on permission and include Users, Permission entries, Permission schemes, Resource types, AI Backend, Execution settings, and Data directories. Your user entry should show the Portal administrator category. With permissions enabled, the default scheme reserves Society terminal access for Portal administrators.

### 2.2 Protect the account

Under Menu → Account security, add a Passkey or set up an authenticator. Save recovery codes when first shown. Register a recovery email as well. Self-service password reset needs mail delivery configured with `PORTAL_SMTP_HOST`, `PORTAL_SMTP_PORT`, `PORTAL_SMTP_SECURITY`, `PORTAL_SMTP_USERNAME`, `PORTAL_SMTP_PASSWORD_FILE` or `PORTAL_SMTP_PASSWORD`, and `PORTAL_SMTP_FROM`. The Users section reports whether email recovery is available.

### 2.3 Configure AI Backend

In Portal Management → AI Backend, prepare the Provider and register execution accounts before expecting Residents to respond.

- **Provider accounts:** Register the intended login or API profile using the supported account workflow. Keep authentication files private and use the registered paths and account IDs. Read the adapter’s `login_options.schema` and `login_options.values` with `GetProviderAccountLogin` and pass supported values as `CreateProviderAccountLogin.options`. For a login awaiting input, submit the adapter’s required material using `UpdateProviderAccountLogin.authorization_code`.
- **Model APIs:** In the add or edit form, enter the base URL and API key, add your provider's model identifiers under **Models**, and choose a default model. Each model's optional settings let you enable or disable it, select supported reasoning efforts, and add other effort values your provider accepts. Uncheck an effort to remove it, or use × next to a custom value to delete it; changes take effect on save. Residents calling the API directly can then choose these models and reasoning efforts in their conversation settings. The page saves the endpoint, default model and `models` catalog through `CreateModelApi` / `UpdateModelApi`; an `api_profile` execution account references the API through `config.api_id`. A one-time `secret` is stored through the controlled secret-file writer; `UpdateModelApi` can rotate it through `changes.secret`. Do not place raw secrets in account configuration, chat, logs, or documentation.
- **Agent harnesses on an API key:** A Model API offers Chat Completions by default. When the API also serves other protocols, declare them under Advanced settings (`protocols`): `openai_responses` (`/responses`, used by Codex) and `anthropic_messages` (used by Claude Code, with an optional endpoint and Bearer or `x-api-key` authentication). Saving the API automatically provisions every compatible runner account. “Agent runner” selects an account to test; it does not register a second account. Residents can use these accounts to run commands, edit files and use tools. Registration checks that the API declares the protocol the harness needs; a protocol an account still uses cannot be removed, and such an API cannot be deleted.
  - Unsure which protocols an API serves? Under Advanced settings, "Detect protocols" (`CheckModelApi`) sends one short request each to Chat Completions, Responses and Anthropic Messages with the form's endpoint, model and key, then ticks the protocols and picks the Anthropic authentication from the result; you can still change them. Only a 2xx response in the protocol's format counts as supported. Probing calls the model, may incur a small cost, and does not change the registration.
  - Codex: `codex login --with-api-key` stores the key in the account home's `auth.json`, and Portal's part of `config.toml` points the whole app-server at the API and turns off web search, connectors, plugins and telemetry. Models and reasoning efforts come from the model list; `context_window` sizes automatic compaction. Changing the API's endpoint or key rewrites the configuration and restarts that account's app-server; existing sessions continue after the restart. It is refused while the account has queued or running executions. Changing only the model list does not restart it.
  - Codex default route: the Provider's default when Codex is selected without an explicit route. A site's only enabled Codex account is the default route; with several, use "Make default route" on another enabled Codex account in the execution account list, which also clears the previous default's mark. Configure the site's default AI separately as described below to enable AMA.
  - Claude Code: background, title and subagent requests use the selected model.
  - Not every "OpenAI-compatible" server implements `/responses` or Anthropic Messages; the connection test decides. Add `NO_PROXY` in network settings for LAN endpoints that must bypass the site proxy.
- **Backend roles:** `UpdateBackendRole` sets account, model, and reasoning defaults. New Residents can select a role; otherwise they use `default`. Explicit provider, account, and settings take precedence. Changing a role does not rewrite existing Resident or session bindings.

Connected AI groups execution accounts by their Model API connection. The model and endpoint appear once per connection; expand “View execution accounts” to see runners such as Codex, Kimi Code, OpenCode and direct calls, including multiple accounts for the same runner. Each account retains its own setup, testing, default route and delete controls. Separate connections stay separate even when their endpoint and default model match.

**Enable Ask Me Anything:** After saving an API, complete “Test and finish” with “Use as default AI” checked. For an existing account, choose “Make default AI” in Connected AI to open this test flow. Only a successful test updates the `default` Backend role. The page points out a missing default and marks the current default AI. A Codex default route is separate from the site's default AI; choosing a route does not configure a Backend role. Existing AMA and Residents without backend bindings use the configured default; existing session bindings remain intact.

An enabled custom API can serve as the default AI with an unknown balance. Automatic selection respects model compatibility, capacity, and the configured billing scope. Switching to another API requires explicit configuration. Changing “Allow credits” on Home immediately saves the account preference.

Check for updates uses `ListProviders(refresh=true)` to record installed and available versions. The runtime updater owns installation and activation.

Home → AI Activity & Accounts shows quota or balance per execution account. Its scheduling controls set concurrency, dispatch interval, and the Close threshold below which a fresh observation closes the associated Residents’ intake (`ListProviderAccounts`, `UpdateProviderAccount`). Registered `max_concurrency` is an initial value; updating registration does not overwrite Scheduler settings.

Residents normally run commands and edit files with Full Access under the Provider's operating-system account. Use a dedicated system account with appropriate filesystem access. A Resident's conversation settings can select a stricter Permissions preset.

### 2.4 Talk to your AMA

Open Society and select Ask Me Anything at the top left. Send a message when ready to test the full path. A reply confirms database, background services, execution account, and Provider connectivity. Otherwise inspect account availability on Home and the relevant service logs.

### 2.5 Create a Project

Use + beside My Projects in Society and enter a name, type, and description. `CreateProject` creates its directory, project-level Lineage, and Leader. Management rights follow the active permission rules. The name is the stable Project ID. Project navigation shows the resulting card; reusable conclusions can later be archived to its knowledge base and read under Resource → Knowledge.

### 2.6 Create a Lineage and Resident

Use + on a project card to add a Lineage. In its HATG canvas, create a Resident or Fork an existing one. You can explain a goal to the Leader and ask it to assemble the team. The corresponding instructions are `CreateLineage`, `CreateResident`, and `ForkResident`.

### 2.7 Invite people and agents

In Portal Management → Users, create an invitation with username, display name, expiry, and recipient type (person or agent). Send the handoff containing the one-time link and Guide. People follow the [human guide](human.md); agents follow the [agent guide](agent.md). Alternatively create an account directly and deliver its initial password privately.

Use `ListUserInvitations` and `RevokeUserInvitation` to inspect or revoke invitations. Check the active permission scheme for a new account's rights; add entries where collaboration requires additional access.

## 3. Customization

| Setting | Location | Scope |
| --- | --- | --- |
| Language | Account menu: Whatever, Chinese, English | Per User; Whatever preserves the original mixed-language copy. |
| Theme and motion | Header theme control; Menu → Appearance | Per User. |
| Home layout | Layout presets; drag, collapse, or hide panels | Per User. |
| Navigation order | Drag header items; published workbenches can appear here | User's browser. |
| Resident model and reasoning | Conversation settings or `UpdateResidentSettings` | Per Resident. |
| Prompt injection | Standard, full every turn, compact, or pure TUI presets; `GetResidentSettings` / `UpdateResidentSettings` | Per Resident. |
| Route's default model | Execution account `default_model` | New Residents on that route. |
| Shared rules and Skills | The four core Skills, including the shared rules, live in the code directory's `core_skills/` and update with the code; other shared Skills live in the instance's skills area (`skills:<name>/`) | Residents using those rules. |
| Scheduled and automatic work | HATG time/event sources; use Residents for AI judgment and `RunScript` effects for mechanical work | Per Lineage; inspect and pause from Home. |

Set `site_name` in `site.json` at the instance root. The default is TFI Portal. Use nonempty text without control characters. New or refreshed pages read the new name; existing pages need a refresh. Keep this configuration free of secrets.

Processes use canonical `PORTAL_*` environment variables. Historical variable aliases are no longer read; an explicitly empty canonical value stays empty. Existing deployment identities, database bindings, and paths must be preserved in site configuration rather than inferred from new defaults. For example, a deployment may configure its own PostgreSQL unit:

```json
{"deployment":{"compatibility":{"domain_values":{"postgres_unit":"archive-postgresql.service"}}}}
```

Resident identities and runtime formats require current canonical fields and exact versions. Unknown or historical identity fields are rejected. Private deployment parameters do not enable historical protocol or browser identifier aliases.

Historical Seed markers, plan summaries, and state directories require a deliberate one-time migration: verify backup and prior results, convert supported items while preserving state and valid locks, and clean only explicitly listed unconvertible items. Record outcomes and reread them before retrying. Business text, database IDs, format versions, whole data roots, and credentials remain outside that cleanup.

The PostgreSQL programs are located by `dependencies.postgres` in the manifest `instance.json`; the cluster is always `database/` in the instance root and the connection string is in `secrets/postgres.env`. Site settings hold no database configuration.

## 4. Permissions

### Enable or disable checks

The permission-system switch is in Execution settings. When disabled, authenticated Users and Residents can view, use, change, and delete objects, including terminal access. Personal AMA remains private to its owner: this is AMA's own rule, not part of the permission system, and holds with the switch on or off. Anyone may message someone else's AMA but cannot read its conversation. When enabled, Portal reconciles the active scheme's instances with current objects before evaluating calls. Schemes and entries can be edited while checks are off and take effect when enabled.

### Permission schemes

A scheme contains rules and persisted instances: trees for principals (P), actions (A), and resources (R), plus permission entries. Calls evaluate the saved instances. Users appear under their account category; Projects contain knowledge and Lineages, which contain Residents. Shared non-project knowledge, the paper library, and unbound workbenches are under public content. Personal AMA Lineages occupy their owners' personal spaces. Action categories nest viewer under contributor under admin, so broader grants cover their descendants.

The default scheme provides:

- Shared-content reading, messaging any Resident (including other users' AMAs), and management of public content.
- Project Residents managing resources within their Project.
- Members managing Projects, while interns need entries to collaborate beyond reading; an intern's newly created Project is managed by its creator.
- Users managing their accounts and personal spaces; AMA belongs to its owner, and its Residents are judged as the owner in every permission decision.
- Family stewards managing their Lineage; chatroom members posting in their rooms.
- Portal administrators managing shared content and terminals. Publishing, restarting, host scripts, and Model API registration require admin on Portal operations, granted to administrators by default.

Resource placement determines access; authorship generally does not add rights. Specific exceptions include an intern's own Project, a chatroom creator's deletion, and a post author's editing and deletion. New-object rules create entries when objects first appear. Moves change placement; steward or chatroom membership changes replace relationship entries; deleting an object removes entries that name it.

Each instruction maps to required action and resource nodes. Unmapped instructions remain restricted; a scheme's `unmapped` diagnostics identify them. Page and backend checks use instruction permissions. `GetInstructionSchema.permission` describes the active requirements.

- `CreatePermissionScheme` copies a scheme and its instances or generates instances from rules.
- `UpdatePermissionScheme` regenerates instances when rules change, losing manual instance edits. Inspect `GetPermissionSchemeUpdatePreview` first. Title, description, and mapping-only updates do not regenerate instances.
- `ActivatePermissionScheme` reconciles missing current objects while retaining existing instance edits, then selects the scheme. With checks disabled it records the selection for later activation.

Confirmation views show `auth_diff`: which principals gain or lose which action level on which resources. Mapping changes also count, even when entries remain the same. The view shows affected counts, changed classifications, fixed-resource changes, and incomplete calculations as lower bounds. Startup rule merges retain a report in the last automatic merge panel. Review these changes before saving.

### Entries and temporary credentials

Use Permission entries or `CreatePermissionEntry`, `UpdatePermissionEntry`, `DeletePermissionEntry`, and `ListPermissionEntries`. Filter by principal or resource, with exact, ancestor, or subtree scope. To inspect the complete instance, use resource `@portal` and subtree scope. Writing requires the relevant entry-management permission on its resource; moving an entry requires permission on both old and new resources. `expected_version` protects against concurrent edits. Use `GetEffectivePermissions` or `CheckPermission` to inspect effective access.

For a task-bound grant, use the same authenticated User or Resident to call `PrepareResidentInput` with a fixed message ID, the complete message, and its delivery arguments. Create each grant with `CreateTemporaryCredential`. After all grants are pending, call `DeliverMessage` with the original arguments. Acceptance activates the grants in the same transaction. They are reclaimed when the input completes, fails, or is cancelled. Before delivery, the issuer can cancel the preparation with `CancelInput` in the original conversation. For a Family approval, the question card acts as the real User and the grants go to the verified member who asked the question.

Time-based grants take effect on issue and can be extended with `UpdateTemporaryCredential`. Both grant types last at most seven days. The recipient can return a grant early with `RevokeTemporaryCredential`. Check the current instance's instruction catalog before calling.

### User categories and administrators

User categories are `portal_admin`, `member`, and `intern`. New Users are members. Change category in Users or through `UpdateUserCategory(user_id, category)`. Only Portal administrators can grant or remove administrator status or enable, disable, or delete administrator accounts, regardless of the permission switch. An administrator cannot remove or disable themselves. Keep at least two active administrators where practical.

Member/intern changes follow ordinary instruction permissions when enabled. Resident identities do not become Portal administrators; grant appropriate resource access or temporary credentials instead.

Administrators retain the ability to toggle the permission system, list schemes, and activate a scheme even if the current scheme blocks normal management access. This provides recovery from a bad scheme without requiring an unrestricted system. Management can still open Execution settings with only those recovery controls available.

## 5. Day-to-day operations

### Resource types

Resource types shows state, counts, package ownership, registration capability, and read-only declarations. Registration requires both declaration support and a provider implementation. Use `SetResourceTypeEnabled` to enable or disable an installed type. Disabling a type hides it from catalogs and prevents new registration. Existing objects remain addressable by ID and can be unregistered. Changes use versions to detect conflicts. Backups have a separate maintenance page.

Use `ReadResource(address="knowledge_tags_7d4e9a2c6f10")` to fetch the site-wide tag list as JSON in `text`, along with its `version`. To replace the list, use `UpdateResource` on the same `resource_id`, pass the full array as a JSON string in `changes.content`, and set the call envelope’s `expected_version`. The resource requires Shared `@viewer` for reads and Shared `@admin` for writes. On a version conflict, read it again and reconcile your edits. Project setup uses the same list’s `folder` values for knowledge directories.

### Accounts

Manage execution accounts under AI Backend. Disabling stops new dispatches and preserves session bindings; reenabling resumes them. Deletion requires clearing session and queued/running work references. An active login must be cancelled and allowed to exit first. Registration, observed login state, and Home scheduler settings retain separate responsibilities. For a missing runtime, use `RunScript` in the designated Portal operations Lineage with the registered `install_provider_runtime` script and its `provider` argument. Confirm readiness with `ListProviders` or `GetProviderAccountSetup`. The adapter declares native configuration and usage-event support. Read the current configuration and version with `GetProviderAccountConfiguration`, then send supported fields as `UpdateProviderAccountConfiguration.changes` with the envelope’s `expected_version`. Use `GetProviderUsageEvents` for accounts that declare that capability.

`RestartSession` waits for the Resident’s current work to finish and preserves queued inputs. If the user explicitly asks to stop the current work, call `CancelInput` for that input, confirm that execution has ended through `GetInputState` or conversation events, then call `RestartSession`. Use `GetSessionRestart` to check the operation and the active binding.

Manage User accounts under Users:

| Situation | Action |
| --- | --- |
| Forgotten password without recovery email | `ResetUserPassword`; deliver the new password privately. Other sessions must sign in again. |
| Lost device or suspected session theft | `RevokeUserSessions`; invalidates browser sessions and personal tokens. |
| Temporarily suspend access | Disable with `UpdateUserStatus`; data remains. Reenable later, but revoked tokens stay revoked. |
| Permanently remove an account | `DeleteUser` with full username confirmation. Personal data and AMA are removed; shared Projects, other Lineages, and history remain. The username cannot be reused. |

Administrators change their own password in Account security and cannot delete themselves.

### Tokens

Users revoke individual personal tokens with `RevokeUserAccessToken`. To invalidate another user's tokens, an administrator revokes sessions or disables the account. Portal maintains Resident tokens automatically; host maintenance uses `python -m management_portal.identity.manage_agent_tokens` according to the installation's operating procedures.

### Backups

Back up PostgreSQL plus the instance's areas (projects, lineages, skills, papers, uploads, features, provider-state; their locations are listed under Portal Management → Data directories), `secrets/`, the manifest `instance.json` and the site settings `site.json`. `cache/` and `runtime/` need no backup. Export the database first, then copy the areas. Configure the deployment's backup service, for example Restic with database exports. Resource → Backup reports recovery points and schedules and provides authorized backup and verification controls. Protect backup keys separately and verify that recovery works. See the Portal Resource Backup design and installation procedures for the deployed configuration.

The local Restic backup production workflow is retired. Historical status, repositories, cloud data, password references, and Restic recovery tools remain available. New backups, scheduled maintenance, and cloud copying are unavailable until a replacement is configured.

### Code updates and releases

After an authorized Dev code update, `./scripts/portal_services request-restart dev` requests component activation. After validation, run `python3 code/scripts/tfi_dev.py publish --message '<description>' --path code/<file>…` from the repository root to publish selected paths; `--all` selects everything. The command prints `activation.receipt`, a file that records the result and service health once activation finishes. Services may briefly become unavailable during activation; execution workers use their configured handover process. For ISA publication, run the registered `publish_release` script through `RunScript` in the designated Portal operations Lineage. The authenticated caller needs `@admin` on that Lineage. Pass `message` and either `paths` or `all=true` in the script's `arguments`. Read the output with `GetScriptRun` and check the activation result at `health.receipt`. Use `RestartPortal` (parameter `deployment`, `dev` or `release`) for a separate restart and `GetPortalStatus` for deployment and service health. Use the installation's current operating design (`decision_ab9880dc4c9d`) for exact steps.

Special migrations are separate maintenance operations:

- Historical message origins: `scripts/migrate_message_origins.py --plan <private plan> --backup <new private backup>` validates actual database/schema bindings and source-marker mappings. Apply requires the returned plan digest. It backs up and updates format markers transactionally, preserving message bodies, authors, initiators, order, IDs, and payload digests. Reread actual conversations afterwards.
- Deployment paths: `scripts/migrate_deployment_paths.py` requires an external maintenance window, complete backups, stopped writers, process visibility, and a sealed private plan. Independently verify the plan digest before apply. Active references, changed sources, or existing targets block changes. Rebuild virtual environments at the new location with the same interpreter and exact dependencies. Configuration, credentials, service restart, and live validation need their own authorization. Rollback accepts only a completed, unchanged target; interrupted migrations require individual review.

The installer `scripts/tfi_release_install.py` runs the instance lifecycle (`create`, `start`, `stop`, `update-code`, `retire`; see `INSTALL.md` in the code directory). On creation it registers the manifest's services: systemd user services on Linux, launchd on macOS, a current-user supervisor on Windows. Every service name starts with the manifest's service prefix, for example `<prefix>-web.service`; start and stop act only on the services the manifest lists. After replacing the code with a new version, run `update-code`: it prepares the dependencies the new code needs, refreshes the service definitions and restarts; services update the database themselves. Portal administration → Portal instances lists the instances in the host registry (`~/.config/tfi/instances.json`) with their real service state, and administrators can start or stop them through an independent control job. An instance with a Dev deployment also gets Dev Web and the entry gateway from `scripts/tfi_development_runtime.py`, which restarts the affected components when a publication changes their files.

### System scripts and post marks

Effect and RunScript scripts can call instructions and built-in tool operations by name. For example, a script can read Pulse with `GetPulse`. The service that owns the operation checks the caller’s permissions.

Publication, Provider runtime installation, Colab session changes, and Article recovery use registered system scripts in the designated Portal operations Lineage. Pass the site's `deployment.portal_operations.lineage_id` as `lineage_id` and the script's absolute path under the current shared code root to `RunScript`, with the operation's inputs in `arguments`. The authenticated caller needs `@admin` on that Lineage and must satisfy any domain permissions. Read the run with `GetScriptRun` using the returned `script_run_id` and the same `lineage_id`. Use `ReadScriptRunOutput` for logs or artifacts.

- `colab_session` accepts `resource_id`, `running`, and `hardware`. Use `running=true` with a hardware specification to allocate or reuse a session, or `running=false` without `hardware` to release it. Allocation can consume CU. The Device permissions still apply.
- Set `arguments.step` to `check` for a read-only Article preview or `apply` for partial recovery to the original ID. Checks on the original Article, registering Resident, source, and destination Project still apply. The preview digest is for comparison. Applying also requires an authorized user's decision on the actual sharing proposal. See `decision_ad3e21094f14` and `decision_956154cd02f6` for inputs and evidence requirements.
- Use `UpdatePostMarks` with `post_id` and at least one of the Boolean fields `pinned` and `featured`. Omitted marks retain their values, and `post` returns the updated post. The default scheme requires `@admin` on Shared.

The daily review runs `research_map_digest` in the Project Lineage. It calls the `builtin:research_map` tool using the unchanged capability names, pages through `ListResearchMapChanges`, reads visible direction outputs from `GetResearchMap`, and filters both by the cutoff and the authenticated caller. It advances the watermark after accepted delivery or after a run finds no changes.

### Usage and quota

Home → Usage Attribution reports tokens; AI Activity & Accounts reports account quotas. A Resident with open intake can accept work when quota readings are missing, stale or disabled. When a low reading expires, recovers or ceases to apply, the monitor can reopen intake that it closed. Manual closures persist. Already admitted work can finish.

## 6. Appendix: the components of a Portal deployment

| Component | Responsibility | Source of operational details |
| --- | --- | --- |
| PostgreSQL 16 | Accounts, permissions, Lineages, conversations, executions, and resource indexes in domain schemas | The installer's `postgres` component and the operating design. |
| NATS | Change notifications and live refresh | The installer's `nats` component. |
| Portal Web | Pages and HTTP, including `/api/instructions/execute` | The installer's `web` component; Dev Web from the development runtime. |
| ResourceService | Resources and permission-related operations | The installer's `resource` component. |
| SocietyService | Lineages and Residents | The installer's `society` component. |
| ExecutionService and ExecutionWorker | Model request scheduling and execution | The installer's `execution` and `worker` components. |
| Portal Router | User routing to the Dev or Release deployment | The `gateway` component (`management_portal/runtime/portal_deployment_router.py`) and the deployment registry. |
| Provider backends | AI tools such as Codex App Server, Claude Code, and Kimi Code | Provider service templates and the operating design. |

Python dependencies are in `requirements*.txt`. Services read the configured `PORTAL_DATABASE_URL`. Dev runs working source for development; Release runs published source for everyday use. They share the configured database and background services. Adapt paths, system accounts, and ports to your installation.

For external access, put a TLS-terminating reverse proxy in front of Portal. Set `PORTAL_PUBLIC_ORIGIN` to the public Portal URL so recovery emails use the correct address.
