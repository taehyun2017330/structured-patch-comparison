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
  <h2 id="seltitle">Selection accuracy where exactly one candidate is correct</h2>
  <p class="sub" id="selsub"></p>
  <div class="scroll"><table id="sel"></table></div>
</div></section>

<section class="band hr"><div class="wrap two">
  <div><h2>Run progress</h2><div id="prog"></div></div>
  <div><h2>Midterm feedback</h2><div class="scroll"><table id="fb"></table></div></div>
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
const cols = S.columns || ["pilot", "held-out"];
const cell = v => v && v.n ? `${v.k}/${v.n} <span style="color:var(--mute)">(${pct(v.k/v.n)})</span>` : "–";
const rows = S.table || [
  {arm:"B0 · fixed order", uses:"nothing", cells:{"pilot":{k:a1.B0_pilot_one_correct?.[0],n:a1.B0_pilot_one_correct?.[1]},"held-out":{k:a1.B0_heldout_one_correct?.[0],n:a1.B0_heldout_one_correct?.[1]}}, all:one},
  {arm:"SIM · patch-consensus vote", uses:"3 other systems' patches", cells:{"pilot":{k:a1.SIM_pilot_one_correct?.[0],n:a1.SIM_pilot_one_correct?.[1]},"held-out":{k:a1.SIM_heldout_one_correct?.[0],n:a1.SIM_heldout_one_correct?.[1]}}, all:a1.SIM?.by_n_correct["1"]},
  {arm:"VOTE · behavior vote on generated inputs", uses:"inputs, no expectations", cells:{}},
  {arm:"B1 · issue-only tests", uses:"LLM", cells:{}},
  {arm:"B2 · candidate-aware tests", uses:"LLM", cells:{}},
  {arm:"P · structured differences + justified expectations", uses:"LLM", cells:{}, hl:true}
];
document.getElementById("selsub").textContent = S.sel_sub || "Chance is 50%. Each cell is correct picks / issues. LLM arms fill in as issues finish.";
document.getElementById("sel").innerHTML =
  `<thead><tr><th>Method</th><th>Uses</th>${cols.map(c=>`<th class="n">${esc(c)}</th>`).join("")}<th class="n">all eligible</th></tr></thead><tbody>` +
  rows.map(r => `<tr class="${r.hl?"hl":""}"><td>${esc(r.arm)}</td><td style="color:var(--mute)">${esc(r.uses)}</td>${cols.map(c => `<td class="n">${cell((r.cells||{})[c] && {k:(r.cells[c]).k,n:(r.cells[c]).n})}</td>`).join("")}<td class="n">${r.all ? cell({k:r.all.correct,n:r.all.n}) : "–"}</td></tr>`).join("") + "</tbody>";
const sp = P.splits || [{name:"Smoke test", done:0, total:1},{name:"Pilot", done:0, total:24},{name:"Held-out", done:0, total:60}];
document.getElementById("prog").innerHTML = sp.map(s => `<div class="plab"><span>${esc(s.name)}</span><span class="num">${s.done} / ${s.total} issues</span></div><div class="prog"><span style="width:${100*s.done/Math.max(1,s.total)}%"></span></div>`).join("") +
  `<p class="sub num" style="text-align:left">${P.calls ?? 0} model calls · ${((P.tokens||0)/1e6).toFixed(2)}M tokens · ${esc(P.model || "Claude Sonnet 5.5")} via Pro subscription</p>` +
  (P.eta ? `<p class="sub" style="text-align:left">${esc(P.eta)}</p>` : "");
const fb = (D.notes.feedback || []);
document.getElementById("fb").innerHTML = "<tbody>" + fb.map(([t,s]) => `<tr><td>${esc(t)}</td><td class="n"><span class="pill ${esc(s)}">${s==="run"?"running":s==="todo"?"next":"done"}</span></td></tr>`).join("") + "</tbody>";
document.getElementById("log").innerHTML = (D.notes.items || []).slice().reverse().map(x => `<li>${esc(x)}</li>`).join("");
}
</script>
"""

out = ROOT / "dashboard.html"
out.write_text(TEMPLATE.replace("__DATA__", json.dumps(data).replace("</", "<\\/")))
print(out)
