# 3. Optional Extensions: Install Only What You Need

Some capabilities come bundled with the TFI Portal installer, while others are optional plugins you only add when you actually need them. This page draws that boundary clearly.

> This chapter isn't mandatory—feel free to skip it and only come back when you notice a feature you want isn't enabled yet. In practice, almost anything in Portal can be solved by asking your AMA.

---

## Drawing the Line: Bundled Core vs. On-Demand Add-ons

### Already Prepared Automatically by the Installer
- **Full core runtime stack**: Python 3.12 virtual environment, PostgreSQL 16 database, NATS real-time message bus, and Node.js (with npm).
- **Ready-to-use built-in teams & demo**:
  - **`Portal 开发` (Portal Development)**: a full built-in agent team dedicated to developing, testing, and maintaining Portal itself;
  - **`投影工坊` (Projection Workshop)**: a designer team that turns any agent Lineage into a custom interactive web interface;
  - **`Telepus`**: outbound messaging team bridging WeChat and Telegram;
  - **`WALL · TFI Portal`** and **`Portal System`**: shared capability teams covering the WALL design board, Portal Pulse, and Notice Board;
  - **`Device Lineage`**, **`Knowledge Base / Article / Repo / Experiment / Skill Lineage`**, plus a playable “Cellular Automata Research” demonstration project.

### Why Aren't Peripheral Tools & Compute Integrations Forced During Install?
1. **Not every team needs them**: a pure software team may never touch LaTeX; a team that reads text/web reports doesn't need hundreds of megabytes of video encoders and CJK fonts installed on its server.
2. **Conservative security boundaries**: the TFI Portal installer strictly avoids calling system `apt`/`yum`, never asks for `root`, and never pollutes your global OS environment—leaving host-level optional tools up to you.

> **Easiest installation workflow**: whenever you want one of the extensions below, **don't manually dig through install guides**—just message **`Portal 开发`** inside Portal (or **`Device Lineage`** for remote hardware, or ask your **`Ask Me Anything`** if unsure), paste the `🤖` collapsible block from that section, and say: **“Check my host environment and install/configure this capability for me.”**

---

## 1. Document & Media Enhancements (Optional)

### 1. In-Browser PPT / PPTX Slide Preview
- **What it does**: click any `.ppt`/`.pptx` slide deck uploaded to a project or chat and flip through pages directly in Portal without downloading it to PowerPoint or Keynote.
- **When you need it**: your team frequently shares slide decks inside Portal.
- **How to enable**: ask **`Portal 开发`** (or your host agent) to install **LibreOffice** and wire up slide preview.

<details>
<summary>🤖 Humans can skip | LibreOffice preview configuration for AI agents</summary>

- PPT/PPTX preview relies on LibreOffice on the host (on Linux install the `libreoffice` package; on macOS install `LibreOffice.app` in `/Applications` or the service user's `~/Applications`).
- If the binary is outside the service's default `PATH`, set `PORTAL_LIBREOFFICE` in the Portal service environment to point directly to the converter executable.
- Verification: upload a test `.pptx` file and confirm it renders cleanly inside Preview.

</details>

### 2. Narrated Animated Videos for Home Reports
- **What it does**: in addition to interactive web report pages, Portal can compile report storyboards and narration tracks into MP4 videos so teammates can catch up asynchronously like watching short briefings.
- **When you need it**: you want animated video briefings for internal or external presentations. **If you only read text and interactive web reports, skip this completely!**
- **How to enable**: ask **`Portal 开发`** to configure **FFmpeg** and CJK fonts for Home Report videos.

<details>
<summary>🤖 Humans can skip | Home Report video media dependencies for AI agents</summary>

- Video rendering requires **FFmpeg** (with `libx264` and `aac`) plus **CJK fonts** (Noto Sans CJK by default).
- Two supported approaches:
  1. Use host-installed FFmpeg and CJK fonts, optionally pointing to them via `TFI_HOME_REPORT_FFMPEG` and `TFI_HOME_REPORT_FONT`;
  2. Import a verified offline media bundle:
     ```bash
     python3 code/management_portal/features/home_report/dependencies.py \
       --code code --bundle /path/to/home-report-media.tar.gz --sha256 <delivered_sha256>
     ```
     Installs into `dependencies/native/home-report-media-v2/` without altering OS packages or restarting services.
- Verification must actually generate and verify playback of a real test video—merely having binaries present does not count as verification.

</details>

### 3. Online LaTeX Paper Editing & Compilation (Article Workspace)
- **What it does**: humans and AI co-edit LaTeX manuscripts inside Portal's Article workspace with one-click PDF compilation, side-by-side preview, and version tracking.
- **When you need it**: academic labs, research teams, or groups writing LaTeX papers and technical reports.
- **How to enable**: ask **`Portal 开发`** to install TeX and TexLab tooling for the Article workspace.

<details>
<summary>🤖 Humans can skip | Article LaTeX tooling install commands for AI agents</summary>

- Article typesetting tools belong to the code layer and install into `dependencies/article/` beside the code directory:
  ```bash
  # Install TeX and TexLab
  ./code/scripts/install_article_tooling

  # Verify readiness
  ./code/scripts/bootstrap_portal doctor article --tools-only
  ```
- If you run both Dev and Release worktrees, prepare the tooling under each code tree.

</details>

### 4. Voice-Memo Idea Transcription
Paired with phone voice recordings and the “Organize recording into knowledge-base entry” prompt template, a local Whisper runtime transcribes audio offline directly into structured project knowledge entries. Ask your **Ask Me Anything** whenever you want to set it up.

<details>
<summary>🤖 Humans can skip | Local Whisper setup notes for AI agents</summary>

- **Local offline transcription**: pre-cache `faster-whisper` (e.g. `large-v3`) on the host and pin compatible `faster-whisper` and `av` versions via `uv`; teams can directly reuse the “Organize recording into knowledge-base entry” prompt template in Society.

</details>

---

## 2. Team Compute & Bulk Storage

### 5. Multi-Host GPU Servers & Remote Host Management (Device SSH)
- **What it does**:
  - **Live GPU dashboard on Home**: open **GPU / Disk Resources** on Home to see every GPU across every team server—free vs. busy, VRAM utilization, temperature, power draw, and whose job is using each card.
  - **Agents run remote experiments without ever seeing your credentials**: register servers as Devices and Portal manages SSH credentials centrally in locked-down secret storage. When a Resident runs `ssh` or `rsync` to train models or sync code, Portal performs silent authorization automatically—**agents can use the machine without touching plaintext passwords or private keys**, and admins can revoke access per device anytime.
- **When you need it**: you have one or more GPU servers, test boxes, or robot control machines and are tired of asking in group chat “who's using GPU 2?”.
- **How to enable**: gather the server's SSH details and tell **`Device Lineage`** (or **`Portal 开发`**): “Register this GPU server and its GPUs as Devices and test SSH connectivity.”

### 6. Elastic Cloud Compute (Google Colab + Google Drive)
- **What it does**: no local GPUs? Register Google Colab (on-demand compute units) and Google Drive (persistent storage) as shared cloud Devices to check balances, start/stop named sessions, connect via web terminal, and let agents sync datasets/weights with `rclone`.
- **When you need it**: lightweight research teams or burst cloud GPU experiments.
- **How to enable**: ask **`Device Lineage`** or **`Portal 开发`** to configure `google-colab-cli` and `rclone`.

### 7. Multi-TB HDD / NAS Tiered Storage & Disk Alerts
- **What it does**: experiments quickly generate hundreds of gigabytes of datasets, videos, and checkpoints that can fill up your system SSD and stall PostgreSQL. Portal lets you register bulk HDDs or NAS roots as dedicated storage pools and link large files cleanly from project Workspaces via relative symlinks—**hot data on SSD, cold data and weights on bulk disks**—while Home monitors disk usage and alerts you before disks fill up.
- **When you need it**: your host server has a secondary bulk drive or mounted team NAS.
- **How to enable**: mount the drive on your Linux host, then ask **`Portal 开发`** to register `disk_resources` in the instance manifest and enable disk monitoring.

### 8. LAN Shared Model Relay (LAN AI Socket Relay, Advanced)
- **What it does**: edge hardware, lab test scripts, or other machines on your LAN often need LLM calls, yet scattering API keys across every machine is unsafe and painful to rotate. Enabling AI Socket Relay lets allowlisted LAN hosts call Portal's centrally managed model pool over a lightweight socket **with zero API keys stored on client devices**.
- **When you need it**: LAN edge hardware, automated test rigs, or internal utilities need keyless model access.
- **How to enable**: ask **`Portal 开发`** to configure the IP allowlist and relay bindings.

<details>
<summary>🤖 Humans can skip | Device SSH, cloud devices, bulk disks, and Relay technical boundaries for AI agents</summary>

- **Device SSH registration & security**:
  - Register each host server as a parent Device and each physical GPU as a child Device; child devices inherit the parent's SSH entry;
  - `config_path` and `identity_file` live in `access_methods.ssh` (canonical host absolute paths, excluded from instance relocation/backups); passwords are stored via `UpdateDeviceSshCredential` in `0700`/`0600` restricted paths and injected through controlled `SSH_ASKPASS`;
  - Key instructions: `CheckDeviceSsh`, `RunDeviceCommand`, `GetDeviceStatus(kind="gpu"|"disk"|"cloud"|"local_disk_capacity")`;
  - Portal prepends an `ssh` wrapper in Provider `PATH` that silently checks `@use_device` authorization via `AuthorizeSshHost` (allowed for team members by default; admins can tighten with deny entries).
- **Cloud devices (Google Colab / Drive)**:
  - Bind the two Device IDs, official CLI paths, and session names under `deployment.google_cloud_devices` in `site.json`, register `colab_cli` and `rclone` under `dependencies` in `instance.json`, and keep OAuth/SSH credentials in instance `secrets/`;
  - Start/stop sessions via the ops Lineage system script `colab_session` (`running=true|false`).
- **Bulk disk & HDD roots**:
  - Register each bulk disk under `dependencies.disk_resources` in `instance.json` with an `hdd_`-prefixed ID (e.g. `hdd_data`) and canonical absolute path; reference files via `hdd_data:<relative_path>`, and run `scripts/update_hdd_link.py` to rebuild relative symlinks if a disk moves;
  - Disk diagnostics support staged inspection of `capacity`, `transfer_targets`, `deleted_open_files`, `journal_usage`, `docker_usage`, `large_files`, and migration suggestions.
- **LAN AI Socket Relay**:
  - Register callable `(resource_id → provider + model)` mappings in `model_apis.relay_resources`, configure source IP/CIDR allowlists and `deployment.ai_relay.max_concurrent` / `max_bytes`, managed by the standalone user unit `<prefix>-ai-socket-relay.service`.

</details>

---

## 3. Long-Term Reliability Essentials

### 9. Self-Service Password Reset via Email (SMTP)
- **What it does**: teammates who forget their password click “Forgot password?” on the login page to reset via email instead of pinging an admin late at night.
- **How to enable**: prepare your team's SMTP credentials and hand them to your host ops agent or **`Portal 开发`** to add to the service environment file; once active, **Portal Management → Users** shows “Email recovery enabled.”

### 10. Scheduled Backups
- **What it does**: as projects grow, your knowledge base, papers, conversation trajectories, and Lineage graphs become priceless team assets. Portal doesn't lock you into a specific backup tool—instead it keeps data boundaries spotless so you can plug in `restic`, `borg`, or NAS snapshots effortlessly.
- **One rule to remember**: **dump the database first, then back up the data directories; skip caches and temporary runtime files.**
- **How to enable**: prepare a backup destination disk or object storage and hand the collapsible block below to your host ops agent to schedule backups.

<details>
<summary>🤖 Humans can skip | SMTP settings and standard backup/relocation checklist for AI agents</summary>

### 1. SMTP Environment Variables
Configure in the Portal service environment file:
- `PORTAL_SMTP_HOST`, `PORTAL_SMTP_PORT`, `PORTAL_SMTP_SECURITY`
- `PORTAL_SMTP_USERNAME`, `PORTAL_SMTP_PASSWORD_FILE` (prefer a mode-`0600` secret file over plaintext)
- `PORTAL_SMTP_FROM`
- Ensure `PORTAL_PUBLIC_ORIGIN` matches the external browser URL.

### 2. Standard Backup Checklist & Order
1. **Dump the instance PostgreSQL database with `pg_dump` first** (never hot-copy a live `database/` directory).
2. **Back up the following areas and manifests** (inspect exact paths under **Portal Management → Data Directories** or via `python3 code/scripts/resolve_instance_path.py`):
   - All seven instance areas: `projects`, `lineages`, `skills`, `papers`, `uploads`, `features`, `provider-state`
   - Instance-root files: `secrets/`, `instance.json`, `site.json`
3. **Do not back up**: `cache/`, `runtime/` (rebuilt automatically), or independently managed host AI subscription directories.

### 3. Same-Filesystem Instance Relocation
```bash
python3 code/scripts/install_tfi_release stop     --instance <instance_name>
python3 code/scripts/install_tfi_release relocate --instance <instance_name> --target <new_canonical_path>
python3 code/scripts/install_tfi_release start    --instance <instance_name>
```
If a Workspace was moved offline, run `python3 code/scripts/relocate_workspace_venvs.py <old_abs_path> <new_abs_path>` to repair its Python virtual environment paths.

</details>

---

**Now you know what's built in and what's optional!**  
Next, jump into **Build & Iterate Freely** to see how we use TFI Portal every day 👉 **[4A. Everyday Collaboration (Part 1): Personal Assistant & Beyond the Browser](04a-personal-and-communication.md)**!
