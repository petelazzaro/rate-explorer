// Verification: run the page's own engine (the <script id="engine"> block of the HTML) with default settings
// over the built data file and compare every state x code All Payers figure with the workbook's Summary tab.
// Usage: node verify.mjs [--version v02] [--workbook v03|v02]
//   --workbook v03 (default): the page's default method (one contract counted once) against Serif_Rates_v03.xlsx
//   --workbook v02: the page's "Workbook v02" method (every payer name) against Serif_Rates_v02.xlsx
// Exit code 1 if any median or n is off (median tolerance $1; 25th / 75th / 95th are reported too).
import fs from "node:fs";
import zlib from "node:zlib";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const version = arg("--version", "v02");
const htmlPath = path.resolve(here, arg("--html", `rate_explorer_${version}.html`));
const dataPath = path.resolve(here, arg("--data", `data_${version}.json.gz`));
const wbv = arg("--workbook", "v03");
const expPath = path.resolve(here, "build_out", `summary_expected_${wbv}.json`);

const html = fs.readFileSync(htmlPath, "utf8");
const m = html.match(/<script id="engine">([\s\S]*?)<\/script>/);
if (!m) { console.error("No <script id=\"engine\"> in " + htmlPath); process.exit(2); }
const ctx = {}; vm.createContext(ctx);
vm.runInContext(m[1] + "\nthis.Engine = Engine;", ctx);
const Engine = ctx.Engine;

const D = JSON.parse(zlib.gunzipSync(fs.readFileSync(dataPath)).toString("utf8"));
Engine.prepare(D);
const t0 = performance.now();
const FW = Engine.defaults(D); FW.method = wbv === "v02" ? "wb" : "fam";   // v02 counted every payer name; v03 one contract once
const R = Engine.compute(D, FW);
const FN = Engine.defaults(D); FN.method = "wb";
const RN = FW.method === "wb" ? R : Engine.compute(D, FN);   // per payer name: the payer columns (same in v02 and v03)
const ms = performance.now() - t0;
const exp = JSON.parse(fs.readFileSync(expPath, "utf8"));

const name = (c) => D.states.find((s) => s.c === c).name;
const states = exp.workbook_states.slice().sort((a, b) => name(a).localeCompare(name(b)));
const rows = [];
let bad = 0, maxDiff = 0, maxPctDiff = 0;
for (const st of states) {
  const si = D.stIdx.get(st);
  for (const [code, short] of D.codes) {
    const e = (exp.summary[st] || {})[code];
    const S = R.state.get(si * D.nC + D.codeIdx.get(code));
    if (!e && !S) continue;
    const med = S ? S.med : null, n = S ? S.n : 0;
    const d = e && med != null ? Math.abs(med - e.median) : Infinity;
    const pd = e && S ? Math.max(...["p25", "p75", "p95"].map((k) => Math.abs(S[k] - e[k]))) : Infinity;
    const ok = d <= 1 && e && e.n === n;
    if (!ok) bad++;
    if (isFinite(d)) maxDiff = Math.max(maxDiff, d);
    if (isFinite(pd)) maxPctDiff = Math.max(maxPctDiff, pd);
    rows.push({ st, code, short, wbMed: e ? e.median : null, med, wbN: e ? e.n : null, n, d, ok });
  }
}

const $ = (v) => (v == null ? "—" : "$" + v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const pad = (s, w, r) => (r ? String(s).padStart(w) : String(s).padEnd(w));
const lines = [];
lines.push(pad("State", 6) + pad("Level of care", 16) + pad("Workbook median", 17, 1) + pad("Explorer median", 17, 1)
  + pad("Diff", 10, 1) + pad("WB n", 6, 1) + pad("n", 6, 1) + "  Result");
for (const r of rows) {
  lines.push(pad(r.st, 6) + pad(`${r.short} (${r.code})`, 16) + pad($(r.wbMed), 17, 1) + pad($(r.med), 17, 1)
    + pad(isFinite(r.d) ? "$" + r.d.toFixed(2) : "—", 10, 1) + pad(r.wbN ?? "—", 6, 1) + pad(r.n, 6, 1)
    + "  " + (r.ok ? "match" : "MISMATCH"));
}
const summary = `Workbook ${wbv} (${exp.workbook}) vs explorer ${FW.method === "wb" ? "Workbook v02 method" : "default method"}: ${rows.length} state x code cells (${states.length} workbook states): ${rows.length - bad} match, ${bad} mismatch. `
  + `Largest median difference $${maxDiff.toFixed(6)}; largest 25th/75th/95th difference $${maxPctDiff.toFixed(6)}. `
  + `Engine compute: ${ms.toFixed(1)} ms over ${D.N.toLocaleString("en-US")} rows.`;
console.log(lines.join("\n") + "\n\n" + summary);

fs.mkdirSync(path.resolve(here, "build_out"), { recursive: true });
const vtag = `${version}_${wbv}`;
fs.writeFileSync(path.resolve(here, "build_out", `verification_${vtag}.csv`),
  "state,code,level,workbook_median,explorer_median,diff,workbook_n,explorer_n,result\n"
  + rows.map((r) => [r.st, r.code, r.short, r.wbMed ?? "", r.med ?? "", isFinite(r.d) ? r.d : "", r.wbN ?? "", r.n,
    r.ok ? "match" : "MISMATCH"].join(",")).join("\n") + "\n");
fs.writeFileSync(path.resolve(here, "build_out", `verification_${vtag}.txt`), lines.join("\n") + "\n\n" + summary + "\n");
// ---- second check: every facility, facility x payer cell and payer column against the workbook build's
// model.json (Rates/build), which was read from the recalculated workbook formulas.
const modelPath = path.resolve(here, "..", "Data & Literature", "Rates", "build", wbv === "v02" ? "model_v02.json" : "model.json");
let modelBad = 0;
if (fs.existsSync(modelPath)) {
  const M = JSON.parse(fs.readFileSync(modelPath, "utf8"));
  const facKey = new Map();
  for (let fi = 0; fi < D.nF; fi++) facKey.set(D.states[D.fac.st[fi]].c + "|" + D.fac.raw[fi], fi);
  let nFac = 0, nCell = 0, nPay = 0;
  const issues = [];
  for (const st of states) {
    const S = M.states[st]; if (!S) continue;
    const si = D.stIdx.get(st);
    for (const [code, blk] of Object.entries(S.codes)) {
      const ci = D.codeIdx.get(code);
      for (const pr of blk.providers) {
        const fi = facKey.get(st + "|" + pr.raw);
        const f = fi == null ? null : R.fac.get(fi * D.nC + ci);
        nFac++;
        if (!f || Math.abs(f.v - pr.all) > 0.005) { issues.push(`${st} ${code} ${pr.raw}: All Payers ${pr.all} vs ${f && f.v}`); continue; }
        const fn = RN.fac.get(fi * D.nC + ci);
        for (const [payer, v] of Object.entries(pr.cells)) {
          nCell++;
          const c = fn.pay.get(D.payerIdx.get(payer));
          if (!c || Math.abs(c.v - v) > 0.005) issues.push(`${st} ${code} ${pr.raw} ${payer}: ${v} vs ${c && c.v}`);
        }
        if (fn.pay.size !== Object.keys(pr.cells).length) issues.push(`${st} ${code} ${pr.raw}: payer count ${Object.keys(pr.cells).length} vs ${fn.pay.size}`);
      }
      for (const [payer, ps] of Object.entries(blk.payers)) {
        nPay++;
        const E = RN.payer.get((si * D.nC + ci) * D.nP + D.payerIdx.get(payer));
        if (!E || E.n !== ps.n || Math.abs(E.med - ps.median) > 0.005) issues.push(`${st} ${code} payer ${payer}: median ${ps.median} n ${ps.n} vs ${E && E.med} n ${E && E.n}`);
      }
    }
  }
  modelBad = issues.length;
  const msg = `model.json check: ${nFac.toLocaleString("en-US")} facility All Payers figures, ${nCell.toLocaleString("en-US")} facility x payer cells, `
    + `${nPay} payer-column medians/n compared (tolerance half a cent): ${issues.length} differences.`;
  console.log(msg + (issues.length ? "\n  " + issues.slice(0, 20).join("\n  ") : ""));
  fs.appendFileSync(path.resolve(here, "build_out", `verification_${vtag}.txt`), msg + "\n");
} else {
  console.log("model.json not found; facility-level check skipped.");
}
// ---- third check (v02+): pooled stats for a one-state scope equal the state figures; every state has reference facts
let extraBad = 0;
if (Engine.pooled) {
  const issues = [], RF0 = Engine.compute(D, Engine.defaults(D));
  for (const s of D.states) {
    const si = D.stIdx.get(s.c);
    if (!s.facts || !s.facts.region || !s.facts.division || !s.facts.leaning || !s.facts.medicaid) issues.push(`${s.c}: reference facts missing`);
    for (let ci = 0; ci < D.nC; ci++) {
      const S = RF0.state.get(si * D.nC + ci), P = Engine.pooled(D, RF0, [si], ci);
      if (!S && !P) continue;
      if (!S || !P || P.n !== S.n || ["p25", "med", "p75", "mean", "max"].some((k) => Math.abs(P[k] - S[k]) > 1e-9)) issues.push(`${s.c} ${D.codes[ci][0]}: pooled differs`);
    }
    if (s.facts) {
      const lab = s.facts.margin >= 0 ? `R +${s.facts.margin.toFixed(1)}` : `D +${(-s.facts.margin).toFixed(1)}`;
      const lean = s.facts.margin >= 5 ? "Red" : s.facts.margin <= -5 ? "Blue" : "Purple";
      if (lab !== s.facts.marginLabel || lean !== s.facts.leaning) issues.push(`${s.c}: leaning ${s.facts.leaning} ${s.facts.marginLabel} vs rule ${lean} ${lab}`);
    }
  }
  extraBad = issues.length;
  const msg = `Pooled-scope and reference-facts check: ${D.states.length} states: ${issues.length} problems.`;
  console.log(msg + (issues.length ? "\n  " + issues.slice(0, 20).join("\n  ") : ""));
  fs.appendFileSync(path.resolve(here, "build_out", `verification_${vtag}.txt`), msg + "\n");

  // ---- Explorer method (contract families, Blue Card fallback) vs Workbook v02: list every median that moves
  const RF = Engine.compute(D, Engine.defaults(D));
  const ch = [];
  for (const s of D.states) for (let ci = 0; ci < D.nC; ci++) {
    const k = D.stIdx.get(s.c) * D.nC + ci, a = RN.state.get(k), b = RF.state.get(k);
    if (!a && !b) continue;
    const d = (b ? b.med : 0) - (a ? a.med : 0);
    ch.push({ st: s.c, name: s.name, code: D.codes[ci][0], level: D.codes[ci][1], wb: a ? a.med : null, fam: b ? b.med : null, n: a ? a.n : 0, d });
  }
  const moved = ch.filter((r) => Math.abs(r.d) >= 0.005).sort((x, y) => Math.abs(y.d) - Math.abs(x.d));
  fs.writeFileSync(path.resolve(here, "build_out", `family_method_changes_${vtag}.csv`),
    "state,state_name,code,level,n,workbook_v02_median,explorer_median,change\n"
    + moved.map((r) => [r.st, `"${r.name}"`, r.code, r.level, r.n, r.wb?.toFixed(2) ?? "", r.fam?.toFixed(2) ?? "", r.d.toFixed(2)].join(",")).join("\n") + "\n");
  const absd = moved.map((r) => Math.abs(r.d)).sort((x, y) => x - y);
  const fm = `Contract rule (Explorer default, Workbook v03) vs every-payer-name rule (Workbook v02): ${moved.length} of ${ch.length} state x level medians move `
    + `(median move $${absd.length ? absd[absd.length >> 1].toFixed(0) : 0}, largest $${absd.length ? absd[absd.length - 1].toFixed(0) : 0}; `
    + `Blue Card set aside at ${RF.bcDropped} facility figures). List: build_out/family_method_changes_${vtag}.csv`;
  console.log(fm);
  fs.appendFileSync(path.resolve(here, "build_out", `verification_${vtag}.txt`), fm + "\n");
}
process.exit(bad || modelBad || extraBad ? 1 : 0);
