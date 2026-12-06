# 6. Frequently Asked Questions (FAQ)

Quick answers to the 8 most common issues new teams run into during setup and daily operation. Command-line and HATG diagnostic steps are tucked inside `🤖` collapsible blocks—copy and hand them straight to your AI agent or the built-in `Portal 开发` team.

---

## Q1: I sent a message to AMA or a Resident and it hasn't replied—what should I check?

**Check 3 things first**:
1. Open **Portal Management → AI Backend**: confirm the account passed **Test & Finish**, and that the target Resident is authorized to use that account.
2. Check **AI Activity & Accounts** on Home: did the assigned account hit its **Close threshold** near zero quota, or did a subscription login expire?
3. Look below the chat input: are earlier messages still queued ahead of yours, or is a service restart banner showing?

<details>
<summary>🤖 Humans can skip | No-reply diagnostic checklist for AI agents</summary>

1. Call `GetPortalStatus` to confirm Web / SocietyService / ExecutionService / ExecutionWorker and the target Provider service are healthy.
2. Call `GetResidentSettings` to inspect the Resident's selected account, then verify via `ListProviderAccounts` that the account is enabled, accessible to the target, and (for subscriptions) logged in.
3. Call `ListResidentStates(resident_ids=[<target_id>])` to inspect `work_state`, `queued_count`, `intake_state`, and `execution_gate.reason`.
4. To inspect where a specific input is waiting, call `GetInputState` for queue position and stage diagnostics.

</details>

## Q2: Why does my subscription AI account keep losing its login?

**Most common cause**: copying your local terminal CLI's credential directory into a second folder for Portal! Copying splits the refresh token across two copies—the instant one side refreshes, the other copy's token is invalidated.  
**Fix**: delete the duplicate folder and point `account_dir` in Portal Management directly to the original CLI directory so both share it peacefully. If a session expires, click “Re-login” from Home or Management to refresh without restarting other running chats.

## Q3: We're behind a corporate proxy, or a local self-hosted model keeps failing—how do we debug it?

- **Case 1 (Cloud models unreachable)**: configure your proxy in **Portal Management → Network Settings**. Saving applies immediately to newly started services; already-running services need a restart to load the new proxy.
- **Case 2 (Local/LAN model fails instead)**: the outbound proxy is likely intercepting LAN traffic! Add your local model server's IP or hostname to **`NO_PROXY`** under Network Settings.
- **Case 3 (Third-party OpenAI-compatible endpoint errors)**: not every “OpenAI-compatible” API supports `/responses` or Anthropic Messages—open the model API's Advanced Settings, click **Detect API Protocols**, and trust the live probe result.

## Q4: Residents can run host commands by default—could one accidentally delete important server files?

This is an essential safety boundary, protected by three layers:
1. **OS-level isolation**: always run Portal under a **dedicated regular non-root Linux user** that only has access to Portal's own data directories and intended collaboration folders—host admin files and unrelated data remain unreachable.
2. **Per-Resident permission presets**: for read-only research Residents that don't need to edit files, tighten **Permissions** in their chat settings to a restricted/read-only preset.
3. **PAR permissions & temporary credentials**: with the permission system enabled, Residents inside Portal can only touch resources explicitly granted to them and never silently inherit the asking user's admin rights; when a Resident needs more, it asks the direct sender of its current input through RequestPermission. If that cannot be granted automatically, a holder of the permission approves it through a question card.

## Q5: If I switch a busy Resident to a stronger model or another account mid-conversation, will it lose memory?

**No!** Changing model, reasoning effort, or account in the Resident's settings waits cleanly for the current step to wrap up, preserves queued messages, and keeps conversation context intact across the switch (you can also turn on **Auto-switch when current account quota runs out** so quota limits trigger seamless failover automatically).

## Q6: How do we stop interns or guests from accidentally modifying other people's core projects?

Enable the **Permission System** toggle under **Portal Management → Execution Settings**, and set the intern's user category to **Intern** under **Users**:
- Interns can read shared material and manage projects they create themselves, but **cannot edit other people's projects**;
- To grant access to a specific project, add one entry `(user, @contributor, project)` under **Permission Entries**;
- Accidentally misconfigured a scheme and locked out admins? Don't worry—Portal Admins always retain fallback permission to switch back to the default scheme or temporarily disable enforcement.

## Q7: What comes bundled in the open-source release vs. what do we configure ourselves?

- **Bundled out of the box**: full core services and installer, built-in teams including **`Portal 开发`** (self-evolution dev team), **`投影工坊`**, **`Telepus`**, **`WALL`**, **`Portal System`** (including Pulse), and **`Device Lineage`**, plus the public **Cellular Automata Research** demo project (demonstration only; its AI-generated experiments have no academic value).
- **Configured by your team**: your AI accounts/API credentials, team user accounts, LAN/mesh/public ingress and outbound proxy, custom Daily News editions, and any on-demand add-ons (LibreOffice, FFmpeg, LaTeX, GPU servers, etc.).

## Q8: How do we upgrade code, relocate the instance directory, or repair frozen team entries on older release instances?

Hand the collapsible block below straight to your host ops agent or **`Portal 开发`**:

<details>
<summary>🤖 Humans can skip | Code update, instance relocation, and legacy event-repair commands for AI agents</summary>

### 1. Update Code (Preserves All Data; Database Migrates Automatically)
```bash
python3 code/scripts/install_tfi_release update-code --instance <instance_name>
```

### 2. Relocate Instance Root on the Same Filesystem
```bash
python3 code/scripts/install_tfi_release stop     --instance <instance_name>
python3 code/scripts/install_tfi_release relocate --instance <instance_name> --target <new_canonical_abs_path>
python3 code/scripts/install_tfi_release start    --instance <instance_name>
```

### 3. Repair Ordinary Team Entrypoints Stuck in Legacy Release-Frozen State
If an instance created from an older release bundle gets stuck on “Selecting member” without waking its Router, update code first, back up the database, then run one repair against the original seed manifest:
```bash
python3 code/scripts/install_tfi_release stop --instance <instance_name>
python3 code/scripts/install_tfi_release repair-lineage-events --instance <instance_name> \
  --seed-manifest instance/example_instance/seed/manifest.json
python3 code/scripts/install_tfi_release start --instance <instance_name>
```
This only unfreezes ordinary non-scheduled event sources still in the empty frozen checkpoint; accounts, conversations, and scheduled/manual pauses remain untouched.

</details>

---

Run into a new issue or discovered a great collaboration pattern? Open an Issue or PR to share with the community—or just tell your built-in **`Portal 开发`** team to improve it!
