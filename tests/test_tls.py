"""TLS の決まり（system/lib/ztls.py）：TLS 1.3 のみ、鍵交換は X25519MLKEM768 だけ（移行期間の設定で X25519 も可、
初期値は拒否）、受け側の証明書は ECDSA P-384。自前の認証局（zenos_tlsca.py）は P-384 で出す。"""
import json, os, ssl, subprocess, sys, tempfile, textwrap, unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "../system/lib")
sys.path.insert(0, LIB)
sys.path.insert(0, os.path.join(HERE, "../system/sbin"))
import ztls                                                                 # noqa: E402
import zenos_tlsca                                                          # noqa: E402

SERVER = textwrap.dedent("""
    import socket, sys
    sys.path.insert(0, sys.argv[1])
    import ztls
    ztls.ensure()
    ctx = ztls.server_context(sys.argv[2], sys.argv[3])
    s = socket.create_server(("127.0.0.1", 0))
    print(s.getsockname()[1], flush=True)
    while True:
        a, _ = s.accept()
        try:
            x = ctx.wrap_socket(a, server_side=True)
            x.sendall(x.version().encode())
            x.close()
        except Exception:
            a.close()
""")

CLIENT = textwrap.dedent("""
    import socket, ssl, sys
    ctx = ssl.create_default_context(cafile=sys.argv[2])
    if sys.argv[3] == "1.2":
        ctx.maximum_version = ssl.TLSVersion.TLSv1_2
    try:
        with ctx.wrap_socket(socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=10),
                             server_hostname="localhost") as x:
            print("ok", x.recv(20).decode())
    except Exception as e:
        print("refused", type(e).__name__)
""")


def cnf(d, groups):
    p = Path(d) / f"{groups.replace(':', '_')}.cnf"
    p.write_text("openssl_conf = i\n[i]\nssl_conf = s\n[s]\nsystem_default = d\n[d]\nGroups = %s\n" % groups)
    return str(p)


HAS_HYBRID = ssl.OPENSSL_VERSION_INFO >= (3, 5)     # X25519MLKEM768 は OpenSSL 3.5 から（Debian 13 は 3.5.9）


class Tls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(prefix="zenos-tls-")
        zenos_tlsca.init(cls.d + "/ca")
        zenos_tlsca.issue(cls.d + "/ca", cls.d + "/srv", dns=["localhost"], ips=["127.0.0.1"])
        Path(cls.d, "srv.py").write_text(SERVER)
        Path(cls.d, "cli.py").write_text(CLIENT)

    def start(self, policy=None):
        if not HAS_HYBRID:
            self.skipTest("この OpenSSL には X25519MLKEM768 がない（3.5 以上が要る）")
        env = dict(os.environ)
        env.pop("OPENSSL_CONF", None)
        env.pop("ZENOS_TLS_REEXEC", None)
        pol = Path(self.d, "tls.json")
        pol.write_text(json.dumps(policy or {}))
        env["ZENOS_TLS_POLICY"] = str(pol)
        p = subprocess.Popen([sys.executable, str(Path(self.d, "srv.py")), LIB, self.d + "/srv.crt", self.d + "/srv.key"],
                             stdout=subprocess.PIPE, text=True, env=env)
        self.addCleanup(lambda: (p.kill(), p.wait(), p.stdout.close()))
        port = int(p.stdout.readline())
        return port

    def connect(self, port, groups="X25519MLKEM768", version="1.3"):
        env = dict(os.environ, OPENSSL_CONF=cnf(self.d, groups))
        r = subprocess.run([sys.executable, str(Path(self.d, "cli.py")), str(port), self.d + "/ca/ca.crt", version],
                           capture_output=True, text=True, env=env, timeout=30)
        return r.stdout.strip()

    def test_tls13_with_the_hybrid_key_exchange(self):
        port = self.start()
        self.assertEqual(self.connect(port), "ok TLSv1.3")

    def test_tls12_is_refused(self):
        port = self.start()
        self.assertTrue(self.connect(port, "X25519MLKEM768:X25519", "1.2").startswith("refused"))

    def test_classical_only_peer_is_refused_by_default(self):
        port = self.start()
        self.assertTrue(self.connect(port, "X25519").startswith("refused"))

    def test_transition_setting_lets_classical_peers_in(self):
        port = self.start({"allow_classical_kex": True})
        self.assertEqual(self.connect(port, "X25519"), "ok TLSv1.3")
        self.assertEqual(self.connect(port), "ok TLSv1.3")

    def test_certificates_from_the_ca_are_p384(self):
        ztls.check_cert(self.d + "/srv.crt")
        ztls.check_cert(self.d + "/ca/ca.crt")

    def test_a_p256_certificate_is_refused(self):
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import datetime
        k = ec.generate_private_key(ec.SECP256R1())
        n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "old")])
        t = datetime.datetime.now(datetime.timezone.utc)
        c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key()).serial_number(1)
             .not_valid_before(t).not_valid_after(t + datetime.timedelta(days=1)).sign(k, hashes.SHA256()))
        p = Path(self.d, "old.crt")
        p.write_bytes(c.public_bytes(serialization.Encoding.PEM))
        with self.assertRaises(ztls.Refused):
            ztls.check_cert(str(p))

    def test_contexts_refuse_without_the_setting(self):
        if ztls.active():
            self.skipTest("この試験は設定なしで走らせる")
        with self.assertRaises(ztls.Refused):
            ztls.client_context()
        self.assertIsNone(ztls.url_context("http://127.0.0.1:1/"))

    def test_internal_peers_trust_only_the_zenos_ca(self):
        from unittest import mock
        with mock.patch.object(ztls, "active", lambda: True), mock.patch.object(ztls, "MIN_OPENSSL", (0,)):
            with mock.patch.object(ztls, "CA", self.d + "/ca/ca.crt"):
                own = ztls.internal_context()
            self.assertEqual(len(own.get_ca_certs()), 1)                 # only the ZENOS CA, no public roots
            self.assertEqual(own.get_ca_certs()[0]["subject"], ((("commonName", "ZENOS internal CA"),),))
            with mock.patch.object(ztls, "CA", "/nonexistent/ca.crt"):
                self.assertIsNone(ztls.internal_url_context("http://127.0.0.1:1/"))
                self.assertIsNotNone(ztls.internal_url_context("https://example.org/"))

    def test_old_openssl_is_refused(self):
        from unittest import mock
        with mock.patch.object(ztls, "active", lambda: True), \
                mock.patch.object(ztls.ssl, "OPENSSL_VERSION_INFO", (3, 0, 13, 0, 15)):
            with self.assertRaises(ztls.Refused):
                ztls.client_context()
            with self.assertRaises(ztls.Refused):
                ztls.server_context(self.d + "/srv.crt", self.d + "/srv.key")

    def test_node_defaults(self):
        node = subprocess.run(["node", "-e", "const t=require(process.argv[1]); const tls=require('tls');"
                               "console.log(tls.DEFAULT_MIN_VERSION, tls.DEFAULT_ECDH_CURVE, t.classical)",
                               os.path.join(LIB, "ztls.js")], capture_output=True, text=True,
                              env=dict(os.environ, ZENOS_TLS_POLICY="/nonexistent"))
        if node.returncode != 0 and "not found" in (node.stderr or ""):
            self.skipTest("node がない")
        self.assertEqual(node.stdout.split(), ["TLSv1.3", "X25519MLKEM768", "false"])

    def test_node_apple_push_exception_only(self):
        node = subprocess.run(["node", "-e", "const t=require(process.argv[1]);"
                               "console.log(t.curveFor('web.push.apple.com'), t.curveFor('api.push.apple.com.'),"
                               " t.curveFor('github.com'), t.curveFor('push.apple.com.evil.example'))",
                               os.path.join(LIB, "ztls.js")], capture_output=True, text=True,
                              env=dict(os.environ, ZENOS_TLS_POLICY="/nonexistent"))
        if node.returncode != 0 and "not found" in (node.stderr or ""):
            self.skipTest("node がない")
        self.assertEqual(node.stdout.split(), ["X25519MLKEM768:X25519", "X25519MLKEM768:X25519",
                                               "X25519MLKEM768", "X25519MLKEM768"])


if __name__ == "__main__":
    unittest.main()
