// ZENOS の TLS の決まり（Node のすべての接続）：TLS 1.3 のみ、鍵交換は X25519MLKEM768 だけ。
// 移行期間だけ /etc/zenos/tls.json の {"allow_classical_kex": true} で X25519 も受け付ける（初期値は拒否）。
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
  const groups = classical ? "X25519MLKEM768:X25519" : "X25519MLKEM768";
  tls.DEFAULT_MIN_VERSION = "TLSv1.3";
  tls.DEFAULT_MAX_VERSION = "TLSv1.3";
  tls.DEFAULT_ECDH_CURVE = groups;
  global[KEY] = { groups, classical };
}
module.exports = global[KEY];
