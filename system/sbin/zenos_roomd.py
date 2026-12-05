#!/usr/bin/env python3
"""zenos-roomd: opens sealed files of L3 and above in level rooms (docs/LEVEL_ROOMS.md).

The person's session (zenos.py) connects to /run/zenos/roomd.sock and passes the sealed file as an open file
descriptor (SCM_RIGHTS) with one JSON line: {"op": "open", "display": ":0", "cookie": "<hex>", "grant": ...}.
The caller is identified by SO_PEERCRED. roomd reads the sealed file from the descriptor (so the caller must have
been able to open it), asks the key service for the plaintext on the caller's behalf (zenos-keyd "room-open": the
same checks as opening it yourself: clearance or grant, a halted PC, the key service), puts it in a room for the
file's level and runs the file's viewer there as that level's account. The plaintext never passes through the
person's account. When the viewer closes, a changed file is sealed again at the same level (zenos-keyd "room-seal")
and the sealed file is sent back to the caller to write in place of the old one. The room is then removed.

Protocol answer: {"ok": true, "changed": bool, "blob": base64 of the new sealed file (when changed)} or
{"ok": false, "error", "message"}.
"""
import array, base64, json, os, pwd, socket, struct, sys, threading, time
from pathlib import Path

for _p in ("/usr/lib/zenos", str(Path(__file__).resolve().parent.parent / "lib")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)
import zroom                                                          # noqa: E402

SOCK = os.environ.get("ZENOS_ROOMD_SOCK", "/run/zenos/roomd.sock")
KEYD_SOCK = os.environ.get("ZENOS_KEYD_SOCK", "/run/zenos/keyd.sock")
LOG = Path(os.environ.get("ZENOS_ROOMD_LOG", "/var/log/zenos/roomd.jsonl"))
BIN = Path(os.environ.get("ZENOS_BIN", "/usr/share/zenos/bin"))
OFFICE_WINDOW = "/usr/bin/zenos-office"
MAX_SEALED = 96 << 20
MAX_ROOMS_PER_USER = 8

TEXT_VIEW = "zenos_textview.py"
MEDIA = {**{e: "zenos-images.sh" for e in (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".svg", ".avif", ".tif", ".tiff")},
         **{e: "zenos-video.sh" for e in (".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".ogv", ".mpg", ".mpeg", ".ts")},
         ".pdf": "zenos-pdf.sh"}
OFFICE = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".doc", ".xls", ".ppt", ".docm", ".xlsm", ".pptm"}

open_rooms, lock = {}, threading.Lock()


def log(**kw):
    kw = {"t": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **kw}
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps(kw, ensure_ascii=False) + "\n")
    except OSError:
        pass
    print(json.dumps(kw, ensure_ascii=False), flush=True)


def keyd(msg):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(120)
    s.connect(KEYD_SOCK)
    s.sendall((json.dumps(msg) + "\n").encode())
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(1 << 20)
        if not chunk:
            break
        buf += chunk
    s.close()
    return json.loads(buf or b"{}")


def app_for(name, path_in_room, level):
    """the viewer for a file, as the argv to run inside the room (paths as the room sees them)"""
    ext = Path(name).suffix.lower()
    if ext in OFFICE:
        if os.path.exists(OFFICE_WINDOW):
            return [OFFICE_WINDOW, path_in_room, "--level", str(level)], True
        raise zroom.Refused("the office window is not installed")
    if ext in MEDIA:
        return [str(BIN / MEDIA[ext]), path_in_room], False
    title = f"ZENOS · L{level} · {name}"
    return ["/usr/bin/python3", "-I", str(BIN / TEXT_VIEW), title, path_in_room], False


def read_fd(fd):
    st = os.fstat(fd)
    if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > MAX_SEALED:
        raise zroom.Refused("not a sealed file")
    os.lseek(fd, 0, os.SEEK_SET)
    out = b""
    while len(out) <= MAX_SEALED:
        b = os.read(fd, 1 << 20)
        if not b:
            break
        out += b
    return out


def handle(msg, uid, fd):
    if msg.get("op") != "open":
        return {"ok": False, "error": "unknown op"}
    if uid == 0:
        return {"ok": False, "error": "root", "message": "Root does not open sealed files."}
    try:
        user = pwd.getpwuid(uid).pw_name
    except KeyError:
        return {"ok": False, "error": "user"}
    with lock:
        if sum(1 for r in open_rooms.values() if r["uid"] == uid) >= MAX_ROOMS_PER_USER:
            return {"ok": False, "error": "busy", "message": "Too many sealed files are open. Close one first."}
    try:
        blob = read_fd(fd)
    except (OSError, zroom.Refused):
        return {"ok": False, "error": "file", "message": "The file could not be read."}
    ans = keyd({"op": "room-open", "for_uid": uid, "blob": base64.b64encode(blob).decode(), "grant": msg.get("grant"),
                "presence": msg.get("presence")})
    if not ans.get("ok"):
        return {k: v for k, v in ans.items() if k in ("ok", "error", "message", "challenge", "confirm_sent", "fid")}
    h = ans["header"]
    level, name = int(h["level"]), str(h.get("name") or "Untitled")
    data = base64.b64decode(ans["data"])
    ans = None
    room = zroom.Room(level, name)
    try:
        room.make(data)
        display = msg.get("display")
        if display:
            room.put_cookie(msg.get("cookie"), display)
        argv, editable = app_for(room.name, "/room/" + room.name, level)
        with lock:
            open_rooms[room.id] = {"uid": uid, "level": level, "t": time.time()}
        log(event="room-open", user=user, level=level, room=room.id, account=zroom.account_name(level),
            app=os.path.basename(argv[0]) if argv[0] != "/usr/bin/python3" else TEXT_VIEW)
        rc = room.run(argv, display=display)
        new = room.content() if editable else data
        out = {"ok": True, "changed": False}
        if new != data:
            sealed = keyd({"op": "room-seal", "for_uid": uid, "level": level, "name": name,
                           "data": base64.b64encode(new).decode()})
            if not sealed.get("ok"):
                log(event="room-save-refused", user=user, level=level, room=room.id, error=sealed.get("error"))
                return {"ok": False, "error": "seal", "message": sealed.get("message") or "The changes could not be sealed."}
            out.update(changed=True, blob=sealed["blob"])
        log(event="room-close", user=user, level=level, room=room.id, exit=rc, changed=out["changed"])
        return out
    except zroom.Refused as e:
        log(event="room-refused", user=user, level=level, reason=str(e))
        return {"ok": False, "error": "room", "message": f"The room could not be opened: {e}."}
    finally:
        data = None
        room.remove()
        with lock:
            open_rooms.pop(room.id, None)


def recv_with_fd(c):
    """one JSON line and at most one file descriptor"""
    fds, buf = array.array("i"), b""
    while not buf.endswith(b"\n") and len(buf) < 65536:
        msg, anc, flags, _ = c.recvmsg(65536, socket.CMSG_SPACE(struct.calcsize("i")))
        if not msg:
            break
        buf += msg
        for level, kind, d in anc:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                fds.frombytes(d[:len(d) - (len(d) % fds.itemsize)])
    return json.loads(buf or b"{}"), list(fds)


def client(c):
    fds = []
    try:
        pid, uid, gid = struct.unpack("3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
        c.settimeout(30)
        msg, fds = recv_with_fd(c)
        c.settimeout(None)                     # the answer comes when the viewer closes
        out = handle(msg, uid, fds[0]) if len(fds) == 1 else {"ok": False, "error": "file"}
    except Exception as e:
        out = {"ok": False, "error": "bad request", "message": str(e)[:120]}
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
    try:
        c.sendall((json.dumps(out) + "\n").encode())
    except OSError:
        pass
    c.close()


def serve():
    if not zroom.ready():
        log(event="roomd-start", state="no room accounts")
        sys.exit("The room accounts zenos-room1 to zenos-room5 do not exist (systemd-sysusers creates them).")
    os.makedirs(os.path.dirname(SOCK), exist_ok=True)
    try:
        os.unlink(SOCK)
    except OSError:
        pass
    zroom.ROOMS.mkdir(parents=True, exist_ok=True)
    for old in zroom.ROOMS.iterdir():          # rooms left by a crash: their plaintext goes now
        import shutil
        shutil.rmtree(old, ignore_errors=True)
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.bind(SOCK)
    os.chmod(SOCK, 0o666)                      # anyone may ask; what they get depends on who they are
    s.listen(16)
    log(event="roomd-start", state="on", from_level=zroom.FROM_LEVEL)
    while True:
        c, _ = s.accept()
        threading.Thread(target=client, args=(c,), daemon=True).start()


if __name__ == "__main__":
    serve()
