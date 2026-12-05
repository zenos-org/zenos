"""A lost phone, start to end (zenos_guardd.py --revoke, --request-reenrol, --enroll-passkey ... --approved): the old
key is revoked; the officer gets approval back only when another officer approves it on the PC's screen with their
phone near, and the approved request enrols one key, once. With no other officer enrolled, the administrator enrols
the new key alone and the ledger says so."""
import json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "../system/sbin"))
sys.path.insert(0, os.path.join(HERE, "../system/lib"))
import zenos_guardd as G                                                    # noqa: E402
import zapprove                                                             # noqa: E402
from test_passkey_approval import Phone                                     # noqa: E402


class Reenrol(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix="zenos-reenrol-"))
        G.PUB, G.REQ, G.LOG = self.d / "approvers", self.d / "requests", self.d / "guard.jsonl"
        self.lost, self.sato = Phone(), Phone()
        zapprove.enroll_passkey(G.PUB, "suzuki", self.lost.registration())
        zapprove.enroll_passkey(G.PUB, "sato", self.sato.registration())
        with redirect_stdout(StringIO()):
            G.revoke("suzuki", "phone lost")

    def ledger(self):
        return [json.loads(x) for x in G.LOG.read_text().splitlines()]

    def file_request(self, name="suzuki"):
        with redirect_stdout(StringIO()):
            G.request_reenrol(name)
        return json.loads(sorted(G.REQ.glob("*.json"))[-1].read_text())

    def answer(self, r, phone, near):
        return G.handle({"op": "approve", "request": r["id"], "approver": "sato", "code": r["code"],
                         "sig": phone.approve(G.Z.request_digest(r), near=near)})

    def test_needs_another_officer(self):
        self.assertIn("another officer must approve", G.reenrol_gate("suzuki", None))
        self.assertEqual(self.ledger()[-1]["event"], "officer-revoked")

    def test_approved_on_the_pc_then_enrolled_once(self):
        r = self.file_request()
        self.assertEqual((r["kind"], r["requester"], r["scope"]), ("reenrol", "suzuki", {"officer": "suzuki"}))
        self.assertIn("not approved yet", G.reenrol_gate("suzuki", r["id"]))
        out = self.answer(r, self.sato, near=False)                    # from afar: refused, whatever the policy says
        self.assertFalse(out["ok"])
        self.assertIn("phone near it", out["message"])
        self.assertTrue(self.answer(r, self.sato, near=True)["ok"])
        self.assertIsNone(G.reenrol_gate("suzuki", r["id"]))
        zapprove.enroll_passkey(G.PUB, "suzuki", Phone().registration())
        self.assertIsNone(G.reenrol_gate("suzuki", r["id"], mark=True))
        self.assertIn("already used", G.reenrol_gate("suzuki", r["id"]))
        self.assertEqual(json.loads((G.REQ / f"{r['id']}.json").read_text())["approved_by"], ["sato"])

    def test_the_officer_cannot_approve_their_own(self):
        r = self.file_request()
        zapprove.enroll_passkey(G.PUB, "suzuki", Phone().registration())    # even if a key were put in place
        mine = Phone()
        out = G.handle({"op": "approve", "request": r["id"], "approver": "suzuki", "code": r["code"],
                        "sig": mine.approve(G.Z.request_digest(r), near=True)})
        self.assertFalse(out["ok"])

    def test_a_request_for_someone_else_does_not_count(self):
        with redirect_stdout(StringIO()):
            G.revoke("sato", "left the office")
        zapprove.enroll_passkey(G.PUB, "tanaka", Phone().registration())
        r = self.file_request("sato")
        self.assertIn("not for re-enrolling suzuki", G.reenrol_gate("suzuki", r["id"]))

    def test_first_enrolment_and_lone_officer(self):
        self.assertIsNone(G.reenrol_gate("tanaka", None))               # never revoked: the administrator, as before
        with redirect_stdout(StringIO()):
            G.revoke("sato", "phone lost")
        self.assertIsNone(G.reenrol_gate("suzuki", None))               # nobody else enrolled: allowed, and logged
        with self.assertRaises(SystemExit):                             # and no request can be filed
            self.file_request()


if __name__ == "__main__":
    unittest.main()
