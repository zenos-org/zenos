"""Level rooms (docs/LEVEL_ROOMS.md): an open sealed file of level N lives in a room run under the account
zenos-roomN, which no program of the person can read and which can write nowhere but its own folder.

zenos-roomd (root) uses this: it makes the room's folder under /run/zenos/rooms (0700, owned by the room's account),
puts the plaintext there, and runs the viewer in it as the room's account, inside the same sandbox as the conductor's
code (zsandbox: bubblewrap with an empty root, the system read-only, every namespace unshared so there is no network,
and the seccomp filter). The only writable places inside are the room's folder (/room) and a private /tmp in memory.
The display: the X11 socket folder, read-only, and the person's display cookie in the room's folder.
"""
import os, pwd, re, secrets, shutil, subprocess, tempfile
from pathlib import Path

try:
    from . import zsandbox
except ImportError:
    import zsandbox

ROOMS = Path(os.environ.get("ZENOS_ROOMS", "/run/zenos/rooms"))
LEVELS = (1, 2, 3, 4, 5)
FROM_LEVEL = int(os.environ.get("ZENOS_ROOM_FROM", "3"))   # from this level up, files open only in rooms
MAX_PLAIN = 256 << 20


class Refused(Exception):
    pass


def account_name(level):
    level = int(level)
    if level not in LEVELS:
        raise Refused("bad level")
    return f"zenos-room{level}"


def account(level):
    """(uid, gid) of the level's room account"""
    try:
        e = pwd.getpwnam(account_name(level))
    except KeyError:
        raise Refused(f"the room account {account_name(level)} does not exist")
    if e.pw_uid == 0 or e.pw_gid == 0:
        raise Refused("a room account must not be root")
    return e.pw_uid, e.pw_gid


def ready():
    """are all five room accounts there (the package creates them)?"""
    try:
        return all(account(n) for n in LEVELS)
    except Refused:
        return False


def safe_name(name):
    s = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "", str(name or "")).strip().lstrip(".")
    return (s or "Untitled")[:120]


class Room:
    def __init__(self, level, name):
        self.level = int(level)
        self.uid, self.gid = account(self.level)
        self.id = secrets.token_hex(8)
        self.dir = ROOMS / self.id
        self.name = safe_name(name)

    @property
    def file(self):
        return self.dir / self.name

    def make(self, data):
        if len(data) > MAX_PLAIN:
            raise Refused("too large")
        ROOMS.mkdir(parents=True, exist_ok=True)
        os.chmod(ROOMS, 0o711)                 # rooms can reach their own folder; nobody can list the others
        os.mkdir(self.dir, 0o700)
        os.chown(self.dir, self.uid, self.gid)
        fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchown(fd, self.uid, self.gid)
            os.write(fd, data)
        finally:
            os.close(fd)
        return self

    def put_cookie(self, cookie_hex, display):
        """the person's X11 cookie for this display, in an Xauthority file only the room's account can read"""
        if not re.fullmatch(r"[0-9a-f]{32}", str(cookie_hex or "")) or not re.fullmatch(r":\d{1,3}(\.\d)?", str(display)):
            raise Refused("bad display")
        num = str(display)[1:].split(".")[0].encode()
        cookie = bytes.fromhex(cookie_hex)
        name = b"MIT-MAGIC-COOKIE-1"
        host = os.uname().nodename.encode()

        def field(b):
            return len(b).to_bytes(2, "big") + b
        rec = (0x0100).to_bytes(2, "big") + field(host) + field(num) + field(name) + field(cookie)   # FamilyLocal
        p = self.dir / ".Xauthority"
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            os.fchown(fd, self.uid, self.gid)
            os.write(fd, rec)
        finally:
            os.close(fd)

    def argv(self, app, display=None, env=None):
        """bubblewrap around `app` (a list), with /room as the only writable folder"""
        bw = zsandbox.bwrap()
        if not bw:
            raise Refused("bubblewrap is not installed")
        a = [bw, "--tmpfs", "/"]
        for top in ("usr", "etc", "opt"):
            if os.path.isdir("/" + top):
                a += ["--ro-bind", "/" + top, "/" + top]
        for top in ("bin", "sbin", "lib", "lib32", "lib64", "libx32"):
            p = "/" + top
            if os.path.islink(p):
                a += ["--symlink", os.readlink(p), p]
            elif os.path.isdir(p):
                a += ["--ro-bind", p, p]
        a += ["--dev", "/dev", "--proc", "/proc", "--size", str(zsandbox.TMP_BYTES), "--tmpfs", "/tmp"]
        if os.path.isdir("/etc/zenos"):
            a += ["--tmpfs", "/etc/zenos"]
        a += ["--bind", str(self.dir), "/room"]
        if display and os.path.isdir("/tmp/.X11-unix"):
            a += ["--ro-bind", "/tmp/.X11-unix", "/tmp/.X11-unix"]
        a += ["--chdir", "/room", "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
              "--clearenv", "--setenv", "PATH", "/usr/bin:/bin", "--setenv", "HOME", "/room",
              "--setenv", "LANG", "C.UTF-8", "--setenv", "ZENOS_SEALED_LEVEL", str(self.level),
              "--setenv", "ZENOS_ROOM", "1"]
        if display:
            a += ["--setenv", "DISPLAY", str(display), "--setenv", "XAUTHORITY", "/room/.Xauthority"]
        for k, v in (env or {}).items():
            a += ["--setenv", str(k), str(v)]
        return a

    def run(self, app, display=None, env=None, timeout=None):
        """run the viewer as the room's account until it closes; returns its exit code"""
        uid, gid = self.uid, self.gid

        def drop():
            os.setgroups([])
            os.setgid(gid)
            os.setuid(uid)
            if os.getuid() != uid or os.geteuid() != uid:
                os._exit(126)
            import resource
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        with tempfile.TemporaryFile() as f:
            f.write(zsandbox.seccomp_filter())
            f.seek(0)
            fd = f.fileno()
            args = self.argv(app, display, env) + ["--seccomp", str(fd), "--"] + [str(x) for x in app]
            p = subprocess.run(args, pass_fds=(fd,), preexec_fn=drop, timeout=timeout,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return p.returncode

    def content(self):
        """the file as the viewer left it (it may have saved over it)"""
        fd = os.open(self.file, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            if os.fstat(fd).st_size > MAX_PLAIN:
                raise Refused("too large")
            with os.fdopen(fd, "rb") as f:
                fd = None
                return f.read()
        finally:
            if fd is not None:
                os.close(fd)

    def remove(self):
        shutil.rmtree(self.dir, ignore_errors=True)
