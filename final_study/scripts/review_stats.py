"""Numbers added in response to reviewer-style feedback: image provenance, paired-difference CIs, no-review
ablation (incl. harmful rejection), P's analysis contents (RQ1), time and call accounting."""
import json, glob, math, collections, re, sys, pathlib
import sys as _sys, pathlib as _pl; _sys.path.insert(0, str(_pl.Path(__file__).resolve().parents[1])); import paths as _P
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from analyze import usable_tests
R = str(_P.RUNS)
out = {}
img = {}
for sp in ['pilot', 'heldout', 'ext', 'heldout_qwen', 'pilot_qwen', 'ext_qwen', 'pair2_qwen', 'pair3_qwen', 'pair4_qwen',
           'heldout_devstral-small', 'heldout_gpt-oss-120b']:
    c = collections.Counter()
    for f in glob.glob(f'{R}/{sp}/*/result.json'):
        im = json.load(open(f)).get('image', 'docker.io')
        c['ghcr' if 'ghcr' in im else 'dockerhub'] += 1
    img[sp] = dict(c)
out['images'] = img


def wilson(k, n, z=1.96):
    p = k / n; d = 1 + z * z / n; c = p + z * z / (2 * n); r = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - r) / d, (c + r) / d


def newcombe(a, b, c, d):  # paired proportions, Newcombe (1998) method 10
    n = a + b + c + d; p1 = (a + b) / n; p2 = (a + c) / n; l1, u1 = wilson(a + b, n); l2, u2 = wilson(a + c, n)
    den = math.sqrt((a + b) * (c + d) * (a + c) * (b + d)) or 1; phi = (a * d - b * c) / den; D = p1 - p2
    dl = math.sqrt((p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2)
    du = math.sqrt((u1 - p1) ** 2 - 2 * phi * (u1 - p1) * (p2 - l2) + (p2 - l2) ** 2)
    return round(100 * D, 1), round(100 * (D - dl), 1), round(100 * (D + du), 1)


o = json.load(open(pathlib.Path(__file__).resolve().parents[1] / 'results' / 'selection_results.json'))
diff = {}
for name, sps in [('sonnet_heldout', ['heldout']), ('qwen_pooled', ['heldout_qwen', 'ext_qwen', 'pilot_qwen', 'pair2_qwen', 'pair3_qwen', 'pair4_qwen']),
                  ('devstral_heldout', ['heldout_devstral-small']), ('gptoss_heldout', ['heldout_gpt-oss-120b'])]:
    rows = [r for r in o['rows'] if r['split'] in sps and r['n_correct'] == 1]
    if not rows:
        continue
    for x, y in [('P', 'B2'), ('B2-norev', 'B2'), ('P-norev', 'P')]:
        a = sum(r['correct'][x] and r['correct'][y] for r in rows); b = sum(r['correct'][x] and not r['correct'][y] for r in rows)
        c = sum(r['correct'][y] and not r['correct'][x] for r in rows); d = len(rows) - a - b - c
        diff[f'{name}:{x}-{y}'] = {'n': len(rows), 'discordant': [b, c], 'diff_ci_pct': newcombe(a, b, c, d)}
out['paired_diff'] = diff
nr = {}
for sp in ['heldout', 'heldout_qwen', 'heldout_devstral-small', 'heldout_gpt-oss-120b']:
    b = o['by'].get(sp + '/1')
    if b and b['B0']['n']:
        nr[sp] = {m: b[m]['k'] for m in ['B1', 'B2', 'P', 'B1-norev', 'B2-norev', 'P-norev']} | {'n': b['B0']['n']}
out['norev'] = nr
harm = {}
for a in ['B1', 'B2', 'P']:
    h = [0, 0]
    for f in glob.glob(f'{R}/heldout/*/result.json'):
        r = json.load(open(f)); rec = r['arms'][a]; fin = rec.get('final') or {}
        for i, adm in enumerate([rec.get('admitted') or [], list(fin)]):
            t = usable_tests(fin, adm)
            h[i] += any(r['labels'][v] and any(fin[fn][v][0]['status'] != 'pass' for fn in t) for v in ('C1', 'C2'))
    harm[a] = {'with_review': h[0], 'without_review': h[1]}
out['harmful_rejection_heldout'] = harm
nd = []; src = collections.Counter(); parsed = total = 0
for sp in ['heldout', 'pilot']:
    for f in glob.glob(f'{R}/{sp}/*/result.json'):
        r = json.load(open(f)); an = r['arms']['P'].get('analysis'); total += 1
        try:
            d = json.loads(an)['differences']; parsed += 1
        except Exception:
            continue
        nd.append(len(d))
        for x in d:
            j = (x.get('justification') or '')
            if 'AMBIGUOUS' in j.upper(): src['ambiguous'] += 1
            elif re.search(r'\bissue\b', j, re.I): src['issue text'] += 1
            elif re.search(r'doc|docstring', j, re.I): src['documentation'] += 1
            else: src['original-code contract'] += 1
            src['tested'] += bool(x.get('test'))
out['p_analysis'] = {'parsed': parsed, 'issues': total, 'diffs_mean': round(sum(nd) / max(1, len(nd)), 2),
                     'diffs_total': sum(nd), 'sources': dict(src)}
tm = {}
for sp in ['heldout', 'heldout_qwen', 'heldout_devstral-small']:
    s = [json.load(open(f))['seconds'] for f in glob.glob(f'{R}/{sp}/*/result.json')]
    if s: tm[sp] = {'n': len(s), 'median_s': sorted(s)[len(s) // 2], 'total_h': round(sum(s) / 3600, 1)}
out['time'] = tm
calls = toks = 0; by_model = collections.Counter()
for f in glob.glob(f'{R}/*/*/llm_calls.jsonl'):
    for l in open(f):
        d = json.loads(l); calls += 1; toks += d.get('tokens', 0); by_model[d.get('model')] += 1
out['calls'] = {'total': calls, 'tokens': toks, 'by_model': dict(by_model)}
(pathlib.Path(__file__).resolve().parents[1] / 'results' / 'review_stats.json').write_text(json.dumps(out, indent=1))
print(json.dumps(out, indent=1))
