"""Report figures (PDF + PNG preview) from results/*.json. Minimal style: one blue accent, greys, thin marks.
Categorical slots follow the dataviz reference palette in fixed order."""
import json, math, pathlib, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

HERE = pathlib.Path(__file__).resolve().parents[1]
R = HERE / "results"
OUTS = [pathlib.Path(p) for p in sys.argv[1:]] or [HERE.parent / "final_report" / "figs"]
for o in OUTS:
    o.mkdir(parents=True, exist_ok=True)

INK, INK2, GRID = "#191919", "#666666", "#e5e5ea"
BLUE, LBLUE, GREY, LGREY = "#257de0", "#a8cdf5", "#8e8e93", "#d2d2d7"
CAT = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17"]  # reference order
import os
SLIDE = os.environ.get("FIG_SLIDE") == "1"  # slide versions: larger text, slide background
plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": ["Helvetica", "Arial", "DejaVu Sans"],
                     "font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2,
                     "ytick.color": INK2, "text.color": INK, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.titlesize": 10, "axes.titleweight": "bold", "axes.titlelocation": "left",
                     "legend.frameon": False, "pdf.fonttype": 42})
if SLIDE:
    plt.rcParams.update({"font.size": 11, "figure.facecolor": "#FBFBFD", "axes.facecolor": "#FBFBFD",
                         "savefig.facecolor": "#FBFBFD"})


def save(fig, name):
    fig.tight_layout()
    for o in OUTS:
        fig.savefig(o / f"{name}.pdf")
        fig.savefig(o / f"{name}.png", dpi=300 if SLIDE else 180)
    plt.close(fig)


def wilson(k, n, z=1.96):
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - r) / d, (c + r) / d


a0 = json.loads((R / "a0_headroom.json").read_text())
sel = json.loads((R / "selection_results.json").read_text())
fa = json.loads((R / "failure_analysis.json").read_text()) if (R / "failure_analysis.json").exists() else {}

# 1. headroom: stacked horizontal bars per system pair
pairs = sorted(a0["family_pairs"], key=lambda p: p["n1"])
fig, ax = plt.subplots(figsize=(6.2, 3.0))
for i, p in enumerate(pairs):
    t = p["n0"] + p["n1"] + p["n2"]; x = 0
    for v, c in ((p["n1"], BLUE), (p["n2"], LBLUE), (p["n0"], LGREY)):
        ax.barh(i, 100 * v / t, left=x, color=c, height=0.66, edgecolor="white", linewidth=1.5)
        x += 100 * v / t
    ax.text(100 * p["n1"] / t / 2, i, f"{100 * p['n1'] / t:.0f}%", va="center", ha="center", color="white", fontsize=8,
            fontweight="bold")
ax.set_yticks(range(len(pairs)), [p["pair"] for p in pairs], fontsize=8)
ax.set_xlim(0, 100); ax.set_xlabel("% of 500 SWE-bench Verified issues")
ax.tick_params(axis="y", length=0)
h = [plt.Rectangle((0, 0), 1, 1, color=c) for c in (BLUE, LBLUE, LGREY)]
ax.legend(h, ["Exactly one correct", "Both correct", "Neither correct"], ncol=3, loc="lower left",
          bbox_to_anchor=(0, 1.0), fontsize=8, handlelength=1, columnspacing=1.2)
save(fig, "fig_headroom")

# 2. held-out (pre-registered) accuracy with Wilson CIs
order = [("B0", "Fixed order (B0)"), ("SIM", "Patch similarity (SIM)"), ("B1", "Issue-only tests (B1)"),
         ("B2", "Candidate-aware tests (B2)"), ("P", "Justified expected values (P)"),
         ("VOTE-B2", "Vote on B2's test inputs"), ("B2-norev", "B2 without reviewer"), ("P-norev", "P without reviewer")]
if SLIDE:  # plainer labels for the talk
    order = [("B0", "Always pick the first patch"), ("SIM", "Most like other agents' patches"),
             ("B1", "Issue-only tests"), ("B2", "Both-patch tests"),
             ("P", "Justified tests (ours)"), ("VOTE-B2", "Vote on both-patch test inputs"),
             ("B2-norev", "Both-patch, no reviewer"), ("P-norev", "Justified, no reviewer")]
by = sel["by"]["heldout/1"]
pool = json.load(open(R / "pooled_sonnet.json"))["arms"]
fig, ax = plt.subplots(figsize=(6.2, 3.3))
for i, (m, lab) in enumerate(order[::-1]):
    c = BLUE if m == "P" else (INK if m == "B2" else GREY)
    for dy, k, n, solid in ((0.17, pool[m]["k"], 316, True), (-0.17, by[m]["k"], by[m]["n"], False)):
        lo, hi = wilson(k, n)
        ax.plot([100 * lo, 100 * hi], [i + dy] * 2, color=c, lw=2 if solid else 1, alpha=1 if solid else 0.45,
                solid_capstyle="round")
        ax.plot(100 * k / n, i + dy, "o", color=c if solid else "white", ms=6 if solid else 5, mec=c, mew=1.3,
                alpha=1 if solid else 0.8)
    ax.text(101, i + 0.17, f"{pool[m]['k']}/316", va="center", fontsize=7.5, color=INK)
    ax.text(101, i - 0.17, f"{by[m]['k']}/{by[m]['n']}", va="center", fontsize=7, color=INK2)
ax.axvline(50, color=LGREY, lw=1, ls=(0, (3, 3))); ax.text(50.5, len(order) - 0.45, "chance", fontsize=7, color=INK2)
ax.set_yticks(range(len(order)), [l for _, l in order[::-1]], fontsize=8); ax.tick_params(axis="y", length=0)
ax.set_xlim(25, 108); ax.set_xlabel("% correct picks, with 95% interval" if SLIDE else
                                     "Correct choices on decisive issues (%, with 95% Wilson interval)")
from matplotlib.lines import Line2D
ax.legend([Line2D([], [], marker="o", color=INK, lw=2, ms=6), Line2D([], [], marker="o", color=INK, mfc="white", lw=1, alpha=0.6, ms=5)],
          ["all 316 test issues", "pre-registered 36 held-out issues"], loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2,
          fontsize=7.5, handlelength=1.6)
ax.grid(axis="x", color=GRID, lw=0.6); ax.set_axisbelow(True)
save(fig, "fig_heldout")

PLAIN = {"B0": "First patch", "B1": "Issue-only", "B2": "Both-patch", "P": "Justified (ours)"}
# 3. why choices go wrong: stacked bars per arm, Sonnet held-out vs Qwen (pooled over all its decisive sets)
cats = [("withheld", "Reviewer withheld the deciding test"), ("misled", "Admitted test favored wrong patch"),
        ("no_separation", "No test told the patches apart"), ("broken", "Tests did not run"), ("no_tests", "No tests written")]
groups = [("Sonnet 5.5", ["heldout"]), ("Qwen3-Coder-30B", ["heldout_qwen", "ext_qwen", "pair2_qwen", "pair3_qwen", "pair4_qwen"]),
          ("Devstral-Small", ["heldout_devstral-small"])]
if fa:
    fig, ax = plt.subplots(figsize=(6.2, 3.4))
    ylabels, y = [], 0
    for gname, sps in groups:
        for a in ["B1", "B2", "P"]:
            tot = {c: sum(fa[s]["categories"][a].get(c, 0) for s in sps if s in fa) for c, _ in cats}
            n = sum(fa[s]["n_decisive"] for s in sps if s in fa)
            if not n:
                continue
            x = 0
            for j, (c, _) in enumerate(cats):
                v = 100 * tot[c] / n
                ax.barh(y, v, left=x, color=CAT[j], height=0.7, edgecolor="white", linewidth=1.2)
                x += v
            ax.text(x + 0.8, y, f"{x:.0f}%", va="center", fontsize=7.5, color=INK2)
            ylabels.append((y, f"{gname} · {PLAIN[a] if SLIDE else a}")); y += 1
        y += 0.6
    ax.set_yticks([t for t, _ in ylabels], [l for _, l in ylabels], fontsize=7.5); ax.tick_params(axis="y", length=0)
    ax.invert_yaxis(); ax.set_xlabel("Wrong choices as % of decisive issues, by cause"); ax.set_xlim(0, 60)
    h = [plt.Rectangle((0, 0), 1, 1, color=CAT[j]) for j in range(len(cats))]
    ax.legend(h, [l for _, l in cats], fontsize=7, loc="upper left", bbox_to_anchor=(0, -0.2), ncol=3,
              handlelength=1, columnspacing=1.0)
    save(fig, "fig_failures")

# 4. cross-model: accuracy per arm vs fixed order, held-out decisive
models = [("Sonnet 5.5", "heldout"), ("Qwen3-Coder-30B", "heldout_qwen"), ("Devstral-Small", "heldout_devstral-small"),
          ("gpt-oss-120b", "heldout_gpt-oss-120b")]
models = [(m, s) for m, s in models if sel["by"].get(s + "/1", {}).get("B0", {}).get("n")]
fig, ax = plt.subplots(figsize=(6.2, 2.4))
arms = [(a, c, PLAIN[a] if SLIDE else a) for a, c in (("B0", LGREY), ("B1", GREY), ("B2", INK), ("P", BLUE))]
w = 0.18
for i, (m, s) in enumerate(models):
    b = sel["by"][s + "/1"]
    for j, (a, c, lab) in enumerate(arms):
        v = 100 * b[a]["k"] / b[a]["n"]; lo, hi = wilson(b[a]["k"], b[a]["n"])
        ax.bar(i + (j - 1.5) * w, v, width=w - 0.02, color=c, label=lab if i == 0 else None)
        ax.plot([i + (j - 1.5) * w] * 2, [100 * lo, 100 * hi], color=INK2, lw=0.8)
ax.axhline(50, color=INK2, lw=0.8, ls=(0, (3, 3)))
ax.set_xticks(range(len(models)), [f"{m}\nn = {sel['by'][s + '/1']['B0']['n']}" for m, s in models])
ax.set_ylim(0, 100); ax.set_ylabel("% correct choices")
ax.grid(axis="y", color=GRID, lw=0.6); ax.set_axisbelow(True); ax.tick_params(axis="x", length=0)
ax.legend(ncol=4, loc="lower left", bbox_to_anchor=(0, 1.0), fontsize=8, handlelength=1)
save(fig, "fig_models")

# 5. token budget sweep (Qwen, held-out decisive issues common to all runs; same numbers as the text)
rbp = R / "repeats_budget.json"
if rbp.exists():
    bud = json.loads(rbp.read_text())["budget"]
    caps = sorted(int(c) for c in bud)
    fig, ax = plt.subplots(figsize=(3.4, 2.4))
    ends = []
    for a, c in (("B1", GREY), ("B2", INK), ("P", BLUE)):
        ys = [100 * bud[str(k)][a] / bud[str(k)]["n"] for k in caps]
        ax.plot(caps, ys, "-o", color=c, lw=2, ms=5, mec="white", mew=1)
        ends.append([ys[-1], a, c])
    ends.sort()
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 3.5)
    for yv, a, c in ends:
        ax.text(caps[-1] + 1.5, yv, a, va="center", fontsize=8, color=c)
    ax.axhline(50, color=INK2, lw=0.8, ls=(0, (3, 3)))
    ax.set_xlabel("Token cap per method (k)"); ax.set_ylabel(f"% correct choices (n = {bud[str(caps[0])]['n']})"); ax.set_ylim(30, 80)
    ax.set_xticks(caps); ax.grid(axis="y", color=GRID, lw=0.6); ax.set_axisbelow(True)
    save(fig, "fig_budget")
print("figures written to", [str(o) for o in OUTS])
