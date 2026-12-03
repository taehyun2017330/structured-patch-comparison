"""Render final_study/results/*.json into the live progress page (final_study/dashboard.html),
which is published as a Claude artifact."""
import json, pathlib, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
R = ROOT / "results"


def j(name, default=None):
    p = R / name
    return json.loads(p.read_text()) if p.exists() else default


data = {"a0": j("a0_headroom.json", {}), "a1": j("a1_static_baselines.json", {}),
        "summary": j("summary.json", {}), "progress": j("progress.json", {}),
        "sel": {k: v for k, v in (j("selection_results.json", {}) or {}).items() if k != "rows"},
        "notes": j("notes.json", {"items": []}), "updated": time.strftime("%a %b %d, %-I:%M %p ET")}

TEMPLATE = r"""<title>Patch Selection Study</title>
<meta name="claude:viewport-fit-sides" content="cover">
<style>
/* VOICE work: a results page for the team and professor
   IDEA an Apple keynote results slide: one finding, big numbers, quiet tables
   PICTURE stacked bars: how often 0/1/2 candidates are correct, per real system pair
   COLOUR white ground, near-black ink, Apple blue leading, light blue + grey support, orange for "next"
   TYPE system SF Pro (Display heads, Text body)
   LAYOUT laptop: title+finding left, 4 key figures right; chart full width; table; progress beside feedback. phone: stacked */
:root{color-scheme:light dark;--bg:light-dark(#ffffff,#000000);--ink:light-dark(#1d1d1f,#f5f5f7);--mute:light-dark(#6e6e73,#a1a1a6);--rule:light-dark(#e5e5ea,#2c2c2e);--card:light-dark(#f5f5f7,#1c1c1e);--blue:light-dark(#0071e3,#2997ff);--blue2:light-dark(#9ccaf7,#1d4f86);--grey:light-dark(#d2d2d7,#3a3a3c);--orange:light-dark(#b64400,#ff9f0a);--green:light-dark(#1a7f37,#30d158)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{background:var(--bg);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","Helvetica Neue",Helvetica,Arial,sans-serif;margin:0;overflow-x:clip;-webkit-font-smoothing:antialiased}
.band{padding-block:clamp(24px,4vw,56px);padding-left:max(5vw,16px,env(safe-area-inset-left,0px));padding-right:max(5vw,16px,env(safe-area-inset-right,0px))}
.wrap{max-width:1180px;margin:0 auto}
h1{font:600 clamp(34px,4.6vw,52px)/1.06 -apple-system,BlinkMacSystemFont,"SF Pro Display","Helvetica Neue",sans-serif;letter-spacing:-.025em;margin:0 0 14px}
h2{font:600 26px/1.15 -apple-system,BlinkMacSystemFont,"SF Pro Display","Helvetica Neue",sans-serif;letter-spacing:-.015em;margin:0 0 6px}
.lede{font-size:19px;line-height:1.45;color:var(--mute);max-width:62ch;margin:0}
.lede b{color:var(--ink);font-weight:600}
.upd{font-size:13px;color:var(--mute);margin-top:14px}
.top{display:grid;gap:32px;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);align-items:end}
.kpis{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.kpi{background:var(--card);border-radius:18px;padding:18px 18px 16px}
.kpi .v{font:600 clamp(30px,3.6vw,42px)/1 -apple-system,BlinkMacSystemFont,"SF Pro Display",sans-serif;letter-spacing:-.02em;white-space:nowrap;color:var(--blue)}
.kpi .l{font-size:13px;color:var(--mute);margin-top:6px;line-height:1.35}
.sub{color:var(--mute);margin:0 0 18px;max-width:72ch}
.rows{display:grid;gap:7px}
.row{display:grid;grid-template-columns:minmax(150px,230px) minmax(0,1fr) 3.5em;gap:12px;align-items:center;font-size:14px}
.bar{display:flex;height:22px;border-radius:6px;overflow:hidden;background:var(--card)}
.bar span{display:block;height:100%}
.s0{background:var(--grey)}.s1{background:var(--blue)}.s2{background:var(--blue2)}
.legend{display:flex;flex-wrap:wrap;gap:16px;font-size:13px;color:var(--mute);margin:12px 0 0}
.legend i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.num{font-variant-numeric:tabular-nums;white-space:nowrap;text-align:right}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:15px}
th{font-weight:600;text-align:left;color:var(--mute);font-size:13px;padding:8px 10px;border-bottom:1px solid var(--rule)}
td{padding:10px;border-bottom:1px solid var(--rule);vertical-align:top}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
tr.hl td{font-weight:600}
.pill{display:inline-block;font-size:12px;font-weight:600;padding:2px 9px;border-radius:99px;white-space:nowrap}
.done{background:color-mix(in srgb,var(--green) 16%,transparent);color:var(--green)}
.run{background:color-mix(in srgb,var(--blue) 16%,transparent);color:var(--blue)}
.todo{background:color-mix(in srgb,var(--orange) 16%,transparent);color:var(--orange)}
.two{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.2fr);gap:40px}
.plab{font-size:14px;display:flex;justify-content:space-between}
.prog{height:8px;border-radius:99px;background:var(--card);overflow:hidden;margin:6px 0 14px}
.prog span{display:block;height:100%;background:var(--blue)}
.log{font-size:14px;color:var(--mute);margin:0;padding-left:18px}
.log li{margin:5px 0}
.hr{border-top:1px solid var(--rule)}
@media(max-width:820px){.top,.two{grid-template-columns:minmax(0,1fr)}.row{grid-template-columns:minmax(0,1fr) 3.5em}.row .bar{grid-column:1/-1;order:3}}
@media(max-width:600px){table{font-size:13px}th,td{padding:6px 4px}}
</style>

<section class="band"><div class="wrap top">
  <div>
    <h1>Picking the right patch when two agents disagree</h1>
    <p class="lede" id="lede"></p>
    <div class="upd" id="upd"></div>
  </div>
  <div class="kpis" id="kpis"></div>
</div></section>

<section class="band hr"><div class="wrap">
  <h2>Exactly one candidate is correct on about 1 in 5 issues</h2>
  <p class="sub">Real pairs of SWE-bench Verified submissions, scored by the official hidden tests (500 issues). Only the dark-blue share is where a selector can change the outcome.</p>
  <div class="rows" id="pairs"></div>
  <div class="legend"><span><i class="s1"></i>exactly one correct</span><span><i class="s2"></i>both correct</span><span><i class="s0"></i>neither correct</span></div>
</div></section>

<section class="band hr"><div class="wrap">
  <h2>Checklist: brief, proposal, midterm plan and feedback</h2>
  <p class="sub">Each item from the project brief, our proposal, the midterm plan and Furong's feedback, with status and when we expect it.</p>
  <div class="scroll"><table id="fb"></table></div>
</div></section>

<section class="band hr"><div class="wrap">
  <h2 id="seltitle">Selection accuracy where exactly one candidate is correct</h2>
  <p class="sub" id="selsub"></p>
  <div class="scroll"><table id="sel"></table></div>
</div></section>

<section class="band hr"><div class="wrap two">
  <div>
    <h2>Head-to-head, same issues</h2>
    <p class="sub">Wins and losses on the issues where exactly one candidate is correct. P vs B2 on held-out is the pre-registered comparison.</p>
    <div class="scroll"><table id="pairs2"></table></div>
  </div>
  <div>
    <h2>What the tests did</h2>
    <p class="sub">Per arm, over all finished issues (pilot + held-out).</p>
    <div class="scroll"><table id="util"></table></div>
  </div>
</div></section>

<section class="band hr"><div class="wrap two">
  <div><h2>Run progress</h2><div id="prog"></div></div>
  <div><h2>Candidate pool</h2><p class="sub">Agentless-1.5 vs OpenHands-2.1 on SWE-bench Verified.</p><div class="scroll"><table id="pool"></table></div></div>
</div></section>

<section class="band hr"><div class="wrap">
  <h2>Log</h2>
  <ul class="log" id="log"></ul>
</div></section>

<script>
{
const D = __DATA__;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const pct = x => x == null || isNaN(x) ? "–" : (100 * x).toFixed(1) + "%";
const a0 = D.a0 || {}, a1 = D.a1 || {}, S = D.summary || {}, P = D.progress || {};
document.getElementById("upd").textContent = "Updated " + D.updated;
document.getElementById("lede").innerHTML =
  "Two real repair agents, same issue, different patches. We generate tests from their differences, pick one, and check the pick against SWE-bench's hidden tests. " +
  "<b>" + esc(S.headline || "Static analyses done; LLM pilot running.") + "</b>";
const one = a1.B0 ? a1.B0.by_n_correct["1"] : null;
const k = [
  [pct(a0.family_pairs_mean_exactly_one), "of issues have exactly one correct candidate (mean over 10 system pairs)"],
  [pct(a1.oracle_overall_acc), "resolved with a perfect pick, vs " + pct(a1.B0 && a1.B0.overall_acc) + " with fixed order"],
  [one ? String(one.n) : "–", "issues where exactly one of Agentless / OpenHands is correct"],
  [S.best_arm ? pct(S.best_arm.acc) : pct(a1.SIM && a1.SIM.by_n_correct["1"].acc), S.best_arm ? S.best_arm.label : "no-LLM patch-consensus vote on those issues (fixed order: 48.1%)"]
];
document.getElementById("kpis").innerHTML = k.map(([v,l]) => `<div class="kpi"><div class="v num" style="text-align:left">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
const pairs = (a0.family_pairs || []).slice().sort((a,b) => b.n1 - a.n1);
document.getElementById("pairs").innerHTML = pairs.map(p => {
  const t = p.n0 + p.n1 + p.n2;
  return `<div class="row"><div>${esc(p.pair)}</div><div class="bar"><span class="s1" style="width:${100*p.n1/t}%"></span><span class="s2" style="width:${100*p.n2/t}%"></span><span class="s0" style="width:${100*p.n0/t}%"></span></div><div class="num">${(100*p.n1/t).toFixed(0)}%</div></div>`;
}).join("");
const SEL = D.sel || {}, BY = SEL.by || {}, ETA = (D.notes.eta || {});
const cols = [["pilot","Pilot"],["heldout","Held-out"]];
const pend = c => `<span class="pill todo">pending${ETA[c] ? " · " + esc(ETA[c]) : ""}</span>`;
const cellv = (v, c) => v && v.n ? `${v.k}/${v.n} <span style="color:var(--mute)">(${pct(v.k/v.n)})</span>` : pend(c);
const M = [
  ["B0","Fixed order","nothing"],
  ["SIM","Patch-consensus vote","3 other systems' patches, no LLM"],
  ["VOTE-B2","Behavior vote on B2's inputs","LLM inputs, no expected values"],
  ["VOTE-P","Behavior vote on P's inputs","LLM inputs, no expected values"],
  ["B1","Issue-only tests","LLM, issue + code"],
  ["B2","Candidate-aware tests","LLM, + both diffs"],
  ["P","Structured differences + justified expectations","LLM, + both diffs", true],
  ["B2-norev","B2 without reviewer","ablation"],
  ["P-norev","P without reviewer","ablation"]
];
const allE = {"B0": a1.B0?.by_n_correct["1"], "SIM": a1.SIM?.by_n_correct["1"]};
const doneN = c => (BY[c + "/1"] && BY[c + "/1"].B0 && BY[c + "/1"].B0.n) || 0;
const totN = {pilot:12, heldout:36};
document.getElementById("selsub").textContent = "Chance is 50%. Cells show correct picks / finished issues so far (target: 12 pilot, 36 held-out). Held-out P vs B2 is the pre-registered metric.";
document.getElementById("sel").innerHTML =
  `<thead><tr><th>Method</th><th>Uses</th>${cols.map(([c,l])=>`<th class="n">${l}</th>`).join("")}<th class="n">All 106 eligible</th></tr></thead><tbody>` +
  M.map(([k,name,uses,hl]) => `<tr class="${hl?"hl":""}"><td>${esc(k)} · ${esc(name)}</td><td style="color:var(--mute)">${esc(uses)}</td>${cols.map(([c]) => {
      const v = BY[c + "/1"] && BY[c + "/1"][k];
      const partial = v && v.n && doneN(c) < totN[c] ? ` <span style="color:var(--mute);font-size:12px">so far</span>` : "";
      return `<td class="n">${cellv(v, c)}${partial}</td>`; }).join("")}<td class="n">${allE[k] ? cellv({k:allE[k].correct,n:allE[k].n}) : '<span style="color:var(--mute)">needs LLM runs</span>'}</td></tr>`).join("") + "</tbody>";
const PP = SEL.paired || {};
const cmp = [["P","B2"],["P","B1"],["B2","B1"],["P","B0"],["P","SIM"],["P","VOTE-P"]];
document.getElementById("pairs2").innerHTML = `<thead><tr><th>Comparison</th>${cols.map(([c,l])=>`<th class="n">${l} W–L</th>`).join("")}</tr></thead><tbody>` +
  cmp.map(([a,b]) => `<tr class="${a==="P"&&b==="B2"?"hl":""}"><td>${a} vs ${b}</td>${cols.map(([c]) => { const v = PP[c+":"+a+"_vs_"+b]; return `<td class="n">${v && doneN(c) ? v.wins+"–"+v.losses+` <span style="color:var(--mute)">p=${v.p_sign}</span>` : pend(c)}</td>`; }).join("")}</tr>`).join("") + "</tbody>";
const U = SEL.utility || {};
document.getElementById("util").innerHTML = `<thead><tr><th>Arm</th><th class="n">Issues</th><th class="n">Usable tests</th><th class="n">Separates C1/C2</th><th class="n">Reproduces bug</th><th class="n">Rejects a correct patch</th><th class="n">Fallback</th><th class="n">Tokens</th></tr></thead><tbody>` +
  ["B1","B2","P"].map(a => { const u = U[a]; return u && u.issues ? `<tr><td>${a}</td><td class="n">${u.issues}</td><td class="n">${u.with_admitted_usable_tests}</td><td class="n">${u.with_discriminating_test}</td><td class="n">${u.bug_reproduced_issues ?? "–"}</td><td class="n">${u.harmful_rejection_issues ?? "–"}</td><td class="n">${u.fallback}</td><td class="n">${(u.mean_tokens/1000).toFixed(1)}k</td></tr>` : `<tr><td>${a}</td><td class="n" colspan="7">${pend("pilot")}</td></tr>`; }).join("") + "</tbody>";
const cs = D.notes.pool || null;
document.getElementById("pool").innerHTML = `<thead><tr><th>Stratum</th><th class="n">Eligible</th><th class="n">Pilot</th><th class="n">Held-out</th></tr></thead><tbody>` +
  [["Exactly one correct","1",12,36],["Both correct","2",6,12],["Neither correct","0",6,12]].map(([l,k,p,h]) => `<tr><td>${l}</td><td class="n">${a1.B0 ? a1.B0.by_n_correct[k].n : "–"}</td><td class="n">${p}</td><td class="n">${h}</td></tr>`).join("") +
  `<tr><td style="color:var(--mute)">Excluded (identical 31, missing 11)</td><td class="n">42</td><td></td><td></td></tr></tbody>`;
const sp = P.splits || [{name:"Pilot", done:0, total:24},{name:"Held-out", done:0, total:60}];
document.getElementById("prog").innerHTML = sp.map(s => `<div class="plab"><span>${esc(s.name)}${ETA[s.name==="Pilot"?"pilot":"heldout"] ? ' <span style="color:var(--mute)">· ETA ' + esc(ETA[s.name==="Pilot"?"pilot":"heldout"]) + "</span>" : ""}</span><span class="num">${s.done} / ${s.total} issues</span></div><div class="prog"><span style="width:${100*s.done/Math.max(1,s.total)}%"></span></div>`).join("") +
  `<p class="sub num" style="text-align:left">${P.calls ?? 0} model calls · ${((P.tokens||0)/1e6).toFixed(2)}M tokens · ${esc(P.model || "Claude Sonnet 5.5")} via Pro subscription</p>`;
const fb = (D.notes.checklist || []);
document.getElementById("fb").innerHTML = `<thead><tr><th>Feedback</th><th>What we did</th><th class="n">Status</th></tr></thead><tbody>` + fb.map(x => `<tr><td>${esc(x.item)}</td><td style="color:var(--mute)">${esc(x.detail)}</td><td class="n"><span class="pill ${esc(x.status)}">${x.status==="run"?"running":x.status==="todo"?"next":"done"}</span>${x.eta && x.status!=="done" ? `<div style="font-size:12px;color:var(--mute);margin-top:4px">ETA ${esc(x.eta)}</div>` : ""}</td></tr>`).join("") + "</tbody>";
document.getElementById("log").innerHTML = (D.notes.items || []).slice().reverse().map(x => `<li>${esc(x)}</li>`).join("");
}
</script>
"""

out = ROOT / "dashboard.html"
HEAD = ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n')
out.write_text(HEAD + TEMPLATE.replace("<style>", "<style>", 1).replace("__DATA__", json.dumps(data).replace("</", "<\\/"))
               .replace('</style>\n', '</style>\n</head><body>\n', 1) + "\n</body></html>\n")
print(out)
