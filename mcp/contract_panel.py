"""Contract driver: the real vm_mcp tools and bin/jarvis against the real control-panel agent API.

Not run on its own: mcp/contract/run.sh <control-panel checkout> serves the panel's agent API on an isolated home (fake
zellij with one session, box-dev, whose pane 3 shows a Claude permission dialog; a fake Hermes) and runs this with
PANEL_AGENT_URL, PANEL_AGENT_TOKEN_FILE, CONTRACT_HOME and JARVIS_URL set. Each scenario asserts what a tool answers;
the Go side (vmagent_contract_test.go) then checks what reached zellij and Hermes. It prints "SCENARIO ok: <name>" per
scenario and "contract ok" at the end; a failure is an assertion with its traceback.
"""
import json
import os
import subprocess
import sys

import vm_mcp as m

H = os.environ["CONTRACT_HOME"]
BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
S = "box-dev"


def refused(fn, *a, want, **k):
    """Call a tool that must be refused: asserts it raises PanelError mentioning `want` (the panel's reason)."""
    try:
        out = fn(*a, **k)
    except m.PanelError as e:
        assert want in str(e), f"{fn.__name__}{a}{k}: refused, but not with {want!r}: {e}"
        return
    raise AssertionError(f"{fn.__name__}{a}{k} was accepted: {out}")


def ok(name):
    """Report a scenario that ran to its end."""
    print("SCENARIO ok: " + name, flush=True)


out = m.fleet_status()
assert f"session {S}" in out and 'tab 0 "Build"' in out and "pane 3" in out and 'tab 7 "Docs"' in out, out
ok("T1 fleet_status: the panel's sessions, tabs and panes")

out = m.pane_screen(S, 3)
assert "Do you want to proceed?" in out and "QUESTION: Do you want to proceed? OPTIONS: 1. Yes | 2. Yes, and" in out, out
ok("T2 pane_screen: the screen and the question on it")

assert m.pane_answer(S, 3, "yes") == "answered 'Yes' to: Do you want to proceed?"
assert m.pane_answer(S, 3, "maybe").startswith("no option 'maybe'; options are: ['Yes',")
ok("T3 pane_answer: an option by its label; an unknown one is said, not sent")

assert m.pane_send(S, 3, "run the tests", enter=False) == f"sent to {S}:3"
assert m.pane_keys(S, 3, ["Esc"]) == f"pressed ['Esc'] in {S}:3"
refused(m.pane_keys, S, 3, ["rm -rf"], want="panel said 400: key not allowed")
refused(m.pane_send, "no-such-session", 3, "x", want="panel said 404: no such pane")
ok("T4 pane_send and pane_keys type into the pane; the panel's refusals come back with its reason")

refused(m.pane_chat, S, 3, want="panel said 404: no Claude transcript for this pane")
refused(m.pane_files, S, 3, want="panel said 404: no session files for this pane")
ok("T5 pane_chat and pane_files reach their routes (no Claude runs in the fake pane)")

d = json.loads(m.vm_status("res"))
assert "memTotal" in d and "cores" not in d, d
d = json.loads(m.vm_status("ci"))
assert "runners" in d and "recent" in d, d
assert m.vm_status("sec") == "view must be res or ci"
ok("T6 vm_status: res and ci")

out = m.recent_events()
assert "[asking/warn] Builder needs your answer" in out and f"(pane:{S}:3)" in out and "[ci/bad] CI failed" in out, out
ok("T7 recent_events: the panel's notes, newest first")

out = m.open_terminal("tab", "Docs", session=S, command="ls")
assert out == f"opened tab 'Docs': session {S} pane 9, ran: ls", out
assert m.close_terminal("pane", S, pane=9) == f"closed pane in {S}"
ok("T8 open_terminal (a tab, then a command in it) and close_terminal")

env = {**os.environ, "HOME": H, "ZELLIJ_SESSION_NAME": S, "ZELLIJ_PANE_ID": "3"}
r = subprocess.run([sys.executable, os.path.join(BIN, "jarvis"), "--wait", "1", "the build is green"],
                   env=env, capture_output=True, text=True, timeout=60)
assert r.returncode == 0 and "still working" in r.stdout, (r.returncode, r.stdout, r.stderr)
ok("T9 bin/jarvis returns while JARVIS still works (the Go side checks the turn and the late answer)")
print("contract ok")
