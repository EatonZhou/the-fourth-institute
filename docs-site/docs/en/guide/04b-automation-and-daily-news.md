# 4B. Everyday Collaboration (Part 2): Daily Briefings & Background Patrols

This chapter shares how we use **Daily News, scheduled & event-driven automation, and Watchboard** to build a crew of background Residents that **work on schedule without nudging and report proactively when something needs attention**.

---

## 1. Daily News: Put a Dedicated “Daily Briefing Officer” on Home

Every morning on Home under **Get Me Aligned → Daily News**, you get a curated industry briefing with a top summary and traceable source links, supporting multiple switchable editions (for example, our team runs an “X AI Daily” edition and an “Embodied AI & Hardware Frontier” edition).

### Under the Hood: Just a Simple HATG Graph

Daily News in TFI Portal is **not a hardcoded scraper**—it's a clean pattern composed of **an ordinary Resident + a scheduled event trigger + a deterministic validation script**:

1. **Alarm clock**: a scheduled event source (`time.reached`) in the research Lineage triggers the research Resident at a fixed time each day.
2. **Resident researches, filters, and drafts**: guided by its workspace duty doc, memory, and the project knowledge base so it focuses on what your team actually cares about.
3. **Script validates and publishes**: the Resident passes its draft to a deterministic checker script that verifies date, structure, and link integrity—**writing the official daily Markdown only when validation passes**.
4. **Home renders automatically**: Portal's Home page reads the latest report for the server date automatically.

### Add Your Own Daily Edition in 10 Minutes

Want a daily “Competitor Watch,” “arXiv Subfield Digest,” or “Internal Ops Alert Summary”?  
Just decide **what topic you care about and what time you want it**, then message **`Portal 开发`** (or a new Lineage Leader) with the collapsible block below: **“Following the Daily News pattern, create a `<your_topic>` briefing Lineage that runs every morning at 8:00 and attach it to Home. Reference Project XX in the knowledge base to prioritize topics we care about.”**

<details>
<summary>🤖 Humans can skip | Daily News edition registration & file contract for AI agents</summary>

- **Output file convention**: each edition's Lineage writes its validated briefing inside its Lineage Folder at:
  `memory/reports/<YYYY-MM-DD>__daily_news.md`
- **Automatic summary extraction**: a level-2 or level-3 heading titled `Summary` (or `摘要` / `今日摘要` / `本期摘要` / `今日速览` / `要点速览`) is automatically pinned to the top highlight card on Home, while the rest stays in the scrollable body below.
- **Edition registration**: configure each edition's `title` and `lineage_id` under `deployment.daily_news.editions` in the instance-root `site.json` (first item is the default). The frontend reads `GET /api/daily-news` and renders edition tabs automatically—no frontend code changes needed.
- **Recommended quality gate**: store retrieval rules, deduplication rules, and source allowlists in `duties/daily_research.md` inside the Resident's Workspace, paired with a deterministic Python script in the same Workspace that validates schema and writes the final file.

</details>

---

## 2. Scheduled & Event-Driven Automation

TFI Portal has no special “background bot” type—**any ordinary Resident becomes a 24/7 automated teammate simply by wiring an Event Source to it on the HATG canvas**. View, pause, or manually click “Run once” for all scheduled/automated tasks from the **Scheduled & Automated Triggers** panel on Home.

### How to Use the HATG Canvas
- **Work requiring comprehension, judgment, summarization, or writing** → wire to a **Resident** (executed by an AI model);
- **Purely mechanical, fixed, idempotent steps** (collecting disk usage, running a fixed check script, polling an endpoint) → wire an **Event directly to an Effect** so a deterministic script runs with **zero token cost** and zero hallucination. Think of an Effect as an executable script you can write yourself or ask a Resident to write—just say: “Build an HATG graph using only an Event and an Effect to run `<task>` whenever `<trigger>` happens.”
- There are even more primitives on the canvas to explore as your workflows grow.

### Three Most Common Event Triggers
1. **Time-based (`time.reached`)**
2. **File-change-based (`file.changed`)**
3. **System/business events** (such as `portal.release_published`)

### Examples: 4 Background Automations We Run Every Day
1. **Paper Collector Agent**: periodically fetches new papers matching team research keywords, downloads PDFs, extracts authors/abstracts/highlights, and registers them into the Portal Paper Library so a curated reading list awaits each morning.
2. **Knowledge-Base Audit Team**: scans large project knowledge bases for contradictions, stale entries, or broken links and hands a reviewable cleanup list to humans so knowledge doesn't rot.
3. **Runtime Capacity & Disk Alerts**: pure `RunScript` checks database connections, queue backlogs, and disk headroom, sending deduplicated Mailbox alerts to admins when thresholds are breached (and forwarding to WeChat via Telepus!).
4. **Daily Research-Map Digest**: summarizes new outputs across active research tracks in a project's Research Map once per day—and stays quiet if nothing changed.

<details>
<summary>🤖 Humans can skip | Scheduled & event-driven Lineage conventions for AI agents</summary>

- **Built-in structure templates**: Society ships with **Scheduled Work** (daily schedule + manual “Run once”) and **Periodic Progress Check** templates; apply via `ApplyTemplate`, or wire `time.reached` / `file.changed` / `portal.release_published` event sources explicitly via `ApplyLineageChanges`.
- **Key policy fields**:
  - `misfire_policy`: `coalesce_latest` (default: after downtime, fire only the most recent missed tick) or `skip`;
  - `overlap_policy`: `drop` (default: skip if previous run is still active), `queue_one` (queue at most one), or `latest` (replace pending trigger).
- **Pure-script maintenance**: wire `time.reached → Effect(RunScript)` directly, store watermarks and deduplication state in Lineage shared state (`GetSharedState` / `UpdateSharedState` with CAS expected value), and emit notifications via `CreateNotification` with stable idempotency IDs.
- **Identity & diagnostics**: automated events run under the Lineage's current Leader identity—ensure a valid Leader exists and verify zero errors with `GetLineageDiagnostics`.

</details>

---

## 3. Watchboard: Attach a Visual Dashboard Right Beside Any Chat

Once you run active background Residents (like Telepus for WeChat/Telegram, a daily paper collector, or a private-network ops assistant), typing long natural-language prompts every time you want to check status, tweak config, or click “Run now” feels slow and opaque.

**Watchboard** solves this: attach a Watchboard to any Resident and a **visual control panel** appears right next to its chat window—so you can both chat with it and inspect live status, edit configs, or click action buttons directly.

### Two Practical Patterns
1. **Generic Three-Pane Console (for any script-backed background Resident)**: live status cards on the left (last run time, items processed, errors), inline config editing in the middle (keywords, intervals), and one-click “Run now” / “Check status” buttons on top.
2. **Dedicated Custom Watchboard Applications**:
   - **Telepus Channel Console**: brings Telegram contact mapping, WeChat ClawBot QR binding, and notification switches straight into Telepus's Watchboard for self-service setup;
   - **Private Network Device Console (WireGuard Private Access)**: if you control access via VPS + WireGuard, give your network-ops Resident a device-management Watchboard—a read-only script displays registered devices and online state, while **adding or revoking a teammate's device sends a structured request into Chat for the ops Resident to verify and apply over SSH**. WireGuard private keys never touch Portal.

### Want to Add a Watchboard to Your Own Background Resident?
Tell that Resident—or your **`Ask Me Anything`** or **`Portal 开发`**—directly: “Use the shared skill `create-resident-watchboard` to add a Watchboard for `<target_resident_id>` so I can view its run status, edit its config, and click a Run Now button.”

> *Candid note*: That shared skill hasn't been iterated on much yet, so the auto-generated Watchboard may feel a bit rough—plan on vibe-coding a quick pass to polish it to your liking.

<details>
<summary>🤖 Humans can skip | Watchboard directory layout & registration contract for AI agents</summary>

- Watchboard files live under `watchboard/` inside the target Resident's own Workspace:
  ```text
  watchboard/
  ├── README.md          # Directory guide
  ├── watchboard.yaml    # Display manifest (title, description, layout)
  ├── agent.yaml         # Script manifest (entrypoint, configs, status_path, allowed commands)
  ├── config/config.yaml # Config editable directly in the panel
  ├── src/main.py        # Deterministic entry script
  └── state/status.json  # Latest status projection written by the script
  ```
- Installation is represented in the owning Lineage by a panel marker event source plus a manual event source + `RunScript` Effect for each allowlisted command; Portal only executes commands explicitly declared in `agent.yaml`.
- For dedicated custom UIs, register a custom app via the `watchboards/` backend hook and frontend `PortalWatchboardApplications.register` (e.g. `telepus-channels`, `wireguard-device-manager`).

</details>

---

**Your background automation is running smoothly!**  
Next, see how TFI Portal **fixes its own bugs, grows tailored workspaces for any team, and compounds multi-agent research into durable assets** 👉 **[4C. Everyday Collaboration (Part 3): Self-Evolution, Projections & Deep Multi-Agent Collaboration](04c-self-evolution-and-multi-agent.md)**!
