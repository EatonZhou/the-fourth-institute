# TFI Portal Deployment & Playbook Wiki

> Beyond being “just another chat box,” TFI Portal (The Fourth Institute Portal) is a **shared workspace where humans and long-lived AI agents collaborate continuously in the same project space, divide work, accumulate knowledge, and even evolve the software itself**.

If you and your team just cloned the repository and found yourselves wondering—“Which machine should I run this on first?” “Besides installing Portal, how should we wire up networking and AI accounts so it works as smoothly as yours?” “Beyond chatting, what can it actually do?”—this Wiki is written for you.

---

## The Easiest Way to Read This Wiki

This Wiki uses a **human-and-agent dual-track** layout—take full advantage of this shortcut:

- **Skim the main text directly**
  - Written at a high level to explain *why something matters, what it can do, the minimum a human needs to prepare (such as a machine or an account), and how it works day to day*. **Even if you have zero ops experience, you can read straight through effortlessly.**
- **Collapsible blocks marked with 🤖 are written for your AI**
  - Every concrete command, config path, and deployment detail is tucked inside a collapsible block. Don't grind through them manually—**whenever something feels unfamiliar, just copy the block or paste the page link to your local AI agent (or, once Portal is running, to the built-in `Portal 开发` / `Ask Me Anything`) and let it handle the work.**

> By the way: TFI Portal's entire codebase was written collaboratively by AI agent teams, and the release ships with its own built-in development and maintenance team. When you hit deployment or customization work, **let AI take the lead while humans stay focused on meta-level design and decisions.**

---

## Recommended Reading Path (Jump to Your Stage)

### Stage 1: Get a Minimal Loop Running on One Machine
1. **[Quick Start: Get Your Local Portal Running](01-quick-start.md)**  
   Prepare one host machine and one AI account to spin up your own local Portal, register your first AI backend, and say hello to your personal assistant `Ask Me Anything`.

### Stage 2: Upgrade to a Shared Team Station & Unlock Add-ons on Demand
2. **[Team Deployment: Servers, Networking & Multi-User Access](02-team-deployment.md)**  
   Evolve from a local personal setup into a 24/7 shared team base: server preparation, three access topologies (LAN / mesh VPN / public domain + VPS tunnel), outbound proxies, inviting teammates, permissions, multi-account pools, and welcoming external agents.
3. **[Optional Extensions: Install Only What You Need](03-optional-extensions.md)**  
   Separate what comes bundled from what you install on demand: PPT preview, narrated report videos, LaTeX paper compilation, offline voice transcription, multi-host GPU & Colab compute, SMTP password reset, and scheduled backups—including which Resident to ask when you want one set up.

### Stage 3: Build & Iterate Freely
4. **Everyday Collaboration Practices**:
   - **[Everyday Collaboration (Part 1): Personal Assistant & Beyond the Browser](04a-personal-and-communication.md)** — Personal AMA Family, `Which Resident` discovery, voice memos to knowledge base, **Telepus WeChat/Telegram mobile assistant**, **multi-user Chatroom**, Notice Board, and **Portal Pulse**.
   - **[Everyday Collaboration (Part 2): Daily Briefings & Background Patrols](04b-automation-and-daily-news.md)** — **Multi-edition Daily News**, scheduled & event-driven automation (paper collection, knowledge-base audits, capacity alerts, research-map digests), and **Watchboard visual consoles**.
   - **[Everyday Collaboration (Part 3): Self-Evolution, Projections & Deep Multi-Agent Collaboration](04c-self-evolution-and-multi-agent.md)** — The built-in **`Portal 开发`** software team, Projection Workshop, reusable templates, and the end-to-end Paper + Knowledge Base + Article + Report workflow.

### Deep Dive & Reference
5. **[Philosophy & System Architecture: Why Is It Designed This Way?](05-philosophy-and-architecture.md)**  
   Curious why Portal separates Residents, Lineages, Families, HATG ISA, and personalized projections? Read the five core design philosophies and system architecture here.
6. **[Frequently Asked Questions (FAQ)](06-faq.md)**  
   Quick answers and dual-track troubleshooting for the most common issues new teams run into.
