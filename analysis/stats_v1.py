"""Unblinded statistics for the MiniMax-M4 2x2 CoT-language experiment.
Inputs: review/blind_scores.json (locked before unblinding), results/blind_key.json, results/process_metrics.json.
Outputs: review/stats_out.json + stdout tables."""
import json, os, random, statistics as st
from collections import defaultdict
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(REPO_ROOT, 'data', 'v1')
J = lambda *p: json.load(open(os.path.join(DATA_DIR, p[-1]), encoding='utf-8'))
scores = {r['blind_id']: r for r in J('review', 'blind_scores.json')['scores']}
key = J('results', 'blind_key.json')
pm = {r['run_id']: r for r in J('results', 'process_metrics.json')['runs']}
CONDS = ['EN-Bare', 'EN+Rule', 'ZH-Context', 'ZH-Full']
TASKS = ['code_1', 'code_2', 'logic_1', 'logic_2', 'zh_1', 'zh_2']
rows = []
for bid, k in key.items():
    s = scores[bid]; m = pm[k['run_id']]
    zc = m['cot_lang_clean'].get('zh_char_ratio')
    rows.append(dict(bid=bid, run=k['run_id'], task=k['task_id'], track=k['track'], cond=k['condition'],
                     zh_prompt=k['prompt_lang'] == 'zh', rule=bool(k['has_lang_rule']), rep=k['rep'],
                     score=s['score'], nat=s['zh_naturalness'], empty=bool(m.get('empty_answer')),
                     trunc=bool(m['truncated']), think=m['thinking_tokens'], out=m['output_tokens'],
                     think_chars=m['thinking_chars'], ans_chars=m['answer_chars'], elapsed=m['elapsed_s'],
                     dom=m['dominant_cot_lang'], zh_char=zc, zh_unit=m['cot_lang_clean'].get('zh_unit_ratio'),
                     init=m['drift']['initial_cot_lang'], z2e=m['drift']['zh_to_en_drift'], e2z=m['drift']['en_to_zh_drift'],
                     strong=m['strong_correction_count'], verify=m['verification_check_count'], chatter=m['rule_chatter_count']))
assert len(rows) == 72

def ms(v):
    v = [x for x in v if x is not None]
    if not v: return 'NA'
    return f"{st.mean(v):.2f}±{(st.stdev(v) if len(v) > 1 else 0):.2f} (n={len(v)})"

out = {}
print('=== 1. Manipulation check: dominant CoT language (zh/mixed/en) and mean clean zh_char_ratio per task x condition ===')
mc = {}
for t in TASKS:
    line = []
    for c in CONDS:
        g = [r for r in rows if r['task'] == t and r['cond'] == c]
        cnt = ''.join({'zh': 'Z', 'en': 'E', 'mixed': 'M'}.get(r['dom'], '?') for r in sorted(g, key=lambda r: r['rep']))
        line.append(f"{c}:{cnt}({st.mean([r['zh_char'] or 0 for r in g]):.2f})")
        mc[f'{t}|{c}'] = dict(dom=cnt, zh_char=round(st.mean([r['zh_char'] or 0 for r in g]), 3), init=''.join(r['init'][0] for r in sorted(g, key=lambda r: r['rep'])))
    print(t, ' '.join(line))
out['manipulation'] = mc
for c in CONDS:
    g = [r for r in rows if r['cond'] == c]
    print(c, 'dominant', {d: sum(r['dom'] == d for r in g) for d in ('zh', 'mixed', 'en')}, 'initial', {d: sum(r['init'] == d for r in g) for d in ('zh', 'mixed', 'en', 'none')})

print('\n=== 2. ITT per condition ===')
itt = {}
for c in CONDS:
    g = [r for r in rows if r['cond'] == c]
    d = dict(score=ms([r['score'] for r in g]), score_ex_logic2=ms([r['score'] for r in g if r['task'] != 'logic_2']),
             nat=ms([r['nat'] for r in g]), empty=sum(r['empty'] for r in g), trunc=sum(r['trunc'] for r in g),
             think=ms([r['think'] for r in g]), out=ms([r['out'] for r in g]), elapsed=ms([r['elapsed'] for r in g]),
             strong=ms([r['strong'] for r in g]), verify=ms([r['verify'] for r in g]), chatter_runs=sum(r['chatter'] > 0 for r in g),
             by_track={tr: ms([r['score'] for r in g if r['track'] == tr]) for tr in ('code', 'logic', 'zh')})
    itt[c] = d
    print(c, json.dumps(d, ensure_ascii=False))
out['itt'] = itt
print('\nper task x cond mean score / trunc count / think tokens mean')
tt = {}
for t in TASKS:
    cells = []
    for c in CONDS:
        g = [r for r in rows if r['task'] == t and r['cond'] == c]
        cells.append(f"{c}: {st.mean([r['score'] for r in g]):.2f} tr={sum(r['trunc'] for r in g)} emp={sum(r['empty'] for r in g)} th={st.mean([r['think'] for r in g]):.0f}")
        tt[f'{t}|{c}'] = dict(score=[r['score'] for r in sorted(g, key=lambda r: r['rep'])], trunc=sum(r['trunc'] for r in g), empty=sum(r['empty'] for r in g), think=[r['think'] for r in sorted(g, key=lambda r: r['rep'])])
    print(t, ' | '.join(cells))
out['task_cond'] = tt

# ---------- stratified permutation / bootstrap for 2x2 effects ----------
def effects(rs, f):
    cm = {}
    for c in CONDS:
        v = [f(r) for r in rs if r['cond'] == c and f(r) is not None]
        cm[c] = st.mean(v) if v else float('nan')
    return dict(lang=(cm['ZH-Context'] + cm['ZH-Full'] - cm['EN-Bare'] - cm['EN+Rule']) / 2,
                rule=(cm['EN+Rule'] + cm['ZH-Full'] - cm['EN-Bare'] - cm['ZH-Context']) / 2,
                inter=(cm['ZH-Full'] - cm['ZH-Context']) - (cm['EN+Rule'] - cm['EN-Bare']),
                enrule_vs_enbare=cm['EN+Rule'] - cm['EN-Bare'], zhfull_vs_zhctx=cm['ZH-Full'] - cm['ZH-Context'])

def perm_test(rs, f, B=20000, seed=7):
    rng = random.Random(seed)
    obs = effects(rs, f)
    by_task = defaultdict(list)
    for r in rs: by_task[r['task']].append(r)
    cnt = {k: 0 for k in obs}
    for _ in range(B):
        sh = []
        for t, g in by_task.items():
            labels = [r['cond'] for r in g]; rng.shuffle(labels)
            sh += [dict(r, cond=l) for r, l in zip(g, labels)]
        e = effects(sh, f)
        for k in obs:
            if abs(e[k]) >= abs(obs[k]) - 1e-12: cnt[k] += 1
    # bootstrap CI: resample within task x cond cells
    cells = defaultdict(list)
    for r in rs: cells[(r['task'], r['cond'])].append(r)
    boots = {k: [] for k in obs}
    for _ in range(4000):
        bs = []
        for g in cells.values(): bs += [rng.choice(g) for _ in g]
        e = effects(bs, f)
        for k in obs: boots[k].append(e[k])
    res = {}
    for k in obs:
        b = sorted(x for x in boots[k] if x == x)
        res[k] = dict(est=round(obs[k], 3), p_perm=round((cnt[k] + 1) / (B + 1), 4),
                      ci95=[round(b[int(0.025 * len(b))], 3), round(b[int(0.975 * len(b)) - 1], 3)] if b else None)
    return res

print('\n=== 3. 2x2 effects (task-stratified permutation, 20000; bootstrap 95% CI within cells) ===')
eff = {}
specs = {
    'score_all': (rows, lambda r: r['score']),
    'score_ex_logic2': ([r for r in rows if r['task'] != 'logic_2'], lambda r: r['score']),
    'score_nontrunc': ([r for r in rows if not r['trunc']], lambda r: r['score']),
    'truncated_rate': (rows, lambda r: 1.0 if r['trunc'] else 0.0),
    'empty_rate': (rows, lambda r: 1.0 if r['empty'] else 0.0),
    'thinking_tokens': (rows, lambda r: r['think']),
    'thinking_tokens_nontrunc': ([r for r in rows if not r['trunc']], lambda r: r['think']),
    'naturalness': ([r for r in rows if r['nat'] is not None], lambda r: r['nat']),
    'zh_char_ratio': (rows, lambda r: r['zh_char']),
}
for name, (rs, f) in specs.items():
    eff[name] = perm_test(rs, f)
    print(name, json.dumps(eff[name]))
out['effects'] = eff

# ---------- as-treated ----------
print('\n=== 4. As-treated by measured dominant CoT language (en vs zh; mixed reported separately) ===')
at = {}
for d in ('en', 'mixed', 'zh'):
    g = [r for r in rows if r['dom'] == d]
    at[d] = dict(n=len(g), score=ms([r['score'] for r in g]), trunc=sum(r['trunc'] for r in g), empty=sum(r['empty'] for r in g),
                 think=ms([r['think'] for r in g]), think_chars=ms([r['think_chars'] for r in g]), nat=ms([r['nat'] for r in g]),
                 strong=ms([r['strong'] for r in g]), by_task={t: sum(r['task'] == t for r in g) for t in TASKS})
    print(d, json.dumps(at[d], ensure_ascii=False))

def strat_diff(rs, f, gf, B=20000, seed=11):
    """mean over tasks (with both groups present) of within-task difference zh - en; stratified label permutation."""
    rng = random.Random(seed)
    by_task = defaultdict(list)
    for r in rs: by_task[r['task']].append(r)
    def stat(bt):
        diffs, w = [], []
        for t, g in bt.items():
            a = [f(r) for r in g if gf(r) == 'zh']; b = [f(r) for r in g if gf(r) == 'en']
            if a and b:
                diffs.append(st.mean(a) - st.mean(b)); w.append(t)
        return (st.mean(diffs) if diffs else float('nan')), w
    obs, used = stat(by_task)
    c = 0
    for _ in range(B):
        bt = {}
        for t, g in by_task.items():
            labs = [gf(r) for r in g]; rng.shuffle(labs)
            bt[t] = [dict(r, _g=l) for r, l in zip(g, labs)]
        e, _ = stat({t: g for t, g in bt.items()}) if False else (None, None)
        # recompute with shuffled labels
        diffs = []
        for t, g in bt.items():
            a = [f(r) for r in g if r['_g'] == 'zh']; b = [f(r) for r in g if r['_g'] == 'en']
            if a and b: diffs.append(st.mean(a) - st.mean(b))
        if diffs and abs(st.mean(diffs)) >= abs(obs) - 1e-12: c += 1
    return dict(est=round(obs, 3), p_perm=round((c + 1) / (B + 1), 4), tasks_used=used)

gf = lambda r: r['dom']
at_tests = {
    'score_all': strat_diff([r for r in rows if r['dom'] in ('zh', 'en')], lambda r: r['score'], gf),
    'score_nontrunc': strat_diff([r for r in rows if r['dom'] in ('zh', 'en') and not r['trunc']], lambda r: r['score'], gf),
    'trunc': strat_diff([r for r in rows if r['dom'] in ('zh', 'en')], lambda r: 1.0 if r['trunc'] else 0.0, gf),
    'think_tokens': strat_diff([r for r in rows if r['dom'] in ('zh', 'en')], lambda r: r['think'], gf),
    'think_tokens_nontrunc': strat_diff([r for r in rows if r['dom'] in ('zh', 'en') and not r['trunc']], lambda r: r['think'], gf),
    'naturalness': strat_diff([r for r in rows if r['dom'] in ('zh', 'en') and r['nat'] is not None], lambda r: r['nat'], gf),
}
for k, v in at_tests.items(): print('as-treated zh-en', k, v)
out['as_treated'] = dict(groups=at, tests=at_tests)

print('\n=== 5. Truncated runs ===')
tr = [r for r in rows if r['trunc']]
for r in sorted(tr, key=lambda r: (r['task'], r['cond'], r['rep'])):
    print(r['run'], 'empty' if r['empty'] else 'partial', 'dom', r['dom'], f"zh_char={r['zh_char']}", 'think_chars', r['think_chars'], 'score', r['score'])
out['truncated'] = [dict(run=r['run'], empty=r['empty'], dom=r['dom'], zh_char=r['zh_char'], think_chars=r['think_chars'], score=r['score']) for r in tr]
print('\nRule chatter runs:', [(r['run'], r['chatter']) for r in rows if r['chatter'] > 0])
out['rows'] = rows
out_path = os.path.join(DATA_DIR, 'stats_out.json')
if os.environ.get('WRITE_STATS_OUT') == '1':
    json.dump(out, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
else:
    committed = json.load(open(out_path, encoding='utf-8'))
    assert out == committed, 'Phase 1 stats mismatch vs committed stats_out.json!'
    print('[VERIFIED] Phase 1: 100% exact match with committed data/v1/stats_out.json')
