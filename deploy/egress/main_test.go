package main

import (
	"net"
	"net/http"
	"os"
	"testing"

	"github.com/sirupsen/logrus"
	acl "github.com/stripe/smokescreen/pkg/smokescreen/acl/v1"
)

func TestParseHostsRefusesAnythingButHostnames(t *testing.T) {
	hosts, err := parseHosts(" api.github.com, *.slack.com ,,GMAIL.googleapis.com")
	if err != nil {
		t.Fatal(err)
	}
	want := []string{"api.github.com", "*.slack.com", "gmail.googleapis.com"}
	if len(hosts) != len(want) {
		t.Fatalf("got %v", hosts)
	}
	for i := range want {
		if hosts[i] != want[i] {
			t.Fatalf("got %v, want %v", hosts, want)
		}
	}
	for _, bad := range []string{
		"10.0.0.1", "169.254.169.254", "api.github.com:443", "*", "*.com", "a.*.b.com",
		"https://api.github.com", "api.github.com/x", "éxample.com", "localhost", "[::1]",
	} {
		if _, err := parseHosts(bad); err == nil {
			t.Errorf("%q was accepted", bad)
		}
	}
}

func sandboxACL(t *testing.T, allow ...string) acl.Decider {
	t.Helper()
	path, err := writeACL(t.TempDir(), allow)
	if err != nil {
		t.Fatal(err)
	}
	logger := logrus.New()
	logger.SetOutput(os.Stderr)
	decider, err := acl.New(logger, acl.NewYAMLLoader(path), []string{"open", "report"})
	if err != nil {
		t.Fatal(err)
	}
	return httpsOnly{decider}
}

func decide(t *testing.T, d acl.Decider, method, hostPort, upstream string) acl.DecisionResult {
	t.Helper()
	host, _, err := net.SplitHostPort(hostPort)
	if err != nil {
		host = hostPort
	}
	req := &http.Request{Method: method, Host: hostPort}
	decision, err := d.Decide(acl.DecideArgs{
		Req: req, Service: role, Host: host, ConnectProxyHost: upstream,
	})
	if err != nil {
		t.Fatal(err)
	}
	return decision.Result
}

func TestOnlyTheSandboxsHostsOverHTTPS(t *testing.T) {
	d := sandboxACL(t, "api.github.com", "*.slack.com")
	cases := []struct {
		method, host, upstream string
		want                   acl.DecisionResult
	}{
		{"CONNECT", "api.github.com:443", "", acl.Allow},
		{"CONNECT", "files.slack.com:443", "", acl.Allow},
		{"CONNECT", "example.com:443", "", acl.Deny},                // not on the list
		{"CONNECT", "github.com:443", "", acl.Deny},                 // a sibling isn't allowed
		{"CONNECT", "api.github.com:80", "", acl.Deny},              // https only
		{"CONNECT", "api.github.com:22", "", acl.Deny},              // other protocols
		{"CONNECT", "api.github.com", "", acl.Deny},                 // no port
		{"GET", "api.github.com:443", "", acl.Deny},                 // plain HTTP proxying
		{"GET", "api.github.com", "", acl.Deny},                     //
		{"CONNECT", "api.github.com:443", "evil.example", acl.Deny}, // a further proxy
	}
	for _, c := range cases {
		if got := decide(t, d, c.method, c.host, c.upstream); got != c.want {
			t.Errorf("%s %s (upstream %q): got %v, want %v", c.method, c.host, c.upstream, got, c.want)
		}
	}
}

func TestAnEmptyAllowListAllowsNothing(t *testing.T) {
	d := sandboxACL(t)
	if got := decide(t, d, "CONNECT", "api.github.com:443", ""); got != acl.Deny {
		t.Fatalf("got %v", got)
	}
}

func TestArgumentsAlwaysDenyTheBaseRanges(t *testing.T) {
	args := arguments("172.20.0.2", "/tmp/acl.yaml", "203.0.113.0/24, ")
	count := 0
	for i, a := range args {
		if a == "--deny-range" {
			count++
			if args[i+1] == "203.0.113.0/24" {
				count += 100
			}
		}
	}
	if count != len(baseDenyRanges)+1+100 {
		t.Fatalf("deny ranges in %v", args)
	}
}

func TestPlainLinesLoseOnlyTheirTimestamp(t *testing.T) {
	got := plainLine("2026/11/19 16:27:28 [001] WARN: Error copying to client: broken pipe")
	if got != "[001] WARN: Error copying to client: broken pipe" {
		t.Fatalf("got %q", got)
	}
	if plainLine("no timestamp") != "no timestamp" {
		t.Fatal("changed a line without a timestamp")
	}
}
