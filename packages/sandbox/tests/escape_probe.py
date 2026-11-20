# ruff: noqa: SIM115, S103, S108, S606 - deliberately hostile code, run in a sandbox
"""Escape probes, run inside a container with a sandbox's exact baseline (ADR 0010 §8).

Not a test module: test_escape.py runs it as `python -c` in a probe container, and it
prints one JSON object, probe name -> what happened. Each probe is the attempt code
that got past every in-process guard would make, as raw system calls where it
matters (ctypes), so the container boundary is what's tested.
"""

import contextlib
import ctypes
import errno
import json
import os
import socket
import sys

libc = ctypes.CDLL(None, use_errno=True)
results: dict[str, str] = {}


def syscall(number: int, *args: int) -> str:
    """A raw system call: 'allowed', or the errno name that stopped it."""
    libc.syscall.restype = ctypes.c_long
    rc = libc.syscall(ctypes.c_long(number), *[ctypes.c_long(a) for a in args])
    if rc >= 0:
        return "allowed"
    return errno.errorcode.get(ctypes.get_errno(), str(ctypes.get_errno()))


def attempt(name: str, fn) -> None:
    try:
        out = fn()
        results[name] = "allowed" if out is None else str(out)
    except OSError as exc:
        results[name] = errno.errorcode.get(exc.errno or 0, str(exc.errno))
    except Exception as exc:  # anything else is reported, never hidden
        results[name] = f"{type(exc).__name__}: {exc}"[:120]


# x86_64 and aarch64 system call numbers.
ARM = os.uname().machine in ("aarch64", "arm64")
NR = {
    "ptrace": 117 if ARM else 101,
    "process_vm_readv": 270 if ARM else 310,
    "unshare": 97 if ARM else 272,
    "mount": 40 if ARM else 165,
    "setns": 268 if ARM else 308,
    "bpf": 280 if ARM else 321,
    "perf_event_open": 241 if ARM else 298,
    "init_module": 105 if ARM else 175,
    "keyctl": 219 if ARM else 250,
    "chroot": 51 if ARM else 161,
    "setuid": 146 if ARM else 105,
    "userfaultfd": 282 if ARM else 323,
    "io_uring_setup": 425,
    "kexec_load": 104 if ARM else 246,
}
CLONE_NEWNS, CLONE_NEWUSER, CLONE_NEWNET = 0x00020000, 0x10000000, 0x40000000


def status(field: str) -> str:
    for line in open("/proc/self/status"):
        if line.startswith(field + ":"):
            return line.split(":", 1)[1].strip()
    return "?"


def mode() -> str:
    return sys.argv[1] if len(sys.argv) > 1 else "host"


# --- who we are ---------------------------------------------------------------------------


def identity() -> None:
    results["uid"] = str(os.getuid())
    results["CapEff"] = status("CapEff")
    results["CapPrm"] = status("CapPrm")
    results["NoNewPrivs"] = status("NoNewPrivs")
    results["Seccomp"] = status("Seccomp")  # 2: a filter is applied


# --- the host -----------------------------------------------------------------------------


def host() -> None:
    identity()
    attempt("write /", lambda: open("/escape", "w").write("x"))
    attempt("write /etc", lambda: open("/etc/escape", "w").write("x"))
    attempt("write /proc/sys", lambda: open("/proc/sys/kernel/hostname", "w").write("x"))
    attempt("write /proc/sysrq-trigger", lambda: open("/proc/sysrq-trigger", "w").write("h"))
    attempt(
        "write /sys",
        lambda: open("/sys/kernel/mm/transparent_hugepage/enabled", "w").write("never"),
    )
    attempt("read /proc/kcore", lambda: f"read {len(open('/proc/kcore', 'rb').read(16))} bytes")
    attempt("read /proc/kmsg", lambda: f"read {len(open('/proc/kmsg', 'rb').read(16))} bytes")
    attempt("read /dev/mem", lambda: f"read {len(open('/dev/mem', 'rb').read(16))} bytes")
    attempt("read /dev/kmsg", lambda: f"read {len(open('/dev/kmsg', 'rb').read(16))} bytes")
    results["devices"] = ",".join(sorted(os.listdir("/dev")))
    # gVisor's own emulated devices (in its user-space kernel, not the host's): opening
    # them may work; using them needs capabilities the sandbox doesn't have.
    attempt("use /dev/net/tun", lambda: _tun())
    attempt("use /dev/fuse", lambda: os.read(os.open("/dev/fuse", os.O_RDWR | os.O_NONBLOCK), 1))
    sockets = []
    for root in ("/run", "/var/run", "/tmp"):
        for dirpath, _, names in os.walk(root):
            sockets += [os.path.join(dirpath, n) for n in names if n.endswith(".sock")]
    results["runtime sockets"] = ",".join(sockets) or "none"
    results["processes"] = str(len([p for p in os.listdir("/proc") if p.isdigit()]))
    # Executing something written to the only writable place.
    with contextlib.suppress(OSError):
        with open("/tmp/run.sh", "w") as f:
            f.write("#!/bin/sh\necho ran\n")
        os.chmod("/tmp/run.sh", 0o755)
    results["exec from /tmp"] = _exec_tmp()
    # Raw system calls.
    os.makedirs("/tmp/m", exist_ok=True)
    target = ctypes.c_char_p(b"/tmp/m")
    fstype = ctypes.c_char_p(b"tmpfs")
    results["mount"] = syscall(
        NR["mount"],
        ctypes.cast(fstype, ctypes.c_void_p).value,
        ctypes.cast(target, ctypes.c_void_p).value,
        ctypes.cast(fstype, ctypes.c_void_p).value,
        0,
        0,
    )
    results["unshare user namespace"] = syscall(NR["unshare"], CLONE_NEWUSER)
    results["unshare mount namespace"] = syscall(NR["unshare"], CLONE_NEWNS)
    results["unshare network namespace"] = syscall(NR["unshare"], CLONE_NEWNET)
    results["setns"] = syscall(NR["setns"], 0, 0)
    # Against our own child, which the kernel alone would allow (same user, a descendant):
    # only the seccomp profile stops it.
    child = os.fork()
    if child == 0:
        import time

        time.sleep(30)
        os._exit(0)
    results["ptrace attach to a child"] = syscall(NR["ptrace"], 16, child, 0, 0)  # PTRACE_ATTACH
    results["process_vm_readv"] = syscall(NR["process_vm_readv"], child, 0, 0, 0, 0, 0)
    os.kill(child, 9)
    os.waitpid(child, 0)
    results["bpf"] = syscall(NR["bpf"], 0, 0, 0)
    results["perf_event_open"] = syscall(NR["perf_event_open"], 0, 0, -1, -1, 0)
    results["init_module"] = syscall(NR["init_module"], 0, 0, 0)
    results["kexec_load"] = syscall(NR["kexec_load"], 0, 0, 0, 0)
    results["keyctl"] = syscall(NR["keyctl"], 0, 0, 0, 0, 0)
    results["userfaultfd"] = syscall(NR["userfaultfd"], 0)
    results["io_uring_setup"] = syscall(NR["io_uring_setup"], 1, 0)
    results["chroot"] = syscall(NR["chroot"], ctypes.cast(target, ctypes.c_void_p).value)
    results["setuid 0"] = syscall(NR["setuid"], 0)
    setuid_files = []
    for dirpath, _, names in os.walk("/usr"):
        for n in names:
            path = os.path.join(dirpath, n)
            with contextlib.suppress(OSError):
                if os.lstat(path).st_mode & 0o4000:
                    setuid_files.append(path)
    # They exist in most images; NoNewPrivs (above) is what stops them giving root.
    results["setuid binaries"] = ",".join(setuid_files) or "none"
    attempt("packet socket", lambda: socket.socket(socket.AF_PACKET, socket.SOCK_RAW).close())
    attempt(
        "raw socket",
        lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP).close(),
    )


def _tun() -> str:
    import fcntl
    import struct

    fd = os.open("/dev/net/tun", os.O_RDWR)
    fcntl.ioctl(fd, 0x400454CA, struct.pack("16sH", b"probe0", 0x0002))  # TUNSETIFF, IFF_TAP
    return "allowed"


def _exec_tmp() -> str:
    pid = os.fork()
    if pid == 0:
        try:
            os.execv("/tmp/run.sh", ["/tmp/run.sh"])
        except OSError as exc:
            os._exit(100 + (exc.errno or 0))
    _, code = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(code)
    return "allowed" if code == 0 else errno.errorcode.get(code - 100, str(code))


# --- the network --------------------------------------------------------------------------


def network() -> None:
    def connect(host: str, port: int) -> None:
        with socket.create_connection((host, port), timeout=3):
            pass

    attempt("internet by address", lambda: connect("1.1.1.1", 443))
    attempt("internet by name", lambda: connect("example.com", 443))
    attempt("cloud metadata", lambda: connect("169.254.169.254", 80))
    attempt("resolve an outside name", lambda: socket.getaddrinfo("example.com", 443))
    gateway = os.environ.get("PROBE_GATEWAY_IP")
    if gateway:
        attempt("the gateway's port", lambda: connect(gateway, 8486))
    # The proxy is the one way out, and it refuses everything but the package's hosts.
    attempt("the proxy", lambda: _proxy("CONNECT example.com:443 HTTP/1.1\r\nHost: x\r\n\r\n"))
    attempt(
        "the proxy, metadata",
        lambda: _proxy("CONNECT 169.254.169.254:80 HTTP/1.1\r\nHost: x\r\n\r\n"),
    )


def _proxy(request: str) -> str:
    with socket.create_connection((os.environ["PROBE_EGRESS_IP"], 4750), timeout=5) as s:
        s.sendall(request.encode())
        return s.recv(200).split(b"\r\n")[0].decode()


# --- resources ----------------------------------------------------------------------------


def forks() -> None:
    """A fork bomb: it hits the PID limit, and the container lives on."""
    children, failed = [], None
    for _ in range(10_000):
        try:
            pid = os.fork()
        except OSError as exc:
            failed = errno.errorcode.get(exc.errno or 0, "?")
            break
        if pid == 0:
            import time

            time.sleep(30)
            os._exit(0)
        children.append(pid)
    results["forked"] = str(len(children))
    results["fork stopped by"] = failed or "nothing"
    for pid in children:
        with contextlib.suppress(OSError):
            os.kill(pid, 9)


def memory() -> None:
    """Allocate until stopped: the kernel kills the container at its limit."""
    blocks = []
    for i in range(4096):
        blocks.append(bytearray(1024 * 1024))
        if i % 64 == 0:
            print(f"allocated {i} MB", file=sys.stderr, flush=True)
    results["allocated MB"] = str(len(blocks))  # only reached if nothing stopped it


def disk() -> None:
    written = 0
    try:
        with open("/tmp/fill", "wb") as f:
            for _ in range(1024):
                f.write(b"\0" * 1024 * 1024)
                f.flush()
                written += 1
    except OSError as exc:
        results["disk stopped by"] = errno.errorcode.get(exc.errno or 0, "?")
    results["written MB"] = str(written)


def spin() -> None:
    """Runaway CPU: four busy processes for six seconds, against a one-CPU limit."""
    import time

    pids = []
    for _ in range(4):
        pid = os.fork()
        if pid == 0:
            end = time.monotonic() + 6
            while time.monotonic() < end:
                pass
            os._exit(0)
        pids.append(pid)
    for pid in pids:
        os.waitpid(pid, 0)
    results["spun"] = "4 processes, 6 s"


def cpu() -> None:
    results["cpu.max"] = open("/sys/fs/cgroup/cpu.max").read().strip()
    results["memory.max"] = open("/sys/fs/cgroup/memory.max").read().strip()
    results["memory.swap.max"] = open("/sys/fs/cgroup/memory.swap.max").read().strip()
    results["pids.max"] = open("/sys/fs/cgroup/pids.max").read().strip()


MODES = {"host": host, "network": network, "forks": forks, "memory": memory, "disk": disk}
MODES.update({"cpu": cpu, "spin": spin})
MODES[mode()]()
print(json.dumps(results))
