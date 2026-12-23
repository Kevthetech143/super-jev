"""Warm helper for ask.py: the same ask, answered by a process that is already loaded.

Contract
  For: any caller of `ask.py --principal P [--no-auto] [--json] [--context X] [--] QUESTION`.
  In: that command line and the caller's environment, unchanged.
  Out: the same stdout, stderr and exit code as the cold path, only sooner.
  Must not: listen on the network (one unix socket in a 0700 folder, mode 0600, same user only);
    answer from a different release (the socket name carries a hash of the code); keep memory past
    MAX_RSS_MB (the memos are dropped); fail or hang an ask when the helper is missing, busy, old,
    killed or silent (the caller runs today's path itself); hold a note's text (memos keep derived
    numbers keyed by content, never an answer and never a file the secret scan held).
  Proof: skills/super-jev/tests/test_warm.py.

How it works
  The first ask runs cold and starts the helper (detached, one per release + python). The helper
  imports ask_impl once, then forks one child per ask. The child runs the ask with its output going
  to temp files; the helper sends the exit code and both streams back when the child has exited.
  A child that dies, hangs the socket or errs leaves the caller no answer, so the caller falls back.
  What a child computed that does not depend on the question (parsed index rows, per-note word
  terms) goes back to the helper as memo entries, so the next ask finds them already done.
  The helper exits after IDLE_SECS without a request, or when the code on disk no longer matches.
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

PROTOCOL = 1
IDLE_SECS = float(os.environ.get("SUPERJEV_WARM_IDLE_SECS", "600"))
MAX_RSS_MB = 380          # memos are dropped above this (the brief's ceiling is about 400 MB)
MAX_CHILDREN = 4          # more at once: the extra ask runs cold in its own process
ACK_SECS = 2.0            # the helper answers a request with an ack within this, or the caller goes cold
MEMO_MAX = 80000          # entries per memo
SPAWN_EVERY_SECS = 30     # at most one helper start per release this often
CHILD_FALLBACK_RC = 199   # a child that raised: the caller reruns today's path and shows its real error

ACTIVE = False            # True only inside a helper's ask child
_MEMOS: dict = {}
_NEW: dict = {}

HERE = Path(__file__).resolve().parent


# ---------------------------------------------------------------- memos (used by the ask's code)
class Memo:
    """A dict that is switched on only inside a helper's ask child. Off, get() misses and put() keeps nothing,
    so the cold path is exactly today's. Keys must carry every input of the value (content, never identity)."""

    def __init__(self, name: str):
        self.name = name
        self.data: dict = {}

    def get(self, key):
        return self.data.get(key) if ACTIVE else None

    def put(self, key, value):
        if ACTIVE:
            self.data[key] = value
            try:  # the copy that goes back to the helper is taken now, so a later change to `value` in this ask never travels
                _NEW.setdefault(self.name, {})[key] = pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
            except Exception:  # noqa: BLE001
                pass
        return value


def memo(name: str) -> Memo:
    m = _MEMOS.get(name)
    if m is None:
        m = _MEMOS[name] = Memo(name)
    return m


# ---------------------------------------------------------------- release signature and paths
def state_root() -> Path:
    root = os.environ.get("SUPERJEV_STATE_DIR")
    return Path(root).expanduser() if root else Path.home() / ".local/state/super-jev"


def code_signature() -> str:
    """Hash of the code and data files the ask loads, the interpreter and the env that decides which tree it reads."""
    h = hashlib.sha256()
    h.update(f"{PROTOCOL}|{sys.executable}|{sys.version}".encode())
    for k in ("SUPERJEV_STATE_DIR", "SUPERJEV_REPO", "SUPERJEV_SKILLS", "SUPERJEV_SKILL_DIR", "HOME"):
        h.update(f"|{k}={os.environ.get(k, '')}".encode())
    roots = [HERE, HERE.parents[1] / "experiments" / "verified-pointer-memory", HERE.parents[1] / "package.json"]
    for root in roots:
        try:
            files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.suffix in (".py", ".json", ".sh")
                                                      and "tests" not in p.parts and "__pycache__" not in p.parts)
        except OSError:
            files = []
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            h.update(f"{p}:{st.st_mtime_ns}:{st.st_size}".encode())
    return h.hexdigest()[:12]


def sock_dir() -> Path | None:
    for base in (state_root(), Path(os.environ.get("TMPDIR") or "/tmp")):
        d = base / "warm"
        if len(str(d / "w-000000000000.sock")) < 100:
            return d
    return None


def _secure_dir(d: Path, create: bool) -> bool:
    try:
        if create:
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(d)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not (st.st_mode & 0o077)


# ---------------------------------------------------------------- the caller's side
def eligible(args: list) -> bool:
    """Only a plain question: leading --principal X / --no-auto / --json / --context X / --, then words."""
    i, n, seen_q = 0, len(args), False
    while i < n:
        a = args[i]
        if a in ("--principal", "--context"):
            if i + 1 >= n or args[i + 1].startswith("--"):
                return False
            i += 2
        elif a in ("--no-auto", "--json"):
            i += 1
        elif a == "--":
            return i + 1 < n
        elif a.startswith("--"):
            return False
        else:
            seen_q = True
            break
    return seen_q


def _recv_line(sock: socket.socket, limit: float | None) -> bytes | None:
    sock.settimeout(limit)
    buf = b""
    try:
        while not buf.endswith(b"\n"):
            chunk = sock.recv(1)
            if not chunk:
                return None
            buf += chunk
    except (OSError, socket.timeout):
        return None
    return buf


def _recv_exact(sock: socket.socket, n: int) -> bytes | None:
    sock.settimeout(None)
    parts, got = [], 0
    try:
        while got < n:
            chunk = sock.recv(min(1 << 20, n - got))
            if not chunk:
                return None
            parts.append(chunk)
            got += len(chunk)
    except OSError:
        return None
    return b"".join(parts)


def try_warm(args: list):
    """The exit code when the helper answered this ask, else None (run today's path). Never raises."""
    try:
        if os.environ.get("SUPERJEV_WARM", "1").strip().lower() in ("0", "off", "false", "no") or ACTIVE:
            return None
        if not eligible(args):
            return None
        d = sock_dir()
        if d is None or not _secure_dir(d, create=False):
            _spawn_helper(code_signature())
            return None
        sig = code_signature()
        path = str(d / f"w-{sig}.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(0.5)
        try:
            s.connect(path)
        except OSError:
            s.close()
            _spawn_helper(sig)
            return None
        req = json.dumps({"v": PROTOCOL, "sig": sig, "argv": sys.argv, "env": dict(os.environ), "cwd": os.getcwd()}).encode() + b"\n"
        s.settimeout(ACK_SECS)
        s.sendall(req)
        ack = _recv_line(s, ACK_SECS)
        if not ack or json.loads(ack).get("ack") != "ok":
            s.close()
            return None
        head = _recv_line(s, None)
        if not head:
            s.close()
            return None
        h = json.loads(head)
        if h.get("fallback"):
            s.close()
            return None
        err = _recv_exact(s, int(h["err"]))
        out = _recv_exact(s, int(h["out"]))
        s.close()
        if err is None or out is None:
            return None
        for stream, data in ((sys.stderr, err), (sys.stdout, out)):
            if data:
                stream.flush()
                stream.buffer.write(data)
                stream.buffer.flush()
        return int(h["rc"])
    except Exception:  # noqa: BLE001 -- any trouble with the helper is today's path
        return None


def _spawn_helper(sig: str) -> None:
    try:
        d = sock_dir()
        if d is None or not _secure_dir(d, create=True):
            return
        stamp = d / f"w-{sig}.spawn"
        try:
            if time.time() - stamp.stat().st_mtime < SPAWN_EVERY_SECS:
                return
        except OSError:
            pass
        stamp.touch()
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
                         env={**os.environ, "SUPERJEV_WARM": "1"})
    except Exception:  # noqa: BLE001
        pass


# ---------------------------------------------------------------- the helper's side
def _rss_mb() -> float:
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, timeout=2).stdout
        return int(out.strip()) / 1024
    except Exception:  # noqa: BLE001
        return 0.0


def _run_child(req: dict, out_fd: int, err_fd: int, memo_fd: int) -> None:
    """In the forked child: run the ask like a fresh process would, then exit with its code."""
    global ACTIVE
    rc = 0
    try:
        os.setsid()
        os.dup2(out_fd, 1)
        os.dup2(err_fd, 2)
        devnull = os.open(os.devnull, os.O_RDONLY)
        os.dup2(devnull, 0)
        for fd in (out_fd, err_fd, devnull):
            if fd > 2:
                os.close(fd)
        import io
        enc = sys.__stdout__.encoding if sys.__stdout__ else "utf-8"
        sys.stdout = io.TextIOWrapper(io.FileIO(1, "w", closefd=False), encoding=enc, errors="strict", write_through=False)
        sys.stderr = io.TextIOWrapper(io.FileIO(2, "w", closefd=False), encoding=enc, errors="backslashreplace", write_through=True)
        sys.stdin = io.TextIOWrapper(io.FileIO(0, "r", closefd=False))
        os.environ.clear()
        os.environ.update(req["env"])
        os.environ["SUPERJEV_WARM"] = "0"          # the child never asks a helper itself
        try:
            os.chdir(req["cwd"])
        except OSError:
            pass
        sys.argv = list(req["argv"])
        ACTIVE = True
        _NEW.clear()
        import ask_impl
        try:
            rc = ask_impl.main()
        except SystemExit as e:
            code = e.code
            if code is None:
                rc = 0
            elif isinstance(code, int):
                rc = code
            else:
                print(code, file=sys.stderr)
                rc = 1
        try:
            import threading
            threading._shutdown()                   # non-daemon threads finish, as at a normal exit
        except Exception:  # noqa: BLE001
            pass
        try:
            import atexit
            atexit._run_exitfuncs()
        except Exception:  # noqa: BLE001
            pass
        for st in (sys.stdout, sys.stderr):
            try:
                st.flush()
            except Exception:  # noqa: BLE001
                pass
        try:
            blob = pickle.dumps(_NEW, protocol=pickle.HIGHEST_PROTOCOL)
            mv = memoryview(blob)
            while mv:
                mv = mv[os.write(memo_fd, mv):]
        except Exception:  # noqa: BLE001
            pass
        os.close(memo_fd)
    except BaseException:  # noqa: BLE001
        import traceback
        try:
            traceback.print_exc(file=sys.__stderr__)
        except Exception:  # noqa: BLE001
            pass
        rc = CHILD_FALLBACK_RC
    finally:
        os._exit(rc & 0xFF if isinstance(rc, int) else 1)


def _dbg(msg: str) -> None:
    if os.environ.get("SUPERJEV_WARM_DEBUG"):
        with open(os.environ["SUPERJEV_WARM_DEBUG"], "a") as f:
            f.write(f"{time.time():.2f} {os.getpid()} {msg}\n")


class Helper:
    def __init__(self, sig: str, d: Path):
        self.sig, self.dir = sig, d
        self.path = d / f"w-{sig}.sock"
        self.children: dict = {}      # pid -> (conn, out_file, err_file)
        self.merging: dict = {}       # read fd -> bytearray
        self.last = time.time()
        self.checked = time.time()
        self.wake_r, wake_w = os.pipe()           # a finished child wakes the loop at once (select would otherwise sleep a second)
        os.set_blocking(self.wake_r, False)
        os.set_blocking(wake_w, False)
        signal.set_wakeup_fd(wake_w)
        signal.signal(signal.SIGCHLD, lambda *_: None)

    def listen(self) -> bool:
        import fcntl
        lock = open(self.dir / f"w-{self.sig}.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False                          # a helper for this release is already up
        self._lock = lock
        try:
            self.path.unlink()
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)
        try:
            srv.bind(str(self.path))
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        srv.listen(8)
        self.srv = srv
        return True

    def serve(self) -> None:
        import ask_impl  # noqa: F401 -- loaded once; every child inherits it
        while True:
            fds = [self.srv, self.wake_r] + [fd for fd in self.merging]
            r, _, _ = select.select(fds, [], [], 1.0)
            for x in r:
                if x is self.srv:
                    try:
                        conn, _ = self.srv.accept()
                    except OSError:
                        continue
                    self.last = time.time()
                    self.handle(conn)
                elif x == self.wake_r:
                    try:
                        os.read(self.wake_r, 4096)
                    except OSError:
                        pass
                else:
                    self.read_memo(x)
            self.reap()
            now = time.time()
            if now - self.checked > 15:
                self.checked = now
                if code_signature() != self.sig or not self.path.exists():
                    break                          # the release changed under us: a new helper takes over
            if not self.children and not self.merging and now - self.last > IDLE_SECS:
                break
        self.close()

    def handle(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(2.0)
            buf = b""
            while not buf.endswith(b"\n") and len(buf) < (8 << 20):
                chunk = conn.recv(65536)
                if not chunk:
                    conn.close()
                    return
                buf += chunk
            req = json.loads(buf)
            if req.get("v") != PROTOCOL or req.get("sig") != self.sig or len(self.children) >= MAX_CHILDREN:
                conn.close()                       # old, foreign or busy: the caller goes cold
                return
            conn.sendall(b'{"ack":"ok"}\n')
        except Exception:  # noqa: BLE001
            try:
                conn.close()
            except OSError:
                pass
            return
        import tempfile
        out_f, err_f = tempfile.TemporaryFile(), tempfile.TemporaryFile()
        rfd, wfd = os.pipe()
        _dbg("fork")
        pid = os.fork()
        if pid == 0:
            try:
                self.srv.close()
                conn.close()
                os.close(rfd)
                for fd in list(self.merging):
                    os.close(fd)
            except OSError:
                pass
            _run_child(req, out_f.fileno(), err_f.fileno(), wfd)
        os.close(wfd)
        os.set_blocking(rfd, False)
        self.merging[rfd] = bytearray()
        self.children[pid] = (conn, out_f, err_f)

    def read_memo(self, fd: int) -> None:
        try:
            chunk = os.read(fd, 1 << 20)
        except BlockingIOError:
            return
        except OSError:
            chunk = b""
        if chunk:
            self.merging[fd].extend(chunk)
            return
        blob = bytes(self.merging.pop(fd))
        os.close(fd)
        _dbg(f"merge start {len(blob)} bytes")
        if blob:
            try:
                for name, entries in pickle.loads(blob).items():
                    m = memo(name)
                    if len(m.data) + len(entries) > MEMO_MAX:
                        m.data.clear()
                    m.data.update({k: pickle.loads(v) for k, v in entries.items()})
            except Exception:  # noqa: BLE001
                pass
            rss = _rss_mb()
            _dbg(f"merge done rss={rss:.0f}MB sizes={ {n: len(m.data) for n, m in _MEMOS.items()} }")
            if rss > MAX_RSS_MB:
                for m in _MEMOS.values():
                    m.data.clear()

    def reap(self) -> None:
        for pid in list(self.children):
            try:
                got, status = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                got, status = pid, -1
            if not got:
                continue
            conn, out_f, err_f = self.children.pop(pid)
            self.last = time.time()
            try:
                rc = os.waitstatus_to_exitcode(status) if status != -1 else -1
                if rc < 0 or rc == CHILD_FALLBACK_RC:
                    conn.sendall(b'{"fallback":1}\n')
                else:
                    out_f.seek(0)
                    err_f.seek(0)
                    out, err = out_f.read(), err_f.read()
                    conn.sendall(json.dumps({"rc": rc, "out": len(out), "err": len(err)}).encode() + b"\n" + err + out)
            except Exception:  # noqa: BLE001
                pass
            finally:
                for f in (conn, out_f, err_f):
                    try:
                        f.close()
                    except Exception:  # noqa: BLE001
                        pass

    def close(self) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass
        for pid in list(self.children):
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


def serve_main() -> int:
    sig = code_signature()
    d = sock_dir()
    if d is None or not _secure_dir(d, create=True):
        return 1
    os.chdir("/")
    h = Helper(sig, d)
    if not h.listen():
        return 0
    h.serve()
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        sys.path.insert(0, str(HERE))
        import warm as _w  # the one module object the ask's code imports too: its memos and flag are shared
        sys.exit(_w.serve_main())
