"""Level rooms (docs/LEVEL_ROOMS.md): from L3 up the key service gives plaintext only into a room, never to the
person's own programs; only the room service (root) can ask for a room; a room's plaintext belongs to the room's
account and its viewer can write nowhere but the room. The parts that switch accounts need root and bubblewrap."""
import os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "../system/lib"))
sys.path.insert(0, os.path.join(HERE, "../system/sbin"))
import zroom                                                              # noqa: E402

try:
    import zenos_keyd as K                                                # noqa: E402
except Exception as e:                                                    # pragma: no cover
    K, KEYD_ERR = None, e


@unittest.skipIf(K is None, "zenos_keyd cannot be imported here")
class KeyServiceGate(unittest.TestCase):
    def blob_at(self, level):
        return mock.patch.object(K, "parse_verify", lambda blob: ({"level": level, "name": "plan.txt"}, b"{}", b"ct"))

    def test_l3_and_up_only_in_a_room(self):
        with self.blob_at(3), mock.patch.object(K, "rooms_ready", lambda: True), mock.patch.object(K, "log"):
            out = K.handle({"op": "open", "blob": ""}, 1000)
        self.assertEqual(out["error"], "room")

    def test_below_the_room_level_and_verify_are_unchanged(self):
        with self.blob_at(3), mock.patch.object(K, "rooms_ready", lambda: True), mock.patch.object(K, "log"):
            self.assertTrue(K.handle({"op": "verify", "blob": ""}, 1000)["ok"])
        with self.blob_at(2), mock.patch.object(K, "rooms_ready", lambda: True), mock.patch.object(K, "log"), \
                mock.patch.object(K.zdecide, "open_file", lambda *a: (False, None, "level")), \
                mock.patch.object(K, "clearance", lambda u: 1):
            self.assertEqual(K.handle({"op": "open", "blob": ""}, 1000)["error"], "level")   # the usual decision

    def test_without_room_accounts_files_open_as_before(self):
        with self.blob_at(3), mock.patch.object(K, "rooms_ready", lambda: False), mock.patch.object(K, "log"), \
                mock.patch.object(K.zdecide, "open_file", lambda *a: (False, None, "level")), \
                mock.patch.object(K, "clearance", lambda u: 1):
            self.assertEqual(K.handle({"op": "open", "blob": ""}, 1000)["error"], "level")

    def test_only_root_asks_for_a_room(self):
        self.assertEqual(K.handle({"op": "room-open", "for_uid": 1000, "blob": ""}, 1000)["error"], "room")
        self.assertEqual(K.handle({"op": "room-seal", "for_uid": 1000, "level": 3, "data": ""}, 1000)["error"], "room")
        self.assertEqual(K.handle({"op": "room-open", "for_uid": 0, "blob": ""}, 0)["error"], "bad request")

    def test_room_open_skips_only_the_room_gate(self):
        seen = {}

        def decide(user, cl, level, fh, stopped, roster, grant):
            seen["user"] = user
            return False, None, "level"
        with self.blob_at(4), mock.patch.object(K, "rooms_ready", lambda: True), mock.patch.object(K, "log"), \
                mock.patch.object(K.zdecide, "open_file", decide), mock.patch.object(K, "clearance", lambda u: 1):
            out = K.handle({"op": "room-open", "for_uid": os.getuid() or 65534, "blob": ""}, 0)
        self.assertEqual(out["error"], "level")                         # the person's own clearance decides
        self.assertIn("user", seen)


@unittest.skipUnless(os.geteuid() == 0 and zroom.zsandbox.bwrap(), "needs root and bubblewrap")
class RoomAccount(unittest.TestCase):
    ROOM_UID = 65534                                                     # nobody, standing in for zenos-room3

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="zenos-rooms-"))
        os.chmod(self.base, 0o755)
        self.p = [mock.patch.object(zroom, "ROOMS", self.base / "rooms"),
                  mock.patch.object(zroom, "account", lambda level: (self.ROOM_UID, self.ROOM_UID))]
        for p in self.p:
            p.start()
        self.room = zroom.Room(3, "budget.txt").make(b"L3 plaintext")

    def tearDown(self):
        for p in self.p:
            p.stop()
        self.room.remove()
        shutil.rmtree(self.base, ignore_errors=True)

    def as_uid(self, uid, argv):
        def drop():
            os.setgroups([])
            os.setgid(uid)
            os.setuid(uid)
        return subprocess.run(argv, preexec_fn=drop, capture_output=True, text=True)

    def test_the_person_cannot_read_the_plaintext(self):
        st = os.stat(self.room.file)
        self.assertEqual((st.st_uid, st.st_mode & 0o777), (self.ROOM_UID, 0o600))
        self.assertEqual(os.stat(self.room.dir).st_mode & 0o777, 0o700)
        person = 61000                                                    # any other account
        r = self.as_uid(person, ["cat", str(self.room.file)])
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("L3 plaintext", r.stdout)
        r = self.as_uid(person, ["ls", str(zroom.ROOMS)])                 # nor list the rooms
        self.assertNotIn(self.room.id, r.stdout)

    def test_the_viewer_writes_only_in_the_room(self):
        outside = self.base / "outside.txt"
        script = ("cat /room/budget.txt > /room/seen; "
                  f"cat /room/budget.txt > {outside} 2>/dev/null; "
                  "cat /room/budget.txt > /usr/leak 2>/dev/null; "
                  "cat /room/budget.txt > /dev/shm/leak 2>/dev/null; "
                  "ls /home > /room/home 2>&1; true")
        self.room.run(["/bin/sh", "-c", script])
        self.assertEqual((self.room.dir / "seen").read_text(), "L3 plaintext")
        self.assertFalse(outside.exists())
        self.assertFalse(Path("/usr/leak").exists())
        self.assertFalse(Path("/dev/shm/leak").exists())
        self.assertEqual(self.room.content(), b"L3 plaintext")

    def test_no_network_in_a_room(self):
        self.room.run(["/bin/sh", "-c", "cat /proc/net/dev > /room/net 2>&1; true"])
        ifaces = [l.split(":")[0].strip() for l in (self.room.dir / "net").read_text().splitlines()[2:]]
        self.assertEqual(ifaces, ["lo"])

    def test_removed_after(self):
        d = self.room.dir
        self.room.remove()
        self.assertFalse(d.exists())


@unittest.skipUnless(os.geteuid() == 0 and zroom.zsandbox.bwrap(), "needs root and bubblewrap")
class RoomService(unittest.TestCase):
    """zenos-roomd end to end, with the key service stood in for: a changed file comes back sealed, root is refused,
    and the room is gone afterwards"""

    def test_open_edit_seal_and_clean_up(self):
        import base64, pwd
        import zenos_roomd as R
        base = Path(tempfile.mkdtemp(prefix="zenos-roomd-"))
        os.chmod(base, 0o755)
        person = pwd.getpwnam("nobody").pw_uid
        calls = []

        def keyd(msg):
            calls.append(msg["op"])
            if msg["op"] == "room-open":
                self.assertEqual((msg["for_uid"], base64.b64decode(msg["blob"])), (person, b"SEALED"))
                return {"ok": True, "header": {"level": 3, "name": "memo.docx"},
                        "data": base64.b64encode(b"plain v1").decode()}
            return {"ok": True, "blob": base64.b64encode(b"sealed:" + base64.b64decode(msg["data"])).decode()}

        def app_for(name, path, level):
            return ["/bin/sh", "-c", f"printf 'plain v2' > '{path}'"], True
        sealed = base / "memo.zen"
        sealed.write_bytes(b"SEALED")
        with mock.patch.object(zroom, "ROOMS", base / "rooms"), \
                mock.patch.object(zroom, "account", lambda level: (65534, 65534)), \
                mock.patch.object(R, "keyd", keyd), mock.patch.object(R, "app_for", app_for), \
                mock.patch.object(R, "LOG", base / "log"), mock.patch("builtins.print"):
            fd = os.open(sealed, os.O_RDONLY)
            try:
                self.assertEqual(R.handle({"op": "open"}, 0, fd)["error"], "root")
                out = R.handle({"op": "open"}, person, fd)
            finally:
                os.close(fd)
            self.assertEqual(list((base / "rooms").iterdir()), [])
        self.assertTrue(out["ok"] and out["changed"])
        self.assertEqual(base64.b64decode(out["blob"]), b"sealed:plain v2")
        self.assertEqual(calls, ["room-open", "room-seal"])
        shutil.rmtree(base, ignore_errors=True)


class Names(unittest.TestCase):
    def test_account_names_and_file_names(self):
        self.assertEqual(zroom.account_name(4), "zenos-room4")
        with self.assertRaises(zroom.Refused):
            zroom.account_name(6)
        self.assertEqual(zroom.safe_name("../../etc/passwd"), "etcpasswd")
        self.assertEqual(zroom.safe_name(".hidden"), "hidden")
        self.assertEqual(zroom.safe_name(""), "Untitled")


if __name__ == "__main__":
    unittest.main()
