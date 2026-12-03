package main

// The vm-agent side of the panel's contract. run.sh copies this file (it lives in vm-agent: mcp/contract/) into a
// checkout of the control-panel repo and runs it there. The panel's real agent API runs on an isolated home with fake
// zellij (helpers_test.go) and a fake Hermes; the real vm_mcp tools, bin/jarvis and the fleet-pings script drive it.

import (
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

// TestVMAgentContract checks, against the panel's real handlers: every agent route the vm-agent clients call is
// served; fleet pings go out once, with the dialog's options, and not again after a panel restart; every vm_mcp tool
// works (mcp/contract_panel.py); what they typed reached zellij; and a bin/jarvis report is a turn in that pane's own
// JARVIS conversation whose late answer is typed back into the pane. It is skipped unless VM_AGENT_DIR points at a
// vm-agent checkout.
func TestVMAgentContract(t *testing.T) {
	vm := os.Getenv("VM_AGENT_DIR")
	if vm == "" {
		t.Skip("VM_AGENT_DIR: the vm-agent checkout to test")
	}
	p := vmNewPanel(t)
	home := p.e.s.cfg.home

	// C1: every /agent route named in the clients' source answers with its own handler, not the mux's 404
	routes := map[string]bool{}
	for _, f := range []string{"mcp/vm_mcp.py", "bin/jarvis", "hermes/scripts/fleet_pings.py"} {
		b, err := os.ReadFile(filepath.Join(vm, f))
		if err != nil {
			t.Fatal(err)
		}
		for _, r := range regexp.MustCompile(`/agent/[a-z][a-z/]*[a-z]`).FindAllString(string(b), -1) {
			routes[r] = true
		}
	}
	var bad []string
	for r := range routes {
		served := false
		for _, method := range []string{"GET", "POST"} {
			req, _ := http.NewRequest(method, p.url+r, strings.NewReader("{}"))
			req.Header.Set("Authorization", "Bearer contract-token")
			resp, err := http.DefaultClient.Do(req)
			if err != nil {
				t.Fatal(err)
			}
			b, _ := io.ReadAll(resp.Body)
			resp.Body.Close()
			served = served || !(resp.StatusCode == 404 && strings.Contains(string(b), "404 page not found"))
		}
		if !served {
			bad = append(bad, r)
		}
	}
	if !routes["/agent/notes"] || !routes["/agent/pane/input"] || len(bad) > 0 {
		t.Fatalf("SCENARIO FAILED: C1 routes the clients call but the panel doesn't serve: %v (found %v)", bad, slices.Sorted(maps.Keys(routes)))
	}
	t.Logf("SCENARIO ok: C1 all %d agent routes the clients call are served: %v", len(routes), slices.Sorted(maps.Keys(routes)))

	// C2: fleet pings, as the cron job runs them (the token and the cursor under the panel's home)
	pings := func() string {
		c := exec.Command("python3", filepath.Join(vm, "hermes", "scripts", "fleet_pings.py"))
		c.Env = append(os.Environ(), "HOME="+home, "PANEL_AGENT_URL="+p.url)
		b, err := c.CombinedOutput()
		if err != nil {
			t.Fatalf("fleet_pings.py: %v\n%s", err, b)
		}
		return string(b)
	}
	note := func(kind, level, title, goTo string) {
		n := p.e.s.notes
		n.mu.Lock()
		n.add(time.Now(), kind, level, title, "", goTo)
		n.saveLocked()
		n.mu.Unlock()
	}
	if out := pings(); out != "" {
		t.Fatalf("SCENARIO FAILED: C2 the first run starts from now, but it sent: %s", out)
	}
	note("asking", "warn", "Builder needs your answer", "pane:"+vmSession+":3")
	note("ci", "bad", "CI failed: tests / unit", "ci")
	out := pings()
	for _, want := range []string{"Fleet\n", "❓ Builder needs your answer [" + vmSession + ":3]\nDo you want to proceed?\n  1. Yes\n",
		"❌ CI failed: tests / unit", "Reply to this message"} {
		if !strings.Contains(out, want) {
			t.Fatalf("SCENARIO FAILED: C2 fleet pings lack %q:\n%s", want, out)
		}
	}
	if again := pings(); again != "" {
		t.Fatalf("SCENARIO FAILED: C2 fleet pings repeated: %s", again)
	}
	// a panel restart: the agent API goes down (Close waits for requests in flight), the notes come back from disk, and
	// it comes up again on a new address
	p.srv.Close()
	p.e.s.notes = newNotifier(p.e.s.notes.file)
	p.srv = httptest.NewServer(p.e.s.agentHandler("contract-token"))
	t.Cleanup(p.srv.Close)
	p.url = p.srv.URL
	if again := pings(); again != "" {
		t.Fatalf("SCENARIO FAILED: C2 fleet pings repeated after a panel restart: %s", again)
	}
	t.Logf("SCENARIO ok: C2 fleet pings: once, with the dialog's options, not again after a restart:\n%s", out)

	// C3: every vm_mcp tool and bin/jarvis, from the driver; a fake Hermes holds each turn longer than jarvis waits
	var hmu sync.Mutex
	var turns []string
	hermes := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Header.Get("Authorization") != "Bearer contract-key":
			w.WriteHeader(401)
		case r.Method == "POST" && r.URL.Path == "/api/sessions":
			w.WriteHeader(201)
			fmt.Fprint(w, "{}")
		case r.Method == "POST" && strings.HasSuffix(r.URL.Path, "/chat"):
			var b struct{ Message string }
			json.NewDecoder(r.Body).Decode(&b)
			hmu.Lock()
			turns = append(turns, r.URL.Path+" "+b.Message)
			hmu.Unlock()
			time.Sleep(2 * time.Second)
			fmt.Fprint(w, `{"message":{"role":"assistant","content":"Noted, thanks."}}`)
		default:
			w.WriteHeader(404)
		}
	}))
	t.Cleanup(hermes.Close)
	writeFile(t, filepath.Join(home, ".config", "vm-agent", "api-key"), "contract-key\n")
	// fleet_status, vm_status and pane_chat ask the sampler for a tick. The panel's sampleLoop would also start the
	// file index walking the box's real /tmp and never stop, so this test runs the same ticks and stops them at the end.
	stop, stopped := make(chan struct{}), make(chan struct{})
	go func() {
		defer close(stopped)
		var st sampleState
		for {
			p.e.s.tick(time.Now(), &st)
			select {
			case <-stop:
				return
			case <-p.e.s.wake:
			case <-time.After(2 * time.Second):
			}
		}
	}()
	t.Cleanup(func() { close(stop); <-stopped })
	cmd := exec.Command("uv", "run", "--quiet", "--with", "mcp>=2.3,<3", "python", "contract_panel.py")
	cmd.Dir = filepath.Join(vm, "mcp")
	cmd.Env = append(os.Environ(), "PANEL_AGENT_URL="+p.url, "PANEL_AGENT_TOKEN_FILE="+p.tok, "CONTRACT_HOME="+home,
		"JARVIS_URL="+hermes.URL)
	b, err := cmd.CombinedOutput()
	t.Logf("driver:\n%s", b)
	if err != nil || !strings.Contains(string(b), "contract ok") {
		t.Fatalf("SCENARIO FAILED: C3 the driver: %v", err)
	}

	// C4: what the tools typed reached zellij, and jarvis's late answer came back into its pane
	want := []string{
		"--session " + vmSession + " action paste --pane-id terminal_3 -- run the tests",
		"--session " + vmSession + " action send-keys --pane-id terminal_3 Esc",
		"--session " + vmSession + " action new-tab --cwd ",
		"--session " + vmSession + " action close-pane --pane-id terminal_9",
		"--session " + vmSession + " action paste --pane-id terminal_3 -- [From JARVIS] Noted, thanks.",
	}
	var missing []string
	for end := time.Now().Add(20 * time.Second); ; time.Sleep(100 * time.Millisecond) {
		calls := strings.Join(p.z.calls(), "\n")
		missing = missing[:0]
		for _, w := range want {
			if !strings.Contains(calls, w) {
				missing = append(missing, w)
			}
		}
		if len(missing) == 0 || time.Now().After(end) {
			if len(missing) > 0 {
				t.Fatalf("SCENARIO FAILED: C4 zellij never got %q; it got:\n%s", missing, calls)
			}
			break
		}
	}
	if !regexp.MustCompile(`paste --pane-id terminal_9 -- cd \S+ && ls`).MatchString(strings.Join(p.z.calls(), "\n")) {
		t.Fatalf("SCENARIO FAILED: C4 open_terminal's command never ran in the new pane")
	}
	t.Log("SCENARIO ok: C4 sends, keys, the new tab and its command, the closed pane and the late answer reached zellij")
	hmu.Lock()
	got := strings.Join(turns, "\n---\n")
	hmu.Unlock()
	if !strings.HasPrefix(got, "/api/sessions/agent-"+vmSession+"-3/chat [From the Claude agent in "+vmSession+":3, working in ") ||
		!strings.HasSuffix(got, "\nthe build is green") || strings.Count(got, "/chat ") != 1 {
		t.Fatalf("SCENARIO FAILED: C5 Hermes got the wrong turns:\n%s", got)
	}
	t.Log("SCENARIO ok: C5 bin/jarvis: one turn, in the pane's own conversation, tagged with its pane")
}
