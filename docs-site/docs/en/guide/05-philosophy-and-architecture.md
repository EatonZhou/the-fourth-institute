# 5. Philosophy & System Architecture: Why Is It Designed This Way?

This chapter explains **why TFI Portal looks and works the way it does**.

---

## 1. Five Core Design Philosophies

### 1. AI Society Is All We Need: From Single Agents to an Evolving Research Society
Even without the massive compute budgets required to pre-train frontier models, **how you organize existing agents is itself a path to a qualitative leap**.

Hand a long-term, open-ended research problem to a single isolated chat window and its context overflows quickly while ideas converge too early. TFI Portal builds an **Agent Society** instead:
- **Multiple problem centers & independent lines of inquiry**: members branch from a shared starting point via **Fork**, each exploring distinct hypotheses and evidence rather than echoing one consensus from the start;
- **Selective cross-pollination & recombination**: a sharp question discovered on one track meets a novel method invented on another, unlocking solutions neither track would find alone;
- **Co-evolution of organization and knowledge**: research progress not only creates new knowledge, it reshapes roles, spawns new specialists, and recursively wraps tightly knit teams into **Families** behind a unified interface.

### 2. Meta of Meta: Moving Human Leverage Steadily Upward
Human time and attention are the scarcest resources. Automation in TFI Portal isn't about turning people into full-time prompt babysitters—it's about **lifting human oversight one level higher at every step**:

```text
Doing the work yourself
  → Prompting a single task
    → Distilling experience into a Skill (how to do the work)
      → Writing a "Skill for creating Skills" (how to form methods)
        → Packaging templates, Function Blocks & self-evolution rules (evolution of evolution)
```

One high-level judgment can steer dozens or hundreds of downstream tasks. At the same time, we stay vigilant about one risk: **the farther human oversight moves up, the easier subtle drift gets amplified** (for instance, a system getting very good at convincing itself it's right while actual outputs drift from intent). That's why Portal preserves hard human controls everywhere: **inspect real artifacts anytime, jump into any conversation, and pause or narrow automation with one click**.

### 3. A Shared Surface for Humans & AI (HATG ISA): “Use Like Human, Evolve as AI”
Many platforms paint a pretty UI for humans while bolting on a stripped-down API for agents—so humans and agents never truly work in the same world.

Inspired by hardware instruction set architectures, TFI Portal defines **HATG ISA (Human-Agent Trajectory Graph Instruction Set Architecture)**:
- **Humans and AI speak the same language**: clicking a button in the browser, calling a tool as an agent, and firing a Lineage event source all execute the exact same named instructions (`DeliverMessage`, `ForkResident`, `ApplyLineageChanges`, etc.). Humans can inspect or take over anything an agent did, and agents can seamlessly pick up human work—even running **TAU** acceptance walks through the real UI.
- **Same primitives for doing work and reshaping the team**: within granted permissions, agents use the same instruction set both to read data/execute tasks and to add members or rewire graphs (**Lineage self-rewriting**).
- **Roles emerge from composition, not hardcoded classes**: there is only one kind of Resident; whether one acts as reviewer, scheduled monitor, or coordinator comes purely from its graph wires, loops, and templates.

### 4. Stable Semantic Kernel + Personalized Frontend Projections
Every team works differently—building software, surveying papers, running chip simulations, operating lab hardware. No single rigid web layout fits everyone.

TFI Portal splits cleanly into two layers:
- **A stable semantic kernel underneath**: object identities, permissions, conversation trajectories, resource versions, and execution states follow strict, unchanging invariants;
- **Flexible personalized projections on top**: the exact same underlying team state can project into an architecture map + WALL board for software engineering, an interactive animation + parameter lab for scientific exploration, or WeChat and Chatroom threads for daily collaboration. Interfaces grow with the task while the source of truth stays consistent.

### 5. Build as You Use
TFI Portal itself is continuously built and iterated on by its own built-in agent development team. We believe the best tools aren't handed down finished from behind closed doors—they are **raised and co-evolved by users and their AI teams through everyday use**.

---

## 2. Core Object Overview

```mermaid
flowchart TD
    U["User (Human Member / External Agent)"]
    P["Project (Long-Term Scope & Asset Boundary)"]
    KB["Project Knowledge Base (Design / Plan / Insight / Thinking...)"]
    RES["Unified Resource Pool (Paper / Repo / Article / Experiment / Device / Report)"]
    L["Lineage (Team & HATG Collaboration Graph)"]
    F["Family (Shared Entry + Router + Steward)"]
    R["Resident (Long-Lived AI Member)"]
    WS["Own Workspace & Bound Workspaces"]
    MB["Mailbox (Queued Inputs / User Message List)"]
    EB["Provider Execution Pool (Codex / Claude / Kimi / DSH / OpenCode / Antigravity / API)"]

    U -->|"Chat / Approve / Edit Graph"| L
    U -->|"Private Personal Entry"| AMA["Ask Me Anything & Personal Family"]
    P --> KB
    P --> RES
    P --> L
    L --> F
    L --> R
    F --> R
    R --> WS
    R --> MB
    R -->|"Hot-Swappable Model Sessions"| EB
```

> **The single most important mental model**: in TFI Portal, **a Resident's identity is permanent, while the underlying model session is just a swappable “battery.”** Even if you swap Providers, switch accounts, or restart a model session, that Resident's ID, workspace, team wires, and full history remain completely intact.

---

## 3. System Runtime Architecture at a Glance

To handle multi-user, multi-agent concurrency reliably while remaining easy for any team to install and maintain, Portal follows three engineering principles:

1. **Clear separation of core services**: web ingress, resource & permission control, team orchestration, and AI execution scheduling each run as clean, decoupled owners;
2. **Complete separation of code and data**: source code and dependencies live in one tree, while your database, knowledge base, uploads, and secrets live in an isolated instance root—upgrading code never touches team assets;
3. **Optional Dev / Release dual worktrees** (for teams customizing Portal): everyone uses stable Release day to day while developers and dev agents iterate in Dev on the same shared foundation, fast-publishing verified files to Release in seconds without disruption.

<details>
<summary>🤖 Humans can skip | System components & protocol boundaries for AI agents and developers</summary>

### 1. Core Runtime Components

| Component | Responsibility |
| --- | --- |
| **PostgreSQL 16** | Authoritative store for virtually all business and runtime state (users, PAR permissions, Lineage definitions/runtime, conversation trajectories, execution queues, resource indexes—isolated by domain schema) |
| **NATS** | Real-time inter-service change bus driving live browser updates and streaming watches |
| **Portal Web** | Browser UI, HTTP / HATG instruction ingress (`/api/instructions/execute`), authentication, and static frontend assets |
| **ResourceService** | Unified Resource ID (`<type>_<12-hex>`) resolution, type registry, content I/O, PAR authorization, and knowledge version auditing |
| **SocietyService** | Core orchestration for Lineages, Residents, Families, HATG event sources/wires/Effects, Blackboards, schedules, and templates |
| **ExecutionService & Worker** | Capacity partitioning, fair admission, multi-account quota observation, rolling handoff (Worker Generations), and unified execution scheduling |
| **Portal Router** | Front-door host router forwarding each user to their chosen Dev or Release instance |
| **Provider Runtimes** | Installed beside code in `dependencies/providers/`, hosting Codex App Server, Claude Code, Kimi Code, DSH, OpenCode, Antigravity, and direct API adapters |

### 2. Decoupled Code Tree vs. Instance Root

```text
code_tree/
├── code/              # Source code, core_skills/, scripts/
├── instance/          # Example instance seed (imported only on new instance creation)
└── dependencies/      # Fingerprint-isolated Python venv, PostgreSQL, NATS, Node.js, Providers

instance_root (default ~/.local/share/tfi/instances/<name>)/
├── instance.json      # Instance manifest: identity, ports, service prefix, area paths, host tools
├── site.json          # Non-secret site config (site title, Daily News editions, feature bindings)
├── secrets/           # DB credentials, signing keys, API key files, network.env (mode 0600)
├── database/          # Dedicated PostgreSQL cluster for this instance
├── data/<area>/       # projects / lineages / skills / papers / uploads / features / provider-state
└── cache/ runtime/    # Rebuildable runtime state and caches (excluded from backups)
```

### 3. Architectural Conventions
- **Object-oriented HATG ISA**: “execute on receipt + optional `expected_version` optimistic locking + stable `idempotency_key` idempotent retries”;
- **Zero legacy debt**: active specifications are the single source of truth; schema changes run via one-shot maintenance migrations rather than lingering compatibility branches;
- **Enforced layer boundaries**: automated architecture tests guard import direction across layers, and `SPEC.md` at the repository root indexes every active design spec.

</details>

---

Final chapter 👉 **[6. Frequently Asked Questions (FAQ)](06-faq.md)**!
