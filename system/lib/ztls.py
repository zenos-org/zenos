"""ZENOS の TLS の決まり（受け側も送り側も、ここを通す）。

- TLS 1.3 のみ。1.2 以下は拒否する。
- 鍵交換は X25519MLKEM768 だけ（量子計算機に耐える二重方式）。量子に耐えない鍵交換しか持たない相手は拒否する。
  移行期間だけ /etc/zenos/tls.json の {"allow_classical_kex": true} で X25519 も受け付けられる（初期値は拒否）。
- 受け側の証明書と鍵は ECDSA P-384 に限る。それ以外の証明書では起動しない。自前の認証局は zenos_tlsca.py で
  P-384 の証明書を出す。

Python 3.13 の ssl には鍵交換の群を指定する窓口がないため、OpenSSL の設定ファイル（tls/ 以下）を OPENSSL_CONF で
読ませる。設定はプロセスの起動時にしか効かないので、TLS を使うプログラムは main の最初に ensure() を呼ぶ。
ensure() は設定が効いていなければ同じ引数で自分を起動し直す。設定が効いていないまま TLS を使おうとすると
server_context() と client_context() は拒否する（気づかずに古い方式で通信しないため）。
"""
import json, os, ssl, sys

HERE = os.path.dirname(os.path.abspath(__file__))
POLICY = os.environ.get("ZENOS_TLS_POLICY", "/etc/zenos/tls.json")
CNF_DIRS = [os.path.join(HERE, "tls"), "/usr/lib/zenos/tls"]
GROUPS_STRICT = "X25519MLKEM768"
CA = os.environ.get("ZENOS_TLS_CA", "/etc/zenos/tls/ca.crt")   # 自前の認証局（zenos_tlsca.py）の証明書
GROUPS_TRANSITION = "X25519MLKEM768:X25519"


class Refused(Exception):
    pass


def allow_classical():
    """移行期間の設定。読めなければ拒否（初期値）"""
    try:
        with open(POLICY) as f:
            return json.load(f).get("allow_classical_kex") is True
    except (OSError, ValueError):
        return False


def cnf_path():
    name = "transition.cnf" if allow_classical() else "strict.cnf"
    for d in CNF_DIRS:
        p = os.path.join(d, name)
        if os.path.exists(p):
            return p
    raise Refused(f"TLS の設定ファイル {name} が見つからない")


def active():
    """この起動で ZENOS の TLS 設定が効いているか（OpenSSL は起動時の OPENSSL_CONF だけを読む）"""
    try:
        return os.environ.get("OPENSSL_CONF") == cnf_path() and _AT_START == cnf_path()
    except Refused:
        return False


_AT_START = os.environ.get("OPENSSL_CONF")


def ensure():
    """main の最初に呼ぶ。設定が効いていなければ OPENSSL_CONF を付けて同じ引数で起動し直す"""
    if active():
        return
    want = cnf_path()
    if os.environ.get("ZENOS_TLS_REEXEC") == want:
        raise Refused("OPENSSL_CONF を付けて起動し直しても TLS の設定が効かない")
    env = dict(os.environ, OPENSSL_CONF=want, ZENOS_TLS_REEXEC=want)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(sys.executable, list(getattr(sys, "orig_argv", None) or [sys.executable] + sys.argv), env)


MIN_OPENSSL = (3, 5)      # X25519MLKEM768 は OpenSSL 3.5 から。古い OpenSSL は知らない群を黙って捨て、量子に耐えない
                          # 鍵交換で通してしまう（GitHub の試験機の 3.0 で確認）ので、古ければ TLS を使わせない


def _need_active():
    if ssl.OPENSSL_VERSION_INFO < MIN_OPENSSL:
        raise Refused(f"{ssl.OPENSSL_VERSION} には X25519MLKEM768 がない（OpenSSL 3.5 以上が要る）")
    if not active():
        raise Refused("ZENOS の TLS 設定が効いていない（このプログラムの main で ztls.ensure() を呼ぶこと）")


def check_cert(cert_path):
    """受け側の証明書の鍵が ECDSA P-384 であることを確かめる。違えば Refused"""
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import ec
    with open(cert_path, "rb") as f:
        c = x509.load_pem_x509_certificate(f.read())
    k = c.public_key()
    if not isinstance(k, ec.EllipticCurvePublicKey) or not isinstance(k.curve, ec.SECP384R1):
        raise Refused(f"証明書 {cert_path} の鍵が ECDSA P-384 ではない（zenos_tlsca.py で出し直すこと）")
    return c


def server_context(cert, key):
    """受け側：TLS 1.3 のみ、X25519MLKEM768、ECDSA P-384 の証明書"""
    _need_active()
    check_cert(cert)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(cert, key)
    return ctx


def client_context(cafile=None):
    """送り側：TLS 1.3 のみ、X25519MLKEM768。cafile を渡せば自前の認証局だけを信頼する"""
    _need_active()
    ctx = ssl.create_default_context(cafile=cafile)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.maximum_version = ssl.TLSVersion.TLSv1_3
    return ctx


def internal_context():
    """ZENOS 同士（鍵サービス、監査ノード、データの受け渡し、更新記録）の送り側。自前の認証局の証明書
    （/etc/zenos/tls/ca.crt）があればそれだけを信頼し、公開の認証局が出した証明書では相手と認めない。
    自前の認証局は P-384 しか出さないので、相手の証明書も P-384 に限られる"""
    return client_context(CA if os.path.exists(CA) else None)


def internal_url_context(url):
    return internal_context() if str(url).lower().startswith("https:") else None


def url_context(url, cafile=None):
    """https の URL なら client_context、そうでなければ None（試験用の http はそのまま）"""
    return client_context(cafile) if str(url).lower().startswith("https:") else None
