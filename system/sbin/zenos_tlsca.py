#!/usr/bin/env python3
"""ZENOS の自前の認証局：TLS の証明書を ECDSA P-384（署名は SHA-384）で出す。鍵の種類はこのプログラムが決める。

  zenos_tlsca.py --init DIR [--name "ZENOS 内部認証局"]           認証局の鍵と証明書を作る（10年）
  zenos_tlsca.py --issue DIR --out PREFIX --dns 名前 [--dns ...] [--ip 番地 ...] [--days 90]
                                                                 受け側の証明書と鍵を出す（PREFIX.crt, PREFIX.key）
  zenos_tlsca.py --check CERT                                    証明書の鍵が P-384 かを確かめる

DIR には ca.key（0600）と ca.crt が置かれる。送り側はこの ca.crt だけを信頼する（ztls.client_context(cafile)）。
"""
import datetime, ipaddress, os, sys
from pathlib import Path

for _p in ("/usr/lib/zenos", str(Path(__file__).resolve().parent.parent / "lib")):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)

from cryptography import x509                                                    # noqa: E402
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID                    # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization                  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec                          # noqa: E402

CURVE = ec.SECP384R1
HASH = hashes.SHA384


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _write_key(path, k):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))


def _write_cert(path, c):
    Path(path).write_bytes(c.public_bytes(serialization.Encoding.PEM))


def _p384(k):
    if not isinstance(k.curve, CURVE):
        raise SystemExit("鍵が ECDSA P-384 ではない")


def init(d, name="ZENOS internal CA"):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    if (d / "ca.key").exists():
        raise SystemExit(f"{d}/ca.key はもうある（上書きしない）")
    k = ec.generate_private_key(CURVE())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    t = _now()
    c = (x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(t - datetime.timedelta(minutes=5))
         .not_valid_after(t + datetime.timedelta(days=3650))
         .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=True,
                                      crl_sign=True, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(k.public_key()), critical=False)
         .sign(k, HASH()))
    _write_key(d / "ca.key", k)
    _write_cert(d / "ca.crt", c)
    return c


def issue(d, out, dns=(), ips=(), days=90):
    d = Path(d)
    cak = serialization.load_pem_private_key((d / "ca.key").read_bytes(), None)
    cac = x509.load_pem_x509_certificate((d / "ca.crt").read_bytes())
    _p384(cak)
    if not dns and not ips:
        raise SystemExit("--dns か --ip を一つ以上")
    k = ec.generate_private_key(CURVE())
    san = [x509.DNSName(n) for n in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    t = _now()
    c = (x509.CertificateBuilder()
         .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, (list(dns) or list(ips))[0])]))
         .issuer_name(cac.subject).public_key(k.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(t - datetime.timedelta(minutes=5)).not_valid_after(t + datetime.timedelta(days=int(days)))
         .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
         .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                      crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
         .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
         .add_extension(x509.SubjectAlternativeName(san), critical=False)
         .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(cak.public_key()), critical=False)
         .sign(cak, HASH()))
    _write_key(f"{out}.key", k)
    _write_cert(f"{out}.crt", c)
    return c


def main():
    a = sys.argv[1:]
    opt = lambda k, d=None: a[a.index(k) + 1] if k in a else d
    many = lambda k: [a[i + 1] for i, x in enumerate(a) if x == k and i + 1 < len(a)]
    if "--init" in a:
        init(opt("--init"), opt("--name", "ZENOS internal CA"))
        print(f"認証局を作った：{opt('--init')}/ca.crt（ECDSA P-384、SHA-384）")
    elif "--issue" in a:
        issue(opt("--issue"), opt("--out") or sys.exit("--out PREFIX"), many("--dns"), many("--ip"), opt("--days", 90))
        print(f"証明書を出した：{opt('--out')}.crt と {opt('--out')}.key（ECDSA P-384、SHA-384）")
    elif "--check" in a:
        import ztls
        try:
            ztls.check_cert(opt("--check"))
        except ztls.Refused as e:
            sys.exit(str(e))
        print("ECDSA P-384")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
