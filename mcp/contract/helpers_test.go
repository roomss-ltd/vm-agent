package main

// Shared helpers for the contract tests: the panel's real agent API served on a test server over a fake zellij, and
// one vm_mcp call run against it. The names start with "vm" so they can't collide with the panel's own test helpers.

import (
	"context"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

// vmSession is the one live zellij session of the test panel. Its pane 3 (tab "Build") shows vmDialog; pane 9 is
// the first pane of tab 7 ("Docs"), the tab a new-tab call makes. No Claude runs in either.
const vmSession = "box-dev"

// vmDialog is a Claude Code permission dialog as zellij dumps it.
const vmDialog = `  ⎿  Waiting…
╭──────────────────────────────────────────╮
 Bash command
   │ go test ./...
   Run the test suite

 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and don't ask again for go test commands
   3. No
 Esc to cancel · Tab to amend
`

// vmPanel is a test panel's agent API: url, its token file tok (under the panel's home, where the vm-agent clients
// read it), the server (to close it before reading what reached zellij) and the zellij recorder.
type vmPanel struct {
	e   *testEnv
	srv *httptest.Server
	url string
	tok string
	z   *vmZellij
}

// vmZellij serialises a fakeZellij: the agent API's handlers and the panel's sampler call it at the same time.
type vmZellij struct {
	mu sync.Mutex
	f  *fakeZellij
}

func (z *vmZellij) run(ctx context.Context, dir string, args ...string) ([]byte, error) {
	z.mu.Lock()
	defer z.mu.Unlock()
	return z.f.run(ctx, dir, args...)
}

// calls returns every zellij argv so far, each joined by spaces.
func (z *vmZellij) calls() []string {
	z.mu.Lock()
	defer z.mu.Unlock()
	var out []string
	for _, c := range z.f.calls {
		out = append(out, strings.Join(c, " "))
	}
	return out
}

// newVMPanel serves a fresh test panel's agent API (isolated home and state, fake zellij, nothing live touched).
func newVMPanel(t *testing.T) *vmPanel {
	t.Helper()
	e := newTestServer(t)
	_, f := newFakeZellij(map[string]string{
		"--session " + vmSession + " action list-panes": `[{"id":3,"title":"build","tab_id":0,"tab_name":"Build"},` +
			`{"id":9,"title":"docs","tab_id":7,"tab_name":"Docs"}]`,
		"--session " + vmSession + " action dump-screen":  vmDialog,
		"--session " + vmSession + " action list-clients": "CLIENT_ID\n1 term",
		"--session " + vmSession + " action new-tab":      "7\n",
	})
	z := &vmZellij{f: f}
	zz := &zellij{run: z.run, attach: f.attach}
	e.s.z, e.s.term.z = zz, zz
	// a fake /proc (the panel's fakeProc, without its Claude) with one zellij server, started when vmSession's socket
	// was made: the sampler lists that session as live and never reads the machine's real processes
	root, sock := fakeProc(t), e.s.sys.sockDir
	os.RemoveAll(filepath.Join(root, "123"))
	writeFile(t, filepath.Join(root, "stat"), statA+"btime 1790000000\n")
	writeFile(t, filepath.Join(root, "10", "stat"), "10 (zellij) S 1 1 1 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 500000 0 10 0")
	writeFile(t, filepath.Join(root, "10", "cmdline"), "zellij\x00--server\x00"+filepath.Join(sock, vmSession)+"\x00")
	writeFile(t, filepath.Join(sock, vmSession), "")
	started := time.Unix(1790000000+500000/clkTck, 0)
	os.Chtimes(filepath.Join(sock, vmSession), started, started)
	e.s.sys = newSysSampler(root)
	e.s.sys.sockDir = sock
	tok := filepath.Join(e.s.cfg.home, ".config", "control-panel", "agent-token")
	writeFile(t, tok, "contract-token\n")
	srv := httptest.NewServer(e.s.agentHandler("contract-token"))
	t.Cleanup(srv.Close)
	return &vmPanel{e: e, srv: srv, url: srv.URL, tok: tok, z: z}
}

// vmPy makes one vm_mcp call from the vm-agent checkout vm against p. code is a Python expression using the module as
// m; the answer is "OK <result>" or "REFUSED <the panel's reason>".
func vmPy(t *testing.T, vm string, p *vmPanel, code string) string {
	t.Helper()
	c := exec.Command("uv", "run", "--quiet", "--with", "mcp>=2.3,<3", "python", "-c",
		"import vm_mcp as m\ntry:\n print('OK', "+code+")\nexcept m.PanelError as e:\n print('REFUSED', e)")
	c.Dir = filepath.Join(vm, "mcp")
	c.Env = append(os.Environ(), "PANEL_AGENT_URL="+p.url, "PANEL_AGENT_TOKEN_FILE="+p.tok)
	b, _ := c.CombinedOutput()
	return strings.TrimSpace(string(b))
}
