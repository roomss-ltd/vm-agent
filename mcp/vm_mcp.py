#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3"]
# ///
"""VM tools for the assistant (MCP server "vm"): the zellij fleet (Claude agents and shells), the VM's health and
CI, the panel's notifications, and visual cards.

Everything goes through the control panel's loopback agent API (agent.go in the control-panel repo), which
already knows the panes, their agents, transcripts and on-screen questions. New tools go here: one
@mcp.tool() function each; the shell covers the rest. Hermes starts this file with `uv run --script`
(setup.sh registers it), and the PANEL_AGENT_URL / PANEL_AGENT_TOKEN_FILE environment variables point it at
a different panel (the contract tests do that). Self-check: test_vm_mcp.py next to this file.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer

PANEL = os.environ.get("PANEL_AGENT_URL", "http://127.0.0.1:7778")
TOKEN_FILE = os.path.expanduser(os.environ.get("PANEL_AGENT_TOKEN_FILE", "~/.config/control-panel/agent-token"))
HOME = os.path.expanduser("~").rstrip("/")

mcp = MCPServer("vm", instructions="Tools for this VM: the zellij fleet of Claude agents and shells, VM health, CI, panel events.")


class PanelError(Exception):
    """The control panel refused a request or could not be reached; the message says why, for the model to read."""


def panel(method, path, body=None, timeout=30):
    """Call the panel's agent API (bearer token from TOKEN_FILE, JSON in and out); raises PanelError on any failure."""
    with open(TOKEN_FILE) as f:
        token = f.read().strip()
    req = urllib.request.Request(PANEL + path, method=method, headers={"Authorization": "Bearer " + token})
    if body is not None:
        req.data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    # the panel is on loopback: never through the agent sessions' HTTPS proxy
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", "")
        except Exception:
            msg = ""
        raise PanelError(f"panel said {e.code}: {msg or e.reason}") from None
    except urllib.error.URLError as e:
        raise PanelError(f"control panel not reachable at {PANEL} ({e.reason}); is it running?") from None


def q(**kw):
    """A URL query string from keyword arguments."""
    return "?" + urllib.parse.urlencode(kw)


# ---- formatting: compact text, cheap on tokens ----

def tilde(path):
    """path with the home directory written as ~."""
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + "/") else path


def fmt_prompt(p):
    """The question a pane is blocked on and its options, on one line ("" when there is none)."""
    if not p:
        return ""
    opts = " | ".join(f"{o.get('n') or '-'}. {o['label']}" for o in p.get("opts", []))
    return f"QUESTION: {p.get('q', '')} OPTIONS: {opts}"


def fmt_fleet(tm):
    """The panel's terminals snapshot as indented text: sessions, tabs and panes with their agent state."""
    out = [f"agents {tm.get('agents', 0)}, asking {tm.get('asking', 0)}, waiting {tm.get('waiting', 0)}, working {tm.get('working', 0)}"]
    for s in tm.get("sessions") or []:
        out.append(f"session {s['name']}" + (f" ERROR {s['err']}" if s.get("err") else ""))
        for t in s.get("tabs") or []:
            out.append(f"  tab {t['id']} \"{t['name']}\"")
            for p in t.get("panes") or []:
                a = p.get("agent") or {}
                cwd = a.get("cwd") or ""
                git = p.get("git") or {}
                bits = [f"pane {p['id']}", p.get("kind", ""), p.get("state", "")]
                if a.get("title"):
                    bits.append(f"\"{a['title']}\"")
                if p.get("detail") and p["detail"] != a.get("title"):
                    bits.append(p["detail"][:160])
                if git.get("branch"):
                    bits.append(f"branch {git['branch']}")
                if cwd:
                    bits.append(tilde(cwd))
                if a.get("subagents"):
                    bits.append(f"{len(a['subagents'])} subagents")
                line = "    " + " · ".join(b for b in bits if b)
                if a.get("prompt"):
                    line += "\n      " + fmt_prompt(a["prompt"])
                out.append(line)
    return "\n".join(out)


def fmt_chat(items):
    """A Claude conversation (the panel's transcript items) as short USER / CLAUDE / tool lines."""
    out = []
    for it in items:
        k = it.get("k")
        if k == "user":
            out.append("USER: " + (it.get("text") or "")[:2000])
        elif k == "text":
            out.append("CLAUDE: " + (it.get("text") or "")[:3000])
        elif k == "tool":
            out.append(f"  [tool {it.get('name', '')}{' ' + it['path'] if it.get('path') else ''}]")
        elif k == "result" and it.get("err"):
            out.append("  [tool error] " + (it.get("text") or "")[:300])
        elif k == "note":
            out.append("  [note] " + (it.get("text") or "")[:300])
    return "\n".join(out)


def trim_screen(s):
    """The bottom 80 non-empty lines of a pane's screen, trailing spaces removed."""
    lines = [ln.rstrip() for ln in s.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines[-80:])


READY = re.compile(r"bypass permissions|\? for shortcuts|^❯\s*$", re.M)


def claude_ready(screen):
    """True when the screen shows Claude Code's empty input box, ready to take a first prompt."""
    return bool(READY.search(screen))


# ---- tools ----

@mcp.tool()
def fleet_status() -> str:
    """Every zellij session -> tab -> pane on the VM with what runs there: Claude agents (state: asking =
    blocked on a question, waiting = finished its turn and waits for the owner, working, stalled), shells
    and commands. Shows each agent's title, cwd, branch and any question it is blocked on with its options.
    Use the session name and pane id with the other pane_* tools."""
    return fmt_fleet(panel("GET", "/agent/snapshot" + q(view="term")))


@mcp.tool()
def pane_chat(session: str, pane: int, last: int = 20) -> str:
    """The last `last` messages (max 300) of the Claude conversation running in a pane: what the owner
    asked, what Claude answered, which tools it used. Use it to see what an agent did or is asking."""
    r = panel("GET", "/agent/pane/chat" + q(session=session, pane=pane, n=last))
    return f"{r.get('title') or ''} [{r.get('state')}]\n" + fmt_chat(r.get("items") or [])


@mcp.tool()
def pane_screen(session: str, pane: int) -> str:
    """What a pane shows right now (bottom 80 lines), plus the question on it if a TUI is blocked on one.
    Works for any pane: shells, servers, logs, Claude."""
    r = panel("GET", "/agent/pane/screen" + q(session=session, pane=pane))
    p = fmt_prompt(r.get("prompt"))
    return trim_screen(r.get("screen", "")) + ("\n\n" + p if p else "")


@mcp.tool()
def pane_files(session: str, pane: int) -> str:
    """The files a pane's Claude session wrote, edited or handed over (its artifacts: designs, mockups, reports,
    code), newest first, with whether each still exists. To show the owner one in the panel, post an ```artifact
    block (an HTML page) or a ```cp:file block (any other file) with its path (see your instructions)."""
    r = panel("GET", "/agent/pane/files" + q(session=session, pane=pane))
    fs = sorted(r.get("files") or [], key=lambda f: -(f.get("last") or 0))
    if not fs:
        return "no files from this session"
    def row(f):
        what = "new" if f.get("created") else ("named" if f.get("mentioned") else f"{f.get('edits')} edits")
        return f"{f['path']}  ({what}{'' if f.get('exists') else ', gone'})"
    return "\n".join(row(f) for f in fs[:60])


@mcp.tool()
def pane_send(session: str, pane: int, text: str, enter: bool = True) -> str:
    """Type text into a pane (pasted, then Enter unless enter=false) without focusing it, so its session
    is not disturbed. For a Claude agent this sends it a message (queued if it is busy); for a shell it
    runs a command. Up to 100 KB."""
    panel("POST", "/agent/pane/input", {"session": session, "pane": pane, "text": text, "enter": enter})
    return f"sent to {session}:{pane}"


@mcp.tool()
def pane_answer(session: str, pane: int, choice: str) -> str:
    """Answer the question a pane is blocked on (a Claude permission or question dialog) by the label of
    one of its options, e.g. "Yes" or "No, and tell Claude what to do differently". Read the options with
    fleet_status or pane_screen first."""
    r = panel("GET", "/agent/pane/screen" + q(session=session, pane=pane))
    p = r.get("prompt")
    if not p:
        return "no question on that pane's screen right now"
    labels = [o["label"] for o in p.get("opts", [])]
    pick = next((l for l in labels if l == choice), None) or next((l for l in labels if l.lower().startswith(choice.lower())), None)
    if not pick:
        return f"no option {choice!r}; options are: {labels}"
    panel("POST", "/agent/pane/input", {"session": session, "pane": pane, "choose": pick, "sig": p["sig"]})
    return f"answered {pick!r} to: {p.get('q', '')}"


@mcp.tool()
def pane_keys(session: str, pane: int, keys: list[str]) -> str:
    """Press keys in a pane. Allowed: Enter, Esc, Tab, Shift Tab, Up, Down, Left, Right, Backspace,
    Ctrl c, PageUp, PageDown, y, n, 0-9. E.g. ["Esc"] interrupts Claude, ["Ctrl c"] stops a command."""
    panel("POST", "/agent/pane/input", {"session": session, "pane": pane, "keys": keys})
    return f"pressed {keys} in {session}:{pane}"


@mcp.tool()
def open_terminal(what: str, name: str, cwd: str = "~", session: str = "", tab: int = -1,
                  run: str = "shell", prompt: str = "", command: str = "") -> str:
    """Open a zellij session, tab or pane and optionally start something in it.
    what: "session" (name = new session name), "tab" (in `session`, name = tab name) or "pane" (in `session`
    and `tab` id, name = pane name). cwd: the directory (absolute or ~/...).
    run="claude" starts a Claude Code agent (started by the panel, permissions bypassed); with `prompt`, it
    waits until Claude is ready (accepting the folder-trust dialog) and sends the prompt as its first task.
    run="shell" with `command` types and runs that command in the new shell.
    Returns the session and pane id to use with the pane_* tools."""
    if run not in ("shell", "claude"):
        return "run must be shell or claude"
    body = {"what": what, "session": session, "name": name, "cwd": cwd, "run": "claude" if run == "claude" else "", "tab": tab}
    r = panel("POST", "/agent/term/new", body)
    s, p = r["session"], r["pane"]
    if run == "shell" and command:
        time.sleep(0.5)  # the shell's prompt
        # some sessions' layouts start new shells in ~ whatever the cwd: go there first
        line = f"cd {shlex.quote(os.path.expanduser(cwd))} && {command}"
        panel("POST", "/agent/pane/input", {"session": s, "pane": p, "text": line, "enter": True})
        return f"opened {what} {name!r}: session {s} pane {p}, ran: {command}"
    if run == "claude" and prompt:
        deadline, trusted = time.time() + 90, False
        while time.time() < deadline:
            time.sleep(1.5)
            sc = panel("GET", "/agent/pane/screen" + q(session=s, pane=p))
            pr = sc.get("prompt")
            if pr and not trusted and re.search(r"trust", (pr.get("q", "") + " ".join(pr.get("ctx") or [])), re.I):
                yes = next((o["label"] for o in pr["opts"] if o["label"].lower().startswith("yes")), None)
                if yes:
                    panel("POST", "/agent/pane/input", {"session": s, "pane": p, "choose": yes, "sig": pr["sig"]})
                    trusted = True
                    continue
            if not pr and claude_ready(sc.get("screen", "")):
                time.sleep(1)  # the input box takes keys a moment after it draws
                panel("POST", "/agent/pane/input", {"session": s, "pane": p, "text": prompt, "enter": True})
                return f"opened {what} {name!r}: session {s} pane {p}; Claude started and got the prompt"
        return f"opened {what} {name!r}: session {s} pane {p}; Claude did not look ready within 90 s, prompt NOT sent (check pane_screen)"
    return f"opened {what} {name!r}: session {s} pane {p}" + (" running Claude" if run == "claude" else "")


@mcp.tool()
def close_terminal(what: str, session: str, tab: int = -1, pane: int = -1) -> str:
    """Close a zellij pane, tab or whole session ("pane" needs pane id, "tab" needs tab id). Whatever runs
    there is killed: confirm with the owner before closing a working agent."""
    panel("POST", "/agent/term/close", {"what": what, "session": session, "tab": tab, "pane": pane})
    return f"closed {what} in {session}"


@mcp.tool()
def vm_status(view: str = "res") -> str:
    """The VM's state as the control panel sees it. view: "res" (CPU, memory, disk, network, top process
    groups) or "ci" (CI runners: GitHub Actions runners, busy and queued jobs, recent jobs and failures, and the
    AWS runner hosts when the panel is set up for them). JSON."""
    if view not in ("res", "ci"):
        return "view must be res or ci"
    d = panel("GET", "/agent/snapshot" + q(view=view))
    if view == "res":
        d = d.get("res", d)
        d.pop("cores", None)
        d["groups"] = [{k: v for k, v in g.items() if k != "procs"} for g in (d.get("groups") or [])[:15]]
    if view == "ci":
        d["recent"] = (d.get("recent") or [])[:20]
    return json.dumps(d, separators=(",", ":"))[:20000]


@mcp.tool()
def recent_events(limit: int = 20) -> str:
    """The panel's latest notifications, newest first: agents that finished or need an answer or look
    stuck, CI failures, security checks gone bad, disk or memory filling. Each has a `go` (pane:<session>:<id>)."""
    notes = (panel("GET", "/agent/notes").get("notes") or [])[:max(1, min(limit, 200))]
    return "\n".join(
        f"#{n['id']} {time.strftime('%m-%d %H:%M', time.localtime(n['t']))} [{n['kind']}/{n['level']}] {n['title']}"
        + (f" — {n['body']}" if n.get("body") else "") + f" ({n['go']})"
        for n in notes
    ) or "no events"


# ---- visual cards: message-ui (React → PNG, iMessage-style) in this repo's attachments/ folder ----

ATTACH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "attachments")


def _cards(*args, timeout=120):
    """Run attachments/render.tsx with node (through tsx) and the given arguments; returns the CompletedProcess."""
    node = shutil.which("node") or "/usr/local/bin/node"
    return subprocess.run([node, os.path.join(ATTACH, "node_modules/tsx/dist/cli.mjs"), "render.tsx", *args],
                          cwd=ATTACH, capture_output=True, text=True, timeout=timeout)


@mcp.tool()
def card_templates() -> str:
    """The visual cards you can render for the owner (message-ui: dark, Inter, iMessage-style images that look the
    same in the panel and on Telegram): each card's name, what it is for, its size and sample props (JSON).
    Render one with render_card."""
    r = _cards("--list")
    return r.stdout if r.returncode == 0 else "couldn't list cards: " + r.stderr[-1500:]


@mcp.tool()
def render_card(card: str, props: dict, width: int = 0, height: int = 0) -> str:
    """Render a visual card to a PNG with your data, and get the line that shows it (for Telegram: in the panel a
    ```card block draws the live component instead).
    card: a name from card_templates (metric-card: a number with its trend line; breakdown-card: a donut and its
    legend; list-card: a status list; rings-card: three goals as activity rings; tasks-card: tasks with status and
    progress), or the path of your own .tsx template (a default-export React component built from
    @message-ui/components, inline styles, with static PreviewProps and PreviewSize; see attachments/cards in the
    vm-agent repo for examples).
    props: the card's data, drawn exactly as given: fill every prop the card needs (card_templates shows them); one
    you leave out stays out, nothing is filled in from the sample. width/height: override the canvas (logical px).
    On Telegram put the returned MEDIA: line on its own line."""
    args = [card, "--props", json.dumps(props)]
    if width:
        args += ["--width", str(width)]
    if height:
        args += ["--height", str(height)]
    r = _cards(*args)
    if r.returncode != 0:
        return "render failed: " + (r.stderr or r.stdout)[-1500:]
    path = r.stdout.strip().splitlines()[-1]
    return f"Rendered {path}\nPanel: ![{props.get('title', card)}]({path})\nTelegram: MEDIA:{path}"


if __name__ == "__main__":
    mcp.run()
