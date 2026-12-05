# 4A. Everyday Collaboration (Part 1): Personal Assistant & Beyond the Browser

Using Portal only as a single browser chat window like plain ChatGPT wastes most of its power—it is really an interconnected ecosystem.

This chapter introduces the **everyday collaboration practices** our team relies on most:
- A personal team of assistants — **Ask Me Anything Family**
- Staying connected from anywhere via Telegram or WeChat — **Telepus**
- Summoning specialist Residents mid-conversation in group chat — **Chatroom**
- Tracking project and team progress across the station — **Portal Pulse**

---

## 1. Personal Productivity Hub: Everyone's Private AI Assistant

### 1. Ask Me Anything (AMA) & Your Personal Lineage: A Private Brain Trust

Every user who joins Portal automatically receives a dedicated personal assistant—**Ask Me Anything (AMA)**—pinned at the top of the **Society** sidebar.

- **Strictly private—not even admins can read it**: whether the permission system is on or off, your AMA and all conversations inside your personal space belong solely to you (others can leave a message for your AMA, never read your chat history). Dump rough ideas, quick thoughts, or private notes there without hesitation.
- **From solo helper to a personal crew (Personal Lineage)**:
  - AMA is actually a Lineage right from day one, just starting with a single member. As your needs grow, add specialists—writing, scheduling, rapid literature scanning, mobile assistant—into your personal Lineage. It is Familized by default, so you keep talking to one single entry point and tasks route automatically to the right member.
- **Two common patterns**:
  1. **Cross-team “Ask them for me”**: ask AMA about another project and it pops up a **recommended candidate card** naming the specialist Resident who knows best. Reply “ask them for me” and your personal entry point forwards the confirmed question and context, tracks completion, and reports back to you.
  2. **Promote a brainstorm into a dedicated team**: stumbled on an idea worth turning into a real initiative mid-chat? Ask AMA to organize the discussion into knowledge-base entries, distill a brief with goals, decisions, context, and next steps, and spin up a new standalone Lineage team—upgrading private brainstorming straight into a team project.

### 2. Which Resident: Find the Right Specialist in One Sentence

After a few weeks, your team will have dozens or hundreds of specialist Residents across projects (papers, chip simulation, frontend, announcements…). Nobody memorizes every ID.

Click **Which Resident** (second from the top in the Society sidebar) and type casually—e.g. “Who can help me debug a port conflict?” or “Which agent handles paper BibTeX exports?”. It scans Resident summaries within your visibility permissions and recommends the best match in one click. Your AMA can do this too—use whichever fits your habit.

### 3. Capture Fleeting Ideas Anywhere: Walk-and-Talk Voice Memos → Clean Knowledge Entries

Many of your best ideas strike while walking, commuting, or wrapping up a hallway chat—far from a keyboard.

- **Our daily routine**: record a quick voice memo on your phone, drop it into Portal, open the **“Organize recording into knowledge-base entry”** template in chat or on the canvas, specify the target project and entry type (`thinking` / `idea` / `plan`), and send it to a Resident.
- It runs locally cached Whisper offline (zero external audio uploads) to transcribe your speech accurately, strips filler words, and writes a clean, self-contained knowledge-base document.

---

## 2. Beyond the Browser: Collaborate with Your Team & Agents Anywhere

### 4. Telepus: Your Mobile AI Communications Hub (WeChat + Telegram + Mobile Assistant)

Link Telegram or WeChat to your personal assistant so you can work freely and stay in touch with Portal from your phone anywhere.

#### How to Enable
1. Press `Ctrl+K` (`⌘K` on macOS) to search **Telepus**, open the **Family** entry, and use the **Watchboard panel** on the right of its chat workspace as your channel control center.
2. **Bind WeChat**: click “Bind WeChat” and scan the QR code with your WeChat app—you'll gain a **personal bot contact exclusively for you (WeChat ClawBot)**.
3. **Bind Telegram** (optional): enter your Telegram user ID in the Telegram section of the same panel to map your contact.
4. Once bound via Telepus, Portal automatically creates a **Mobile Assistant** Resident inside your AMA Lineage/Family. On the subway, at lunch, or traveling, messaging that bot on WeChat/Telegram talks directly to your Mobile Assistant.
5. Hit any snag along the way? Just ask inside Portal (literally any assistant can help).

#### Everyday Commands & Tricks
- Send `/help` for the full Telepus command list, including:
  - `/route <resident_id>` — switch to chatting directly with a specific Resident;
  - `/home` — jump right back to your personal Mobile Assistant;
  - `/where`, `/history`, `/queue`, `/stop` — check who you're talking to, browse history, inspect queued messages, or stop a runaway task immediately.
- **Handy feature: real-time WeChat alerts + “Quote to Reply”!**  
  Send `/notify` in WeChat (or flip toggles in the Telepus Watchboard) to subscribe to three instant notifications:
  1. **Chatroom `@me`**: a teammate mentioned you in a station Chatroom;
  2. **Waiting for your answer**: an agent paused on a **question card** or **permission approval card** waiting for your call (choose **instant per item** or a **30-minute digest** to avoid noise);
  3. **Lineage automation failure**: immediate heads-up if a scheduled or automated flow hits an error.

  - Got a Chatroom `@me` alert? **Long-press and quote that message in WeChat to reply directly**—your reply posts straight back into that Portal Chatroom with the original quote intact;
  - Got an agent question alert? **Quote the alert in WeChat with an option number or text**—your choice is submitted immediately so the waiting Resident resumes work right away;
  - You can also download files from Portal straight to your phone over Telepus.

<details>
<summary>🤖 Humans can skip | Telepus service components, switches, and ops reference for AI agents</summary>

- **Built-in bridge services**: Telepus lives in `management_portal/features/telepus/` and runs as three user-level services:
  - `telepus-telegram-router` (ingests Telegram messages)
  - `telepus-weixin-router` (long-polls WeChat iLink ClawBot messages and encrypted attachments)
  - `telepus-portal-refresh` (reads replies, dispatches WeChat alerts, and chunks outbound replies back to each channel)
- **Standalone WeChat enablement**: WeChat does **not** require Telegram Bot credentials. Scanning the QR code for the first time automatically registers and starts the WeChat receiver and shared reply worker for the current instance; if an existing binding's services are stopped, click “Enable messaging service” in the Telepus Watchboard.
- **Common commands**: `/home`, `/route <resident_id>`, `/where`, `/history`, `/queue`, `/stop`, `/refresh`, `/notify` (WeChat supports `/notify mention on|off`, `/notify question each|digest|off`, `/notify lineage_failure on|off`).
- **Permissions & safety**: the bridge acts strictly as the mapped Portal User via ordinary HATG instructions such as `DeliverMessage`, honoring that user's permission scheme. WeChat ClawBot handles upstream send-quota limits (`ret=-2` queues automatically and flushes when the user next sends any message) and session expiry (`-14` recovers via QR re-scan without losing queued replies).
- **Outbound network note**: if your host needs a proxy for Telegram API, configure it in **Portal Management → Network Settings**; WeChat's iLink endpoint (`ilinkai.weixin.qq.com`) typically connects directly and can be added to `NO_PROXY` if needed.

</details>

---

### 5. Chatroom: Multi-User Chat + `@resident` to Pull AI into the Thread

In conventional tools, people talk in one app and talk to AI in another—constantly taking screenshots and copying context back and forth.

In TFI Portal's **Chatroom** (left switcher in Society), participants are Users, and **anyone can type `@resident_<ID>` mid-discussion** to bring any Resident from any project straight into the conversation.

- **Classic use cases**:
  - Two teammates debate how an API contract should change—drop `@resident_xxx check whether the latest design spec conflicts with the implementation`, and the Resident investigates and replies quoting your message;
  - Once teammates converge on a direction in chat, `@` the responsible Resident right there and say “Implement what we just agreed on”—zero summarizing or copy-pasting needed.
- **Two thoughtful design choices**:
  1. **Live progress inline under the trigger message**: whether the mentioned Resident is queued, starting, or midway through a step appears collapsed directly under the message that summoned it, visible to everyone in the room.
  2. **Clear instruction boundaries**: only the message containing `@resident` is explicitly delivered to the Resident; it decides for itself whether it needs to inspect surrounding room chatter.

---

### 6. Notice Board & Portal Pulse: Cut Out Status Meetings

Opening Portal's **Home** page each morning gives you two panels to align with the team in minutes:

#### Notice Board
- A shared team plaza categorized into **Bug, Request, Portal Release News, Chat, and Other**, with **pins, featured posts, per-user unread tracking**, `@mentions`, and threaded replies.
- **Bonus pattern**: attach an auto-triage Resident (built into `Portal System`) to categorize untagged posts or organize bug/feature threads; pin major `Portal Release News` updates so everyone spots new capabilities immediately.

> *Candid note*: In practice we later noticed teammates mostly prefer peeking directly at work or talking in Chatroom rather than posting on the Notice Board—so feel free to hide or remove it if your team feels the same.

#### Portal Pulse (Knowledge Pulse + Personal Updates)
- Tired of combing through chats and Git commits to write weekly updates? Scheduled Residents in `Portal System` scan project knowledge bases and activity on a **Day / Week / Month** cadence to compile two cards:
  - **Knowledge Pulse (Shared)**: team-wide overview and per-project highlights, each linked to clickable **evidence chips** pointing straight to underlying knowledge entries or files;
  - **Personal Pulse (Private)**: a summary of your own recent output. Click **Publish** on any item you want to share with the team (or **Retract** anytime).

> *Candid note*: This feature still needs polish—we have plenty of items in flight, and part of its role is already covered by the Portal Development projection view.

---

**Next, see how to put agents on autopilot for daily intelligence briefings, scheduled checks, and Watchboard visual consoles** 👉 **[4B. Everyday Collaboration (Part 2): Daily Briefings & Background Patrols](04b-automation-and-daily-news.md)**!
