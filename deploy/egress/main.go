// Command egress is a sandbox's egress proxy (ADR 0010 §6, #114).
//
// It is Smokescreen (Stripe, MIT), unmodified, used as a library the way its README
// describes, and configured for exactly one sandbox. The launcher starts one next to
// each sandbox, on that sandbox's internal network (as "egress") and on the shared
// egress network, so the proxy knows which sandbox is asking by where the connection
// comes from: no credential the sandbox's code could leak or choose.
//
// What this adds to Smokescreen:
//
//   - The allow-list is the sandbox's, from EGRESS_ALLOW (its catalog egress hosts).
//     Nothing else is allowed, and Smokescreen's "open" and "report" policies are off.
//   - HTTPS only: a CONNECT to port 443, nothing else. Plain HTTP proxying, other
//     ports and client-chosen upstream proxies are refused.
//   - Every log line names the sandbox, tenant and execution. Smokescreen logs the
//     requested host and its decision, never request contents (it doesn't intercept
//     TLS, so it never sees them).
//
// Smokescreen itself refuses private, loopback, link-local (and so cloud metadata),
// CGNAT and IPv4-embedding IPv6 addresses after resolving DNS, and connects to the
// address it checked, so DNS rebinding can't swap it. EGRESS_DENY_RANGES adds more
// (the platform's own public addresses, say).
package main

import (
	"bufio"
	"errors"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/sirupsen/logrus"
	"github.com/stripe/smokescreen/cmd"
	"github.com/stripe/smokescreen/pkg/smokescreen"
	acl "github.com/stripe/smokescreen/pkg/smokescreen/acl/v1"
)

const (
	port = "4750"
	role = "sandbox"
)

// Always refused, beyond Smokescreen's own rules: "this network", the IETF protocol
// block, benchmarking, reserved and the NAT64 local-use prefix.
var baseDenyRanges = []string{
	"0.0.0.0/8", "192.0.0.0/24", "198.18.0.0/15", "240.0.0.0/4", "64:ff9b:1::/48",
}

// A hostname in Punycode, optionally with one leading "*." (Smokescreen's glob form).
var hostPattern = regexp.MustCompile(`^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$`)

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "egress:", err)
		os.Exit(1)
	}
}

func run() error {
	if len(os.Args) > 1 { // --version or --help: Smokescreen answers, nothing starts
		_, err := cmd.NewConfiguration(os.Args, nil)
		return err
	}
	allow, err := parseHosts(os.Getenv("EGRESS_ALLOW"))
	if err != nil {
		return err
	}
	aclFile, err := writeACL(os.TempDir(), allow)
	if err != nil {
		return err
	}
	ip, err := listenAddress(envOr("EGRESS_LISTEN", "egress"), 10*time.Second)
	if err != nil {
		return err
	}
	logger := logrus.StandardLogger() // Smokescreen logs some lines to it directly
	logger.Formatter = &logrus.JSONFormatter{}
	if err := jsonStderr(logger); err != nil {
		return err
	}
	logger.AddHook(fields{
		"sandbox_id":   os.Getenv("EGRESS_SANDBOX_ID"),
		"tenant_id":    os.Getenv("EGRESS_TENANT_ID"),
		"execution_id": os.Getenv("EGRESS_EXECUTION_ID"),
	})
	conf, err := cmd.NewConfiguration(arguments(ip, aclFile, os.Getenv("EGRESS_DENY_RANGES")), logger)
	if err != nil {
		return fmt.Errorf("configuration: %w", err)
	}
	if conf == nil {
		return errors.New("no configuration")
	}
	conf.RoleFromRequest = func(*http.Request) (string, error) { return role, nil }
	conf.EgressACL = httpsOnly{conf.EgressACL}
	log.SetOutput(&smokescreen.Log2LogrusWriter{Entry: conf.Log.WithField("stdlog", "1")})
	log.SetFlags(0)
	conf.Log.WithField("allow", allow).Info("egress proxy for one sandbox")
	smokescreen.StartWithConfig(conf, nil)
	return nil
}

func envOr(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

// parseHosts reads a comma-separated allow-list. Anything that isn't a plain hostname
// (an address, a port, a path, a wider glob) is an error, not something to skip.
func parseHosts(value string) ([]string, error) {
	hosts := []string{}
	for _, raw := range strings.Split(value, ",") {
		host := strings.ToLower(strings.TrimSpace(raw))
		if host == "" {
			continue
		}
		if !hostPattern.MatchString(host) || len(host) > 253 {
			return nil, fmt.Errorf("not an allowed host: %q", raw)
		}
		hosts = append(hosts, host)
	}
	return hosts, nil
}

// writeACL writes the sandbox's ACL: its hosts, enforced; everything else denied.
func writeACL(dir string, allow []string) (string, error) {
	var b strings.Builder
	b.WriteString("version: v1\nservices:\n")
	fmt.Fprintf(&b, "  - name: %s\n    project: sandbox\n    action: enforce\n    allowed_domains:", role)
	if len(allow) == 0 {
		b.WriteString(" []\n")
	} else {
		b.WriteString("\n")
		for _, host := range allow {
			fmt.Fprintf(&b, "      - %q\n", host)
		}
	}
	b.WriteString("default:\n  project: none\n  action: enforce\n  allowed_domains: []\n")
	path := filepath.Join(dir, "egress-acl.yaml")
	if err := os.WriteFile(path, []byte(b.String()), 0o400); err != nil {
		return "", fmt.Errorf("writing the ACL: %w", err)
	}
	return path, nil
}

// listenAddress is this proxy's address on its sandbox's network: the address its
// "egress" alias resolves to there. It listens only there, not on the egress network,
// so other proxies and hosts on that network can't use it.
func listenAddress(name string, wait time.Duration) (string, error) {
	if ip := net.ParseIP(name); ip != nil {
		return ip.String(), nil
	}
	deadline := time.Now().Add(wait)
	for {
		ips, err := net.LookupIP(name)
		for _, ip := range ips {
			if ip.To4() != nil {
				return ip.String(), nil
			}
		}
		if time.Now().After(deadline) {
			if err == nil {
				err = errors.New("no IPv4 address")
			}
			return "", fmt.Errorf("resolving the listen name %q: %w", name, err)
		}
		time.Sleep(100 * time.Millisecond)
	}
}

func arguments(ip, aclFile, extraDeny string) []string {
	args := []string{
		"egress",
		"--listen-ip", ip,
		"--listen-port", port,
		"--egress-acl-file", aclFile,
		"--disable-acl-policy-action", "open",
		"--disable-acl-policy-action", "report",
		"--max-concurrent-connect-tunnels", "64",
		"--max-concurrent-requests", "64",
	}
	for _, r := range baseDenyRanges {
		args = append(args, "--deny-range", r)
	}
	for _, r := range strings.Split(extraDeny, ",") {
		if r = strings.TrimSpace(r); r != "" {
			args = append(args, "--deny-range", r)
		}
	}
	return args
}

// httpsOnly refuses anything but a CONNECT to port 443, then asks the sandbox's ACL.
type httpsOnly struct{ inner acl.Decider }

func (h httpsOnly) Decide(args acl.DecideArgs) (acl.Decision, error) {
	deny := func(reason string) (acl.Decision, error) {
		return acl.Decision{Result: acl.Deny, Reason: reason, Project: "sandbox"}, nil
	}
	switch {
	case args.Req == nil || args.Req.Method != http.MethodConnect || args.ConnectReq != nil:
		return deny("https only: plain HTTP proxying is refused")
	case args.ConnectProxyHost != "":
		return deny("a further proxy is refused")
	}
	if _, p, err := net.SplitHostPort(args.Req.Host); err != nil || p != "443" {
		return deny("https only: only port 443 is allowed")
	}
	if h.inner == nil {
		return deny("no ACL is configured")
	}
	return h.inner.Decide(args)
}

// jsonStderr keeps the log one JSON object per line, each with the sandbox's IDs.
// goproxy, inside Smokescreen, writes its own plain-text warnings to os.Stderr (a
// client that hung up, a dial error: hosts and errors, never contents). os.Stderr
// becomes a pipe before Smokescreen starts, and each plain line is logged as an entry.
func jsonStderr(logger *logrus.Logger) error {
	original := os.Stderr
	r, w, err := os.Pipe()
	if err != nil {
		return err
	}
	logger.Out = original
	os.Stderr = w
	go func() {
		scanner := bufio.NewScanner(r)
		scanner.Buffer(make([]byte, 64*1024), 64*1024)
		for scanner.Scan() {
			line := strings.TrimSpace(scanner.Text())
			if line != "" {
				logger.WithField("source", "goproxy").Warn(plainLine(line))
			}
		}
	}()
	return nil
}

// plainLine drops the standard logger's date and time: the entry has its own.
func plainLine(line string) string {
	if len(line) > 20 && line[4] == '/' && line[7] == '/' && line[10] == ' ' {
		return line[20:]
	}
	return line
}

// fields adds the sandbox's IDs to every log line.
type fields logrus.Fields

func (fields) Levels() []logrus.Level { return logrus.AllLevels }

func (f fields) Fire(entry *logrus.Entry) error {
	for k, v := range f {
		if _, set := entry.Data[k]; !set {
			entry.Data[k] = v
		}
	}
	return nil
}
