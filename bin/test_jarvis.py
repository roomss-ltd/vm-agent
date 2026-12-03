"""Self-check for bin/jarvis against a stand-in Hermes and control panel: python3 bin/test_jarvis.py"""
import json, os, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

got = {"sessions": [], "chats": [], "typed": [], "gets": []}


class H(BaseHTTPRequestHandler):
    """A stand-in for both Hermes' API server (sessions, chat) and the control panel (pane input)."""

    def log_message(self, *a): pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/sessions":
            got["sessions"].append(body)
            return self.reply(201, {})
        if self.path.endswith("/chat"):
            got["chats"].append((self.path, body))
            if "fail" in body["message"]:
                return self.reply(500, {"error": "boom"})
            time.sleep(3 if "slow" in body["message"] else 0)
            return self.reply(200, {"message": {"role": "assistant", "content": "On it: " + body["message"].split("\n")[1]}})
        if self.path == "/agent/pane/input":
            got["typed"].append(body)
            return self.reply(200, {"ok": True})
        self.reply(404, {})

    def do_GET(self):
        got["gets"].append(self.path)  # jarvis reads nothing from the panel or Hermes
        self.reply(404, {})

    def reply(self, code, obj):
        """Answer with a JSON body."""
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_port}"
home = tempfile.mkdtemp()
for p, v in ((".config/vm-agent/api-key", "k"), (".config/control-panel/agent-token", "tok-secret-123")):
    os.makedirs(os.path.dirname(os.path.join(home, p)), exist_ok=True)
    open(os.path.join(home, p), "w").write(v)
env = dict(os.environ, HOME=home, JARVIS_URL=url, PANEL_AGENT_URL=url, ZELLIJ_SESSION_NAME="dev-1", ZELLIJ_PANE_ID="23")
jarvis = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "jarvis")]
run = lambda *args: subprocess.run(jarvis + list(args), env=env, capture_output=True, text=True, timeout=30)

r = run("tests pass, PR #9 is up")  # answered while it waits
assert r.returncode == 0 and r.stdout.strip() == "On it: tests pass, PR #9 is up", r
path, body = got["chats"][-1]
assert path == "/api/sessions/agent-dev-1-23/chat", path
assert body["message"].startswith("[From the Claude agent in dev-1:23, working in ") and body["author"]["id"] == "agent:dev-1:23", body
assert got["sessions"][-1] == {"id": "agent-dev-1-23", "title": "Claude agent dev-1:23"}, got["sessions"]

r = run("--wait", "1", "slow question")  # it stops waiting; the answer is typed into the pane later
assert r.returncode == 0 and "still working" in r.stdout, r
for _ in range(60):
    if got["typed"]:
        break
    time.sleep(0.2)
assert got["typed"] == [{"session": "dev-1", "pane": 23, "text": "[From JARVIS] On it: slow question", "enter": True}], got["typed"]

t0 = time.time()
r = run("--no-wait", "slow fyi")  # returns at once; nothing typed back
assert r.returncode == 0 and "Sent to JARVIS" in r.stdout and time.time() - t0 < 2, r
time.sleep(4)
assert len(got["typed"]) == 1 and got["chats"][-1][1]["message"].endswith("slow fyi"), got

r = run("please fail")
assert r.returncode == 1 and "didn't take it (500)" in r.stderr, r
assert not os.listdir(os.path.join(home, ".local/state/vm-agent/agent-replies")), "replies left behind"
# every pane reaches JARVIS in its own conversation: no lookup first, no other route
r = subprocess.run(jarvis + ["--no-wait", "tests are green"], env=dict(env, ZELLIJ_SESSION_NAME="box-dev", ZELLIJ_PANE_ID="2"), capture_output=True, text=True, timeout=30)
assert r.returncode == 0 and "Sent to JARVIS (conversation agent-box-dev-2)" in r.stdout, r
for _ in range(50):
    if got["chats"][-1][0] == "/api/sessions/agent-box-dev-2/chat":
        break
    time.sleep(0.1)
assert got["chats"][-1][0] == "/api/sessions/agent-box-dev-2/chat" and got["chats"][-1][1]["message"].endswith("tests are green"), got["chats"][-1]
assert got["gets"] == [], got["gets"]
# a muted pane (an autonomous agent): parked for JARVIS's check-in, nothing sent
os.makedirs(os.path.join(home, ".config/vm-agent"), exist_ok=True)
open(os.path.join(home, ".config/vm-agent/muted-panes"), "w").write("dev-1:23  # autonomous\n")
n = len(got["chats"])
r = run("--no-wait", "should I ship?")
assert r.returncode == 0 and "Not sent" in r.stdout and len(got["chats"]) == n, r
assert "should I ship?" in open(os.path.join(home, ".local/state/vm-agent/muted-outbox/dev-1-23.log")).read()
print("ok")
