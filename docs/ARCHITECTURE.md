# Architecture

JARVIS is a [Hermes Agent](https://github.com/NousResearch/hermes-agent) installation configured by this repo, plus a
small MCP server that lets it drive the control panel. This page explains the components, the ports, the files and how a
message travels. For the individual mechanisms see [MECHANISMS.md](MECHANISMS.md).

## The pieces

```
 you ── Telegram ──┐                           ┌── browser: panel.example.com (Cloudflare Access)
 (text, voice,     │                           │   Assistant view, Terminals, /hermes/
  buttons)         ▼                           ▼
   ┌───────────────────────────┐      ┌─────────────────────────────────────────┐
   │ Hermes gateway            │      │ control panel (Go, one binary)          │
   │  Telegram adapter         │      │  UI on :7777                            │
   │  + vm-telegram plugin     │◄─────┤  talks to Hermes' API server            │
   │  agent loop: SOUL.md,     │ 8642 │  127.0.0.1:8642 (key file)              │
   │  skills, memory           │      │                                         │
   │  cron: fleet-pings (1m)   │      │  agent API 127.0.0.1:7778 (bearer token)│
   │  MCP client ─ stdio ─┐    │      │  notes, component specs                 │
   └──────────────────────┼────┘      │                                         │
                          ▼           │                                         │
              mcp/vm_mcp.py ──────────►                                         │
              (the "vm" tools)  HTTP  └───┬────────────────────────┬────────────┘
                                          │ drives zellij          │ proxies /hermes/
                                          ▼                        ▼
   ┌─ zellij sessions ───────────────────────────┐     Hermes dashboard 127.0.0.1:9119
   │ dev: Claude / Codex agents, shells          │     (keys, models, MCP servers,
   │                                             │      skills, cron, logs)
   └──────────────────────┬──────────────────────┘
                          │ run in those panes: jarvis, notify-owner
                          └──► back to the Hermes API server (jarvis)
```

| Component | Where | What it does |
|---|---|---|
| **Hermes gateway** | `hermes gateway run --external-supervisor`, started by `run-agent.sh` | The agent. Owns the model calls, the Telegram connection, memory, cron, the MCP client and the API server. All state is in `~/.hermes/`. |
| **Hermes API server** | `127.0.0.1:8642` (`API_SERVER_*`, key in `~/.config/vm-agent/api-key`) | How the panel and `bin/jarvis` start and read conversations: `POST /api/sessions`, `/api/sessions/<id>/chat` and `/chat/stream` (SSE), `GET /api/sessions/<id>/messages`. |
| **Hermes dashboard** | `127.0.0.1:9119` (`hermes dashboard`) | Hermes' own web app: model keys, models, channels, MCP servers, skills, cron jobs, logs. Reached through the panel at `/hermes/`. |
| **`vm` MCP server** | `mcp/vm_mcp.py`, run by Hermes over stdio as `uv run --quiet --script` | 13 tools: the fleet, the VM's health and CI, the panel's notes (each turns into a call to the panel's agent API), plus `card_templates` and `render_card`. |
| **Control panel** | the `control-panel` repo; main listener `:7777` behind a Cloudflare tunnel and Cloudflare Access; **agent API on `127.0.0.1:7778`** | The human UI, and the machine API this repo calls. Owns zellij and the notes, and draws the components JARVIS's replies carry. |
| **zellij fleet** | zellij sessions on the VM | Where the Claude Code and Codex agents actually run. JARVIS never calls zellij directly; the panel does, on its behalf. |
| **`bin/` helpers** | linked into `~/.local/bin` | Run inside panes: `jarvis`, `notify-owner`, `proof-check`, `guard-no-merge-hook`. |
| **Behaviour files** | `hermes/SOUL.md`, `hermes/skills/`, `claude/skills/jarvis/` | The persona, fleet know-how, and what Claude Code agents are told about JARVIS. Prompts, not code. The fields of every reply component are the panel's: it writes them to `~/.local/state/control-panel/skills/cp-components/SKILL.md`, which `SOUL.md` points at. |

## Ports and files at a glance

| What | Value |
|---|---|
| Hermes API server | `127.0.0.1:8642`, bearer key = contents of `~/.config/vm-agent/api-key` |
| Hermes dashboard | `127.0.0.1:9119`, proxied by the panel at `/hermes/` (plus `/assets/`, `/fonts/`, `/fonts-terminal/`, `/ds-assets/`, which its lazy chunks request unprefixed) |
| Panel agent API | `127.0.0.1:7778` (`-agent-addr`; the panel refuses a non-loopback address; empty turns it off), bearer token in `~/.config/control-panel/agent-token` |
| Panel UI | `:7777` (loopback; published through the Cloudflare tunnel) |
| Hermes state | `~/.hermes/` (`.env` secrets, `config.yaml`, sessions DB, memory, `plugins/`, `scripts/`, the `SOUL.md` symlink) |
| This repo's state | `~/.local/state/vm-agent/` (`pings.json`, `tg-buttons.json`, `escalations/`, `agent-replies/`, `muted-outbox/`), `run/agent.log` in the checkout |
| Panel state | `~/.local/state/control-panel/` (`notes.json`, `assistant.json`, `skills/cp-components/SKILL.md`, ...) |
| What JARVIS writes for you | `~/jarvis-files/` (`uploads/`, `cards/`, ...) |

Override knobs: `PANEL_AGENT_URL` (default `http://127.0.0.1:7778`), `PANEL_AGENT_TOKEN_FILE`, `JARVIS_URL` (default
`http://127.0.0.1:8642`), `VM_AGENT_PING_KINDS`, `FABLE_TIMEOUT`.

## Hermes sessions

Hermes keeps one session per conversation. The names tell you who is talking:

| Session | Who | Notes |
|---|---|---|
| `panel` | the owner, in the panel's Assistant view | created by the panel (API-server source) |
| the Telegram DM session | the owner, on Telegram | never resets; one continuous chat |
| `agent-<session>-<pane>` (`agent-shell` outside zellij) | an agent's own conversation with JARVIS | created by `bin/jarvis` |

Main JARVIS is the panel session plus the Telegram DM and the per-pane sessions: one identity, one shared memory. The
panel's J.A.R.V.I.S view (its Messages tab) merges the panel, Telegram and `agent-*` conversations into one chat in time
order, each message labelled with its channel (an agent's as `Claude · <session>:<pane>`), and sends what you type to the
`panel` session. (Old `thread-<id>` sessions, from when big pieces of work got a lead of their own, are no conversation
any more: the panel does not show them.)

## How a message travels

**You on Telegram.** Telegram adapter, agent loop (model plus tools), reply. A reply ending in a ` ```buttons ` block
passes through the `vm-telegram` plugin, which turns the block into inline buttons. A voice note is transcribed locally first.
When the agent needs the fleet it calls a `vm` tool: `vm_mcp.py` makes an HTTP call to the panel's agent API with the bearer
token, and the panel reads or types into the zellij pane.

**You in the panel.** The Assistant view posts to `/api/ai/...` on the panel, which calls the Hermes API server
(`/api/sessions/panel/chat/stream`) and streams the turn back. Tool calls and reasoning show on a rail above the answer.
The reply is the same agent with the same memory; only the channel differs.

**An agent in a pane.** `jarvis "..."` posts to the Hermes API server, in that pane's own session. JARVIS answers on the same
path, or later by typing into the pane.

**The VM talking to you.** The panel's notifier records notes (agent finished or asking or stalled, CI failures, disk,
memory). The `fleet-pings` cron job reads `GET /agent/notes` every minute and prints the
new ones; Hermes delivers that text to the Telegram home chat and mirrors it into the DM session. Your reply to a ping
arrives as `[Replying to: "..."] text` and JARVIS acts on the address in the quote.

**A comment on an artifact.** JARVIS posts an ` ```artifact ` block; the panel opens the page beside the chat. The owner's
comments arrive as `[Changes to the artefact "<title>"]` with the page's path, and JARVIS answers each one on the page by
appending to that mark's `replies` in `<page>.comments.json`, which the panel shows live.

**Settings and secrets.** The Connections portal is the Hermes dashboard. What you type there lands in `~/.hermes/.env`
(mode 0600) or `config.yaml`; the repo never sees it. The panel attaches the dashboard's session token itself, so you sign in
once, to the panel.

### The dashboard proxy

The panel is the front door for the dashboard: `hermesProxy` forwards `/hermes/*` (and the four unprefixed asset paths) to
`127.0.0.1:9119`, strips the `/hermes` prefix and sets `X-Forwarded-Prefix: /hermes`, drops `Origin`, `Referer`, the panel's own
cookies and the Cloudflare Access JWT (the panel's credentials stay with the panel), and adds the dashboard's own session token
(read from its loopback page, re-read after a 401 when the dashboard restarted). Hermes sees a loopback client, so its Host and
Origin guards pass. If the dashboard is not running the panel says so (it starts with `run-agent.sh`).

## The agent API contract

The panel's agent API is the only interface between this repo and the panel. Everything is JSON over HTTP on loopback, with
`Authorization: Bearer <token>`; every write is audited by the panel with the client shown as "agent". The routes, and who here calls them:

| Route | Called by |
|---|---|
| `GET /agent/snapshot?view=term\|res\|ci` | `fleet_status` (term), `vm_status` (res, ci) |
| `GET /agent/pane/screen`, `GET /agent/pane/chat`, `GET /agent/pane/files` | `pane_screen`, `pane_answer`, `open_terminal`, fleet pings (dialog options); `pane_chat`; `pane_files` |
| `POST /agent/pane/input` | `pane_send`, `pane_answer`, `pane_keys`, `open_terminal`, `bin/jarvis` (late answers) |
| `POST /agent/term/new`, `POST /agent/term/close` | `open_terminal`, `close_terminal` |
| `GET /agent/notes` | `recent_events`, `fleet_pings.py` |
| `POST /agent/pane/codexmodel` | not called from this repo |

The routes of the retired threads and feature records are gone from the panel; nothing here calls them, and the contract
test fails if a client names a route the panel does not serve.

Because the panel and this repo change independently, the contract is tested against the panel's real handlers:
`mcp/contract/run.sh <control-panel checkout>` (see [MECHANISMS.md](MECHANISMS.md#contract-tests)). Change a tool or a route on one
side, run it on both.

## Supervision

```
ensure-agent.sh  (shell profile, every login)  ──starts if no gateway runs──►  run-agent.sh
run-agent.sh ── setup.sh                         (idempotent configuration, then:)
             ├─ loop: hermes dashboard  (127.0.0.1:9119)     restart 2 s after exit
             └─ loop: hermes gateway run --external-supervisor --replace
                                                   exit 75 → relaunch now; other exit → relaunch after 2 s
```

The panel has the same shape on its side (`ensure-panel.sh`, `run-panel.sh`). Neither needs systemd or root.

## Design decisions worth knowing

- **One owner, one identity, on purpose.** Telegram is allow-listed to the owner's user ids; there is no multi-user mode.
- **Full access, no approval prompts.** `approvals.mode off` (Hermes' hardline blocklist still applies). The trade-off is
  discussed in [MECHANISMS.md](MECHANISMS.md#secrets-handling).
- **Behaviour is prompts.** `SOUL.md` and the skills are the product; changing how JARVIS behaves is usually an edit
  to a markdown file, not to code. See [../AGENTS.md](../AGENTS.md).
- **The panel owns the machine and the rendering; JARVIS owns conversation.** The panel drives zellij, keeps the notes and
  defines the reply components; JARVIS talks and decides.
- **Loopback everywhere.** Nothing in this repo listens on a public interface; the only public door is the panel behind
  Cloudflare Access.
- **Pings through cron, not hooks.** The fleet-ping job is a no-agent cron script rather than a push from the panel, at the
  price of up to a minute of latency. A Hermes webhook route would remove the delay if you need it.
- **The panel's failed turns live in its memory** (a provider error Hermes did not store), so a panel restart drops them.
