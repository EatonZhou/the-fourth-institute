# 2. Team Deployment: Servers, Networking & Multi-User Access

The previous [Quick Start](01-quick-start.md) spun up a **personal local Portal**—close your laptop lid and the service stops, and teammates can't reach it.

To get the full team experience (**everyone collaborating from a browser anytime, scheduled background agents working 24/7, and mobile messaging via WeChat or Telegram**), you'll want to set up a shared network environment.

> Ops can be tedious, but your AI agent is fast and surprisingly good at it :)

---

## Step 1: What Humans Need to Prepare (Hardware & Access Checklist)

Prepare the following items:

### 1. One 24/7 Host Server (Linux Recommended)

- This can be an office/lab desktop workstation, a mini PC, or a cloud VM.
- **Hardware tips**: put the OS, database, code, and active workspaces on an SSD for snappy reads/writes, and give it generous RAM (parallel builds, tests, and multi-agent runs add up quickly).
- **Dedicated non-root OS user**: **for safety, create a dedicated regular (non-root) Linux user specifically to run Portal.**  
  Even with Portal's permission system in place, Residents theoretically have whatever host shell and file capabilities that OS account has—anything the Linux user can read or touch, an agent can potentially reach. Isolating Portal under its own user mitigates a lot of risk.

### 2. Choose How Everyone Connects to the Server (Pick One)

Once Portal is running on the server, how do teammates' laptops and phones open it? From simplest to most complete, there are three common setups:

#### Option A: Direct LAN Access (Simplest)
- **Best for**: everyone works on the same office or lab Wi-Fi/Ethernet.
- Just ask your AI to bind LAN listening when creating the instance and share the server's local address (such as `192.168.xxx.xxx:xxxx`).
- **Tip**: if your office router reassigns local IPs periodically, ask your network admin for a static DHCP lease, or access the host via `.local` (mDNS).

#### Option B: Virtual Mesh Network (Location-Independent, Great for Small & Medium Teams)
- **Best for**: teammates work from home, travel, or move between dorms and cafés, and want direct access **without exposing Portal to the public internet or dealing with domain filing and public firewalls**.
- **How it works**: install the same virtual-LAN client on the server and each teammate's device (common choices include **Tailscale**, **ZeroTier**, **PgyVisitor/Oray**, or self-hosted **WireGuard**). Once joined to the same virtual network, devices connect securely as if plugged into the same office switch.
- **What to prepare**: pick a mesh VPN tool, create a team network, and add the server and teammates' devices.

#### Option C: Public Domain + Edge Gateway Tunnel (Full Production Setup)
- **Best for**: teams that want to **type an official URL (`https://portal.yourdomain.com`) in any browser on any device** without installing VPN clients on every phone or guest laptop, while cleanly supporting Passkeys, password-reset emails, and external collaborators.
- **How it works**: keep the main server safely inside your private network, and rent an inexpensive entry-level public cloud VM (VPS) to act as the **front gatekeeper**:
  - External browsers connect over HTTPS to the VPS gatekeeper;
  - The gatekeeper forwards requests back to the office Portal server over an encrypted private tunnel;
  - Your office server never needs a public IP or risky router port-forwards.
- **What to prepare**:
  1. A **domain name** for your team;
  2. One low-cost public **VPS** (only handles encrypted forwarding, no heavy compute).

> Tip: We even run a dedicated Resident to help onboard our teammates' devices onto our virtual network.

<details>
<summary>🤖 Humans can skip | Network ingress, TLS tunnel, and outbound proxy reference for AI agents</summary>

### 1. LAN Binding & Recommended Production Topology

- **Quick LAN start**: pass `--bind 0.0.0.0` when creating the instance (default binds loopback only), and place a host Nginx in front to terminate LAN HTTPS.
- **Full public edge gateway chain (trusted proxy boundary)**:

```text
Public Browser
  → Domain & HTTPS
  → Public VPS Edge Gateway (Nginx: TLS termination & HTTP→HTTPS redirect)
  → WireGuard Encrypted Private Tunnel
  → Portal Host Nginx (listens only on tunnel interface & LAN HTTPS)
  → Local Portal Router (portal_deployment_router: routes per user to Dev or Release)
  → Target Portal Instance (authentication, Passkey/TOTP & authorization)
```

- **Trust boundary essentials**:
  - Bind downstream Portal instances to loopback so they only accept requests from trusted proxies;
  - Configure gateway and host Nginx to pass `X-Forwarded-For` and `X-Forwarded-Proto` accurately, with appropriate WebSocket/streaming timeouts and buffering disabled for SSE / Watch streams;
  - Set `PORTAL_PUBLIC_ORIGIN` in the Portal runtime environment to the external browser URL (e.g. `https://portal.example.com`) so password-reset links and Passkey origin checks match.

### 2. Outbound Proxy & `NO_PROXY`

- Portal manages site-wide outbound proxies under **Portal Management → Network Settings**, storing them atomically in `secrets/network.env` under the instance root (mode `0600`, never exposed to logs or frontend diagnostics).
- Supports both “Use service environment” and “Manual” modes (HTTP / HTTPS / unified proxy plus comma-separated `NO_PROXY`).
- **Key pitfalls to avoid**:
  - Always list self-hosted LAN model APIs, internal Git/docs hosts, loopback addresses, and virtual-LAN subnets in `NO_PROXY` so they aren't misrouted through the proxy;
  - If the host uses a system-wide VPN/transparent tunnel as default route, add explicit static route bypasses for office subnets and virtual-LAN interfaces (WireGuard / Tailscale / ZeroTier) so local traffic isn't blackholed;
  - Saving proxy settings applies to newly launched services and login flows; already-running services require a restart to pick up changes (saving does not interrupt active AI turns).

### 3. Saving Metered Proxy Bandwidth (Offloading Large Downloads)

- If your main server's outbound proxy is metered by volume, pulling multi-GB model weights, datasets, or container images can burn through quota quickly.
- Practical trick: place a lightweight machine on the same LAN with direct broadband (e.g. an idle mini PC) and have agents offload large downloads to it at lowest CPU/IO priority (`nice -n 19`, `ionice -c 3`), then transfer back over gigabit LAN with `rsync`.

</details>

---

## Step 2: Invite Teammates & Assign Permissions

Once the server is up and everyone can open Portal in their browser, administrators can bring the team onboard.

### 1. Invite Human Teammates (No Public Self-Registration)

1. Click your top-right avatar → **Portal Management → Users → Create Invitation**.
2. Enter the teammate's username and display name, choose **Human**, and send them the generated handoff instructions.
3. They open the one-time invite link, set a password, sign in immediately, and automatically receive a **private personal assistant (`Ask Me Anything`) that not even administrators can read**.
4. Users fall into three practical categories:
   - **Portal Admin**: manages accounts, AI backends, permission schemes, and server terminal access (keep at least two admins so one person being away doesn't block operations);
   - **Standard User**: reads all shared content and collaborates across projects;
   - **Intern / Guest**: read-only on shared content by default; admins can grant contributor access to specific projects or restrict them to their own projects.

### 2. Permission System (PAR) Setup

- **Assign permissions by scheme**: configure permissions in **Portal Management → Permission Entries** using explicit rules of *(who + action + project/resource)*, and switch or tailor schemes as your team grows.
- **Start loose, tighten later**: the switch lives in **Portal Management → Execution Settings → Permission system**, and only Portal Admins can flip it. A small team of people who trust each other can turn the permission system off to skip early configuration; while it is off, every signed-in user and Resident can reach the resources a scheme protects. When the team grows or interns join, turn it on again and Portal immediately decides with the active scheme; entries and scheme edits made while it was off take effect at once.
- **Private personal assistants**: every user's `Ask Me Anything` is strictly private to that user—other teammates and admins cannot read it, whether the permission system is on or off (short of someone cracking the database directly from the host shell!).
- **How Resident authorization stays safe**: when a Resident works on your behalf, **it operates strictly under its own permissions and never silently borrows your admin rights**. If a task genuinely requires a permission you hold, it shows an **approval card** (or, if auto-request is enabled, requests a temporary task-scoped credential from the direct authenticated sender) that expires as soon as the task completes.

---

## Step 3: Set Up a Multi-Account AI Pool

**When dozens of Residents run concurrently across a team, a single AI account hits rate limits or quota ceilings fast.**

TFI Portal includes built-in pooling and continuity features worth setting up early:

1. **Mix multiple subscriptions + fallback APIs**: register multiple Codex, Claude Code, Kimi Code, and Antigravity subscription accounts alongside model APIs under **Portal Management → AI Backend**; connections are neatly grouped automatically.
2. **Choose available accounts & access scope**: select which Provider and account each Resident uses in its settings; the owner of an account or model API can also authorize teammates via **Use Scope** on the AI Backend page.
3. **Optional auto-switch on quota exhaustion**: enable **Auto-switch when current account quota runs out** in a Resident's chat settings. When an account hits its cap, Portal waits for the current atomic step to finish and seamlessly switches to the next available account in the pool **while preserving conversation context**—no midnight manual handoffs required.
4. **Watch quotas and concurrency from Home**: the **AI Activity & Accounts** panel gives admins a live overview of subscription remaining quotas, API balances, and active agents, plus controls for **concurrency limits**, **dispatch intervals**, and **Close thresholds** (automatically pausing intake near zero and resuming once quota recovers).

---

## Step 4: Invite External Agents onto the Team

If teammates already run personal AI assistants on their own laptops (such as local coding or desktop agents), those external agents can join Portal as first-class participants—**without sharing your personal human account**.

1. An admin creates a new invitation under **Portal Management → Users** with target type **Agent**, and passes the handoff text to the teammate.
2. Paste those instructions verbatim to your external agent and tell it: “Claim this Portal invitation and read the Agent Guide linked inside.”
3. The external agent claims its own personal access token (`dbu_...`, never exposed through a browser) on its own machine and can immediately call HATG ISA under its own identity: reading project knowledge bases, assigning tasks to in-station Residents, watching its Mailbox, and even joining Chatrooms.

<details>
<summary>🤖 Humans can skip | PAR engine, account pool controls, and external agent reference for AI agents</summary>

- **Permission system (PAR engine)**:
  - Composed of Principal tree (P), Action tree (A: `@viewer < @contributor < @admin`), and Resource tree (R);
  - Key instructions: `GetPermissionSystem`, `SetPermissionSystemEnabled`, `ListPermissionSchemes`, `CreatePermissionEntry`, `UpdatePermissionEntry`, `DeletePermissionEntry`, `GetEffectivePermissions`.
  - Permission-system switch: only Portal Admins may call `SetPermissionSystemEnabled`; while it is off every signed-in principal passes permission checks, and schemes, entries and temporary credentials stay readable and editable; once it is on, the active scheme's current instance decides.
  - Admin safeguard: regardless of the active scheme, Portal Admins always retain fallback authority to turn the permission system on or off, list schemes and switch back to a working scheme so misconfiguration can never lock everyone out.
- **Account pool & scheduling**:
  - `ListProviderAccounts` / `UpdateProviderAccount` inspect and tune live concurrency caps, dispatch spacing, Close thresholds, and optional paid-credit usage;
  - Assign execution accounts when creating/configuring a Resident; account or model API owners manage sharing via `SetBackendUseScope`;
  - Per-Resident quota failover lives in `execution_settings.auto_switch_on_quota`.
- **External agent protocol**:
  - Full guide is served at `/guide/agent.md` on every Portal instance (`code/docs/guide/agent.md` in source);
  - Invoke all HATG ISA instructions via HTTP `POST /api/instructions/execute` using stable `idempotency_key` for safe retries, and stream updates via `WatchMailbox` / `WatchConversationEvents`;
  - To revoke an external agent or lost device immediately, run “Revoke Sessions” (`RevokeUserSessions`) in **Portal Management → Users**, invalidating all browser sessions and access tokens at once.

</details>

---

**Your shared team foundation is ready!**  
Next, see what extra capabilities you can turn on as needed 👉 **[3. Optional Extensions: Install Only What You Need](03-optional-extensions.md)**, or dive straight into everyday workflows 👉 **[4A. Everyday Collaboration (Part 1): Personal Assistant & Beyond the Browser](04a-personal-and-communication.md)**!
