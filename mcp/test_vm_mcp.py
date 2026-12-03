"""Self-check for vm_mcp: the text formatters, Claude-readiness detection, and the tools' requests against a stand-in
control panel (it records what each tool asks and answers with canned data). The real panel is the contract tests' job.
Run: `uv run --with "mcp>=2.3,<3" python mcp/test_vm_mcp.py` (prints "ok").
"""
import inspect
import json
import os
import re
import subprocess

import vm_mcp as m

HOME = os.path.expanduser("~")

tm = {"agents": 1, "asking": 1, "waiting": 1, "working": 0, "sessions": [{"name": "box-dev", "tabs": [{"id": 1, "name": "auth", "panes": [
    {"id": 3, "kind": "claude", "state": "asking", "detail": "Bash", "git": {"branch": "fix-auth"},
     "agent": {"title": "Fix login", "cwd": HOME + "/repos/x",
               "prompt": {"q": "Run tests?", "opts": [{"n": "1", "label": "Yes"}, {"n": "2", "label": "No"}], "sig": "s"}}},
    {"id": 4, "kind": "shell", "state": "idle"},
]}]}]}
out = m.fmt_fleet(tm)
assert "pane 3 · claude · asking · \"Fix login\" · Bash · branch fix-auth · ~/repos/x" in out, out
assert "QUESTION: Run tests? OPTIONS: 1. Yes | 2. No" in out, out
assert "pane 4 · shell · idle" in out, out

chat = m.fmt_chat([{"k": "user", "text": "hi"}, {"k": "think", "text": "x"}, {"k": "tool", "name": "Edit", "path": "a.go"},
                   {"k": "result", "err": True, "text": "boom"}, {"k": "text", "text": "done"}])
assert chat == "USER: hi\n  [tool Edit a.go]\n  [tool error] boom\nCLAUDE: done", chat

assert m.claude_ready("──\n❯ \n──\n  ⏵⏵ bypass permissions on (shift+tab to cycle)")
assert not m.claude_ready("Starting teamclaude…")
assert m.trim_screen("a  \nb\n\n\n") == "a\nb"
assert m.tilde(HOME + "/x") == "~/x" and m.tilde("/tmp/x") == "/tmp/x"

# the tools against a stand-in panel: the route and body each one sends, and how it reads the answer
calls = []
screen = {"screen": "Run tests?\n❯ 1. Yes\n  2. No\n", "prompt": tm["sessions"][0]["tabs"][0]["panes"][0]["agent"]["prompt"]}
answers = {"/agent/snapshot": tm, "/agent/pane/screen": screen, "/agent/notes": {"notes": [
    {"id": 7, "t": 0, "kind": "asking", "level": "warn", "title": "auth needs your answer", "body": "Bash", "go": "pane:box-dev:3"}]},
    "/agent/pane/files": {"files": [{"path": "/r/old.html", "last": 1, "edits": 2, "exists": True},
                                    {"path": "/r/new.png", "last": 9, "created": True, "exists": False}]}}


def fake(method, path, body=None, timeout=30):
    """The stand-in panel: logs the call and answers by the route (the part before "?")."""
    calls.append((method, path, body))
    return answers.get(path.split("?")[0], {"ok": True})


m.panel = fake
assert "session box-dev" in m.fleet_status() and calls[-1] == ("GET", "/agent/snapshot?view=term", None), calls[-1]
assert m.pane_screen("box-dev", 3).endswith("QUESTION: Run tests? OPTIONS: 1. Yes | 2. No")
assert m.pane_send("box-dev", 3, "hi") == "sent to box-dev:3"
assert calls[-1] == ("POST", "/agent/pane/input", {"session": "box-dev", "pane": 3, "text": "hi", "enter": True}), calls[-1]
m.pane_keys("box-dev", 3, ["Esc"])
assert calls[-1][2] == {"session": "box-dev", "pane": 3, "keys": ["Esc"]}, calls[-1]
# pane_answer: the exact label, else the first label starting with it; it echoes the question's signature
assert m.pane_answer("box-dev", 3, "n") == "answered 'No' to: Run tests?"
assert calls[-1][2] == {"session": "box-dev", "pane": 3, "choose": "No", "sig": "s"}, calls[-1]
n = len(calls)
assert m.pane_answer("box-dev", 3, "maybe") == "no option 'maybe'; options are: ['Yes', 'No']" and len(calls) == n + 1
assert m.pane_files("box-dev", 3) == "/r/new.png  (new, gone)\n/r/old.html  (2 edits)"
assert m.recent_events().endswith("[asking/warn] auth needs your answer — Bash (pane:box-dev:3)")
assert m.vm_status("sec") == "view must be res or ci"
answers["/agent/snapshot"] = {"res": {"cpu": 5, "cores": [1, 2], "groups": [{"name": "go", "procs": [1]}]}}
assert json.loads(m.vm_status("res")) == {"cpu": 5, "groups": [{"name": "go"}]}
m.close_terminal("pane", "box-dev", pane=4)
assert calls[-1] == ("POST", "/agent/term/close", {"what": "pane", "session": "box-dev", "tab": -1, "pane": 4}), calls[-1]
# the only agent routes the tools call (the contract test checks the panel serves each), and never an owner page route
src = inspect.getsource(m)
assert set(re.findall(r"/agent/[a-z][a-z/]*[a-z]", src)) == {"/agent/snapshot", "/agent/pane/chat", "/agent/pane/screen",
    "/agent/pane/files", "/agent/pane/input", "/agent/term/new", "/agent/term/close", "/agent/notes"}, re.findall(r"/agent/\S+", src)
assert "/api/" not in src, "an owner route in vm_mcp"

# the real render.tsx: each card with only the props the panel's card spec requires, and a numeric delta, draws no
# "undefined", "NaN" or text from that card's own PreviewProps (nothing is filled in from them any more: a sample
# subtitle, caption or delta in a text node fails). Needs attachments/node_modules.
def strs(v):
    """Every string inside a props value, at any depth."""
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        v = list(v.values())
    return [s for x in v for s in strs(x)] if isinstance(v, list) else []


if os.path.isdir(os.path.join(m.ATTACH, "node_modules")):
    samples = {c["card"]: set(strs(c["sampleProps"])) for c in json.loads(m._cards("--list", timeout=60).stdout)}
    assert len(samples) == 5, samples.keys()
    for card, props in [("metric-card", {"title": "T", "value": 1, "series": [1, 2]}),
                        ("metric-card", {"title": "T", "value": 1, "series": [1, 2], "delta": -3}),
                        ("breakdown-card", {"title": "T", "segments": [{"label": "a", "value": 1}]}),
                        ("list-card", {"title": "T", "items": [{"title": "a"}]}),
                        ("rings-card", {"title": "T", "rings": [{"label": x, "current": 1, "goal": 2} for x in "abc"]}),
                        ("tasks-card", {"title": "T", "tasks": [{"id": 1, "title": "a", "status": "done"}]})]:
        r = m._cards(card, "--html", "--props", json.dumps(props), timeout=60)
        texts = re.findall(r">([^<]+)<", r.stdout)
        leaked = [s for s in samples[card] - set(strs(props)) if any(s in t for t in texts)]
        assert r.returncode == 0 and not leaked and not re.search(r"undefined|NaN", r.stdout), (card, leaked, r.stderr[-800:], r.stdout)
else:
    print("skipped the real card renders: no attachments/node_modules (./setup.sh installs it)")

# render_card: the props go to render.tsx exactly as given; the answer names the PNG for both channels
ran = []
m._cards = lambda *a, timeout=120: ran.append(a) or subprocess.CompletedProcess(a, 0, "/home/u/jarvis-files/cards/m.png\n", "")
out = m.render_card("metric-card", {"title": "T", "value": 1, "series": [1, 2]}, width=300)
assert ran[-1] == ("metric-card", "--props", '{"title": "T", "value": 1, "series": [1, 2]}', "--width", "300"), ran[-1]
assert out == "Rendered /home/u/jarvis-files/cards/m.png\nPanel: ![T](/home/u/jarvis-files/cards/m.png)\nTelegram: MEDIA:/home/u/jarvis-files/cards/m.png", out
m._cards = lambda *a, timeout=120: subprocess.CompletedProcess(a, 1, "", "TypeError: Cannot read properties of undefined")
assert m.render_card("list-card", {"title": "x"}).startswith("render failed: TypeError")
print("ok")
