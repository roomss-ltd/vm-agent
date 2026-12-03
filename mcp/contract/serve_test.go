package main

// A disposable panel for a smoke run against a real Hermes (mcp/contract/hermes-smoke.sh): the panel's real agent API
// on an isolated home, fake zellij (helpers_test.go). It never touches a live panel, its state or zellij.

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// TestVMAgentServe serves the disposable panel and writes <dir>/panel.env (PANEL_AGENT_URL, PANEL_AGENT_TOKEN_FILE,
// SMOKE_SESSION, SMOKE_PANE). With VM_AGENT_SERVE=<dir> (hermes-smoke.sh) it serves until <dir>/stop exists or 15
// minutes pass, then writes what was typed into the fake panes to <dir>/typed-after.txt. Without it, under run.sh, it
// checks itself instead: the vm_mcp call the smoke script asks Hermes for (pane_send) reaches the fake pane.
func TestVMAgentServe(t *testing.T) {
	dir, vm := os.Getenv("VM_AGENT_SERVE"), os.Getenv("VM_AGENT_DIR")
	if dir == "" && vm == "" {
		t.Skip("VM_AGENT_SERVE: where to write panel.env (or VM_AGENT_DIR: a vm-agent checkout, for the self-check)")
	}
	self := dir == ""
	if self {
		dir = t.TempDir()
	}
	p := newVMPanel(t)
	writeFile(t, filepath.Join(dir, "panel.env"), fmt.Sprintf("PANEL_AGENT_URL=%s\nPANEL_AGENT_TOKEN_FILE=%s\nSMOKE_SESSION=%s\nSMOKE_PANE=3\n",
		p.url, p.tok, vmSession))
	if self {
		if out := vmPy(t, vm, p, "m.pane_send('"+vmSession+"', 3, 'hello from the smoke test')"); out != "OK sent to "+vmSession+":3" {
			t.Fatalf("pane_send through the disposable panel: %s", out)
		}
		writeFile(t, filepath.Join(dir, "stop"), "")
	}
	for end := time.Now().Add(15 * time.Minute); time.Now().Before(end); time.Sleep(200 * time.Millisecond) {
		if _, err := os.Stat(filepath.Join(dir, "stop")); err == nil {
			break
		}
	}
	p.srv.Close() // waits for the requests in flight, so the calls read below are all of them
	typed := strings.Join(p.z.calls(), "\n")
	writeFile(t, filepath.Join(dir, "typed-after.txt"), typed+"\n")
	if self {
		if !strings.Contains(typed, "paste --pane-id terminal_3 -- hello from the smoke test") {
			t.Fatalf("the text never reached the fake pane; zellij calls:\n%s", typed)
		}
		t.Log("SCENARIO ok: S1 the disposable panel serves vm_mcp (pane_send typed into the fake pane)")
	}
}
