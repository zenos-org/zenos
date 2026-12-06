// ZENOS の TLS の決まり（Node のすべての接続）：TLS 1.3 のみ、鍵交換は X25519MLKEM768 だけ。
// 移行期間だけ /etc/zenos/tls.json の {"allow_classical_kex": true} で X25519 も受け付ける（初期値は拒否）。
// 例外：iPhone への通知を届ける Apple の通知サーバ（*.push.apple.com）は X25519MLKEM768 に未対応なので、ここだけ
// X25519 も使う（Tk 了承 2026-12-06）。通知には本文を載せていない（messenger/client.js）。TLS 1.3 のみは変えない。
// zdistrust.js から読み込まれるので、ZENOS の Node プログラムすべてに効く（NODE_OPTIONS）。Python 側は ztls.py。
"use strict";
const KEY = Symbol.for("zenos.tls");
if (!global[KEY]) {
  const tls = require("tls");
  const fs = require("fs");
  let classical = false;
  try {
    classical = JSON.parse(fs.readFileSync(process.env.ZENOS_TLS_POLICY || "/etc/zenos/tls.json", "utf8")).allow_classical_kex === true;
  } catch (_) { /* 読めなければ拒否（初期値） */ }
  const STRICT = "X25519MLKEM768", WITH_CLASSICAL = "X25519MLKEM768:X25519";
  const groups = classical ? WITH_CLASSICAL : STRICT;
  const EXCEPT = [/(^|\.)push\.apple\.com$/i];
  const curveFor = (host) => (EXCEPT.some((re) => re.test(String(host || "").replace(/\.$/, ""))) ? WITH_CLASSICAL : groups);
  tls.DEFAULT_MIN_VERSION = "TLSv1.3";
  tls.DEFAULT_MAX_VERSION = "TLSv1.3";
  tls.DEFAULT_ECDH_CURVE = groups;
  const connect = tls.connect;
  tls.connect = function (...args) {
    const o = args.find((a) => a && typeof a === "object");
    if (o && !o.ecdhCurve) {
      const c = curveFor(o.servername || o.host);
      if (c !== groups) o.ecdhCurve = c;
    }
    return connect.apply(this, args);
  };
  global[KEY] = { groups, classical, curveFor };
}
module.exports = global[KEY];
