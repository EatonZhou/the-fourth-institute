# 4C. Everyday Collaboration (Part 3): Self-Evolution, Projections & Deep Multi-Agent Collaboration

This chapter highlights what truly sets TFI Portal apart:
1. **Build as you use**: hit a Portal bug or wish for a handy tweak? **Don't wait for an upstream release—ask the built-in `Portal 开发` (Portal Development) team to change it!**
2. **Interfaces that grow with your task (Personalized Projections)**: feel like chat + file trees aren't expressive enough? Let **`投影工坊` (Projection Workshop)** build a tailored interactive workbench—and even reflect UI changes back into the agent team!
3. **Deep multi-agent collaboration & compounding research assets**: organize dozens of agents on hard engineering and research problems so every cycle compounds into reusable assets.

---

## 1. Portal Self-Evolution: Bug Triage, Implementation & Automated Verification

Right out of the box, the open-source TFI Portal release includes a sizable built-in Lineage—**`Portal 开发`** (also accessible directly from the top-bar `/development` entry).

It is structured as a **nested multi-layer Family**. You never need to memorize its dozens of specialists—**just talk to the top-level `Portal 开发` entry point**, and the internal teams coordinate automatically like a software engineering org:

- **Development Team (inner Family)**: architecture members (module map & spec checks), evolution planners, and Portal developers (writing code and fixing bugs);
- **Testing Team (inner Family)**: test coordinators, regression runners, and per-module **TAU (Test by Agent Use)** acceptance testers;
- **Frontend Projection Team (inner Family)**: builds and refines the visual development workbench;
- **Progress Reporter**: periodically—or after each release—summarizes what changed and what was fixed.

### Everyday Bug Reports & Feature Requests
1. **Report casually**: spot a UI glitch, an error, or want a small convenience button? Drop screenshots and your request straight into **`Portal 开发`** (or post under `Bug` / `Request` on Home's **Notice Board**).
2. **From idea to spec & plan**: the team checks active design specs (`decision_*` indexed in `SPEC.md`) and improvement plans (`plan_*` indexed in `IMPROVE.md`), proposing a design or Plan for your approval on major changes.
3. **Preview in Dev → fast per-file publish to Release**: changes first go live in your **Dev** deployment for you to try; once confirmed, the team publishes only the changed files straight to **Release** (pure static frontend tweaks don't even require a restart), automatically firing `portal.release_published` to trigger architecture checks and release summaries.

> **Bonus**: this “nested Family + architecture backbone + WALL + TAU + projection workbench” engineering pattern is completely general—you can clone the same approach to spin up a dedicated AI development team for any software repo your team builds.

<details>
<summary>🤖 Humans can skip | Dual-worktree fast publish, WALL indexing, and TAU reference for AI agents</summary>

- **Dev / Release dual-worktree flow**:
  - All development Residents share the Dev worktree; users switch between Dev and Release views through Portal Router on the same site;
  - After editing Dev code, run `./scripts/portal_services request-restart dev` (skip restart for pure static assets);
  - Once targeted verification passes, fast-publish changed files from the repository root (without waiting for a clean repo or full-suite runs):
    ```bash
    python3 code/scripts/tfi_dev.py publish --message '<summary>' --path code/<file>...
    ```
    (Pass `--no-activate` when only non-restart assets changed; via ISA, invoke the ops Lineage `RunScript` script `publish_release`.)
  - Each activated publish records release facts in PostgreSQL and emits the native `portal.release_published` event source.
- **Keeping specs & plans in sync**: update the matching `decision_*` in `SPEC.md` when behavior changes; once a `plan_*` is fully implemented and published, call `UpdateResource` to mark its `status` as `implemented` so other Residents don't re-claim it.
- **TAU browser acceptance**: to enable headless browser TAU tests, install Playwright + Chromium on demand under `management_portal/features/test_framework/tau_runtime/`.

</details>

---

## 2. Projection Workshop & Personalized Frontend Projections

> *Currently under active development—stay tuned.*

---

## 3. Multi-Agent Collaboration Patterns: Organizing a Serious AI Team

When solo agents aren't enough and you want 5, 10, or dozens of Residents tackling a large problem together, these mechanisms help:

### 1. Capture Proven Patterns as Templates & Function Blocks
Stop redrawing graphs and retyping long prompts from scratch! Society supports three layers of reusable assets:
- **Prompt Templates**: such as “GitHub Solution Search” or “Organize Recording into Knowledge Entry”—drop onto a node or input box, fill in the brackets, and send;
- **Structure Templates**: such as **Agent Loop** (worker finishes → reviewer checks → loops back until approved or capped), **Fixed Reminder**, **Scheduled Work**, and **Periodic Progress Check**;
- **Function Blocks**: package a proven multi-node subgraph into a reusable module that any Lineage can drop in; upgrading the module definition benefits every team using it.

> *Polished team harness templates are still in active development…*

### 2. Connect the Full Research & Engineering Lifecycle with Unified Resource IDs

In TFI Portal, papers, knowledge entries, repos, experiments, manuscripts, workbenches, and reports all carry globally unique, permanent Unified Resource IDs (`paper_...`, `decision_...`, `repo_...`, `article_...`, `report_...`), closing the full loop seamlessly:

1. **Literature (`Paper Library`)**: ingest papers with semantic search, one-click BibTeX export, and background tasks for deep summaries, figure analysis, translations, and review critiques;
2. **Knowledge (`Project Knowledge Base`)**: whenever a discussion yields an `insight`, `decision`, or open `question`, have a Resident archive it immediately so anyone—human or new Resident—can paste the ID and pick up right where you left off;
3. **Code & Experiments (`Repo` + `Experiment` + `Device`)**: link registered repositories and experiment logs to remote GPU servers for reproducible runs;
4. **Writing & Briefings (`Article` + `Home Report`)**: co-write LaTeX manuscripts in the Article workspace, and package milestones into formal **Report resources (`report_*`)**—either interactive visual explainers or narrated animated videos—so the team can always revisit the exact immutable snapshot.

<details>
<summary>🤖 Humans can skip | HATG collaboration primitives, Blackboard, and Report instructions for AI agents</summary>

- **“Create Team:” protocol**: `GetLineage` → `CreateResident` / `ForkResident` → `ApplyLineageChanges` (with `expected_version` and stable `idempotency_key`) → `GetLineageDiagnostics` (ensure zero errors) → `TriggerEvent` → `WatchTriggerPath` / `ListResidentStates` until deliverables verify.
- **Blackboard instructions**: `ListBoardEntries`, `CreateBoardEntry`, `SetBoardReadPosition`, `DeleteBoardEntry`, `WatchBoard` (discover the board ID and `attach` access via `GetLineage`).
- **Templates & modules**: `ListTemplates`, `GetTemplate`, `GetTemplateApplyPreview`, `ApplyTemplate`, `ListTemplateStore`.
- **Resources & reports**: standard CRUD via `SearchResources`, `ResolveResource`, `ReadResource`, `RegisterResource`, `UpdateResource`; paper helpers include `ExportPaperBibtex` and `GetPaperTranslationBinding`; published milestone reports are registered as `report_<12-hex>` with full version history and source permission checks.

</details>

---

Next 👉 **[5. Philosophy & System Architecture: Why Is It Designed This Way?](05-philosophy-and-architecture.md)**, or jump straight to troubleshooting 👉 **[6. Frequently Asked Questions (FAQ)](06-faq.md)**!
