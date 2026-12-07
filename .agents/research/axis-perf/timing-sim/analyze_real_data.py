"""Offline analysis of existing real-run artifacts (read-only, no device).

Three sections:

A. probe.json from .runtime/axis-stage2/probes/* (probe_ticks.py) -- per-tick wall
   stamps, clock values and tick_ms.  Derives:
     * tick-period distribution (p50/p95/p99/max, slow-read rate);
     * the running rate of the game clock (real ms per game second) after
       excluding cut-in freezes, which validates (or not) the 1000/speed model;
     * the freezes themselves (real duration distribution).
B. run report.json axis_evidence -- published per-run tick statistics.
C. native/*.json receipt mtimes -- action-chain real durations (menu click, paused
   page read, per-toggle readback, resume click, whole pause cycle).  The receipt
   is written when `run()` returns, so consecutive mtimes give node durations.

Outputs: timing-sim/out/real_data.md / .json
"""
import json
import os
import re
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / 'out'
RUNTIME = Path(r'D:\Project\maa\Maa-PCR\.runtime\axis-stage2')


def _load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


# ---------------------------------------------------------------------------
# A. probes
# ---------------------------------------------------------------------------
def probe_stats(path):
    rows = _load(path)
    valid = [r for r in rows if 'remaining' in r and 'stamp' in r]
    ticks = [r['tick_ms'] for r in valid if 'tick_ms' in r]
    gaps = [r['gap_ms'] for r in valid if r.get('gap_ms') is not None]

    # equal-clock segments
    segs = []
    start = 0
    for i in range(1, len(valid) + 1):
        if i == len(valid) or valid[i]['remaining'] != valid[start]['remaining']:
            segs.append(dict(clock=valid[start]['remaining'], first=valid[start]['stamp'],
                             last=valid[i - 1]['stamp'], n=i - start))
            start = i
    wall = valid[-1]['stamp'] - valid[0]['stamp']
    clock_span = valid[0]['remaining'] - valid[-1]['remaining']
    # a cut-in freeze is an equal-clock run that lasts far longer than the tick
    tick_p50 = statistics.median(ticks)
    long_run = max(0.8, 4 * tick_p50 / 1000.0)          # seconds
    stalls = [s for s in segs if s['last'] - s['first'] >= long_run]
    stall_time = sum(s['last'] - s['first'] for s in stalls)
    # per-boundary estimate: dt between the last samples of two adjacent
    # equal-clock segments divided by the clock drop
    boundary = []
    for a, b in zip(segs, segs[1:]):
        drop = a['clock'] - b['clock']
        dt = (b['last'] - a['last']) * 1000.0
        if drop > 0 and dt > 0 and (a['last'] - a['first'] < 0.8) and (b['last'] - b['first'] < 0.8):
            boundary.append(dt / drop)
    boundary.sort()
    # The per-boundary estimate (wall time between the last samples of two
    # adjacent equal-clock segments, divided by the clock drop) is the robust
    # running-rate estimate; it is immune to how much of a cut-in was sampled.
    running_second = boundary[len(boundary) // 2] if boundary else None
    return dict(
        path=str(path), samples=len(valid),
        wall_span_ms=round(wall * 1000.0, 1),
        clock_span=clock_span,
        tick_ms=dict(mean=round(statistics.mean(ticks), 1),
                     p50=round(tick_p50, 1),
                     p95=round(sorted(ticks)[int(len(ticks) * .95)], 1),
                     p99=round(sorted(ticks)[int(len(ticks) * .99)], 1),
                     max=round(max(ticks), 1),
                     slow_over_800=int(sum(t > 800 for t in ticks))),
        gap_ms=dict(p50=round(statistics.median(gaps), 1),
                    p95=round(sorted(gaps)[int(len(gaps) * .95)], 1),
                    max=round(max(gaps), 1)),
        running_second_ms=round(running_second, 1) if running_second else None,
        boundary_ms=dict(n=len(boundary),
                         p50=round(boundary[len(boundary) // 2], 1) if boundary else None),
        stalls=[dict(clock=s['clock'], n=s['n'], wall_ms=round((s['last'] - s['first']) * 1000, 1))
                for s in stalls],
        stalls_total_ms=round(stall_time * 1000.0, 1),
    )


# ---------------------------------------------------------------------------
# B. run reports
# ---------------------------------------------------------------------------
def report_tick_evidence(path):
    doc = _load(path)
    found = []

    def walk(node):
        if isinstance(node, dict):
            if 'mean_tick_ms' in node or 'max_tick_ms' in node:
                found.append(dict(mean_tick_ms=node.get('mean_tick_ms'),
                                  max_tick_ms=node.get('max_tick_ms'),
                                  ticks=node.get('ticks'),
                                  slowest=node.get('slowest_ticks')))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(doc)
    return dict(path=str(path), evidence=found)


# ---------------------------------------------------------------------------
# C. action chain from receipt mtimes
# ---------------------------------------------------------------------------
def receipts(native_dir):
    out = []
    for path in sorted(Path(native_dir).glob('*.json')):
        match = re.match(r'(\d+)-(.+)\.json', path.name)
        if match:
            out.append((int(match.group(1)), match.group(2),
                        os.stat(path).st_mtime_ns / 1e9))
    return out


def action_stats(native_dir):
    rows = receipts(native_dir)
    # duration of a receipt = its mtime minus the previous receipt's mtime (the
    # previous run() returned before this one was dispatched).
    deltas = {}
    for previous, current in zip(rows, rows[1:]):
        deltas.setdefault(current[1], []).append(current[2] - previous[2])
    # pause cycles: AXOpenMenu -> ... -> AXOpeningResume
    cycles = []
    i = 0
    while i < len(rows):
        if rows[i][1] == 'AXOpenMenu':
            j = i + 1
            toggles = 0
            while j < len(rows) and rows[j][1] != 'AXOpeningResume':
                if rows[j][1].startswith('AXOpeningSet') or rows[j][1] == 'AXOpeningAuto':
                    toggles += 1
                j += 1
            if j < len(rows):
                cycles.append(dict(toggles=toggles,
                                   open_to_resume_s=round(rows[j][2] - rows[i][2], 3),
                                   nodes=[r[1] for r in rows[i:j + 1]],
                                   resume_to_next_s=(round(rows[j + 1][2] - rows[j][2], 3)
                                                     if j + 1 < len(rows) else None)))
                i = j + 1
                continue
        i += 1
    summary = {}
    for node, values in deltas.items():
        values = sorted(values)
        summary[node] = dict(n=len(values), p50=round(values[len(values) // 2], 3),
                             max=round(values[-1], 3))
    return dict(native_dir=str(native_dir), nodes=summary,
                cycles=cycles,
                cycle_mean_s=(round(statistics.mean(c['open_to_resume_s'] for c in cycles), 3)
                              if cycles else None))


RUNS = ['runs/20261122-235328',     # dev 2x full axis
        'runs/20261123-000839',     # dev 1x full axis
        'gui-saved-axis-run',       # GUI Owner 2x full axis
        'gui-samesec-run',          # GUI same-second chain test
        'runs/20261122-144044']     # old-model 2x run


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    result = dict(probes=[], reports=[], actions=[])

    probe_dir = RUNTIME / 'probes'
    if probe_dir.exists():
        for path in sorted(probe_dir.glob('*/probe.json')):
            result['probes'].append(probe_stats(path))

    for path in sorted(RUNTIME.glob('runs/*/report.json')) + sorted(RUNTIME.glob('gui-*run/report.json')):
        result['reports'].append(report_tick_evidence(path))

    for run in RUNS:
        native = RUNTIME / run / 'native'
        if native.exists():
            result['actions'].append(action_stats(native))

    (OUT / 'real_data.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# 真实运行片段统计（只读派生，用来给仿真参数定标）', '',
             '## A. probe_ticks.py 逐 tick 样本（全部 `resumed ... speed 2`）', '',
             '`running second` = 相邻等时钟段最后一个样本的间隔 / 时钟跨越的秒数（中位数）；'
             '2x 名义值 500ms。注意 14:36 与 14:38 两次 probe 测得约 456ms，'
             '与 14:30 的 507ms 不一致（约 10%），见报告“不确定点”。', '',
             '| probe | n | wall(s) | clock(s) | tick p50/p95/p99/max (ms) | 慢读>800ms '
             '| 运行秒中位 (ms) | 冻结段数/总秒 |', '|---|---:|---:|---:|---|---:|---:|---|']
    for p in result['probes']:
        t = p['tick_ms']
        lines.append('| {} | {} | {:.1f} | {} | {}/{}/{}/{} | {} | {} | {}/{} |'.format(
            Path(p['path']).parent.name, p['samples'], p['wall_span_ms'] / 1000,
            p['clock_span'], t['p50'], t['p95'], t['p99'], t['max'], t['slow_over_800'],
            p['running_second_ms'], len(p['stalls']),
            round(p['stalls_total_ms'] / 1000, 1)))
    lines += ['', '## B. 运行报告已发布的 tick 统计', '',
              '| report | ticks | mean (ms) | max (ms) | slowest 5 (ms) |',
              '|---|---:|---:|---:|---|']
    for r in result['reports']:
        for e in r['evidence']:
            slow = ', '.join(str(s.get('tick_ms')) for s in (e.get('slowest') or [])[:5])
            lines.append('| {} | {} | {} | {} | {} |'.format(
                Path(r['path']).parent.name, e.get('ticks'), e.get('mean_tick_ms'),
                e.get('max_tick_ms'), slow))
    lines += ['', '## C. 动作链真实耗时（receipt mtime 差）', '',
              '节点耗时 = 该节点 receipt mtime − 上一个节点 receipt mtime。'
              '`AXOpeningSet` 是“点击 + 下一页整页读回确认”的一次完整切换；'
              '`AXOpeningResume` 是“点击返回 + 返回前的暂停页读回”。'
              '暂停周期 = AXOpenMenu receipt 结束 → AXOpeningResume receipt 结束。', '',
              '| run | 暂停周期均值(s) | AXChoose(页面确认) | AXOpeningRead(暂停页整页读)'
              ' | AXOpeningSet/Auto(一次切换) | AXOpeningResume(返回) |',
              '|---|---:|---|---|---|---|']
    for a in result['actions']:
        nodes = a['nodes']

        def cell(name):
            v = nodes.get(name)
            return '-' if not v else '{}s (p50, n={})'.format(v['p50'], v['n'])
        lines.append('| {} | {} | {} | {} | {} | {} |'.format(
            Path(a['native_dir']).parent.name, a['cycle_mean_s'],
            cell('AXChoose'), cell('AXOpeningRead'),
            cell('AXOpeningSet'), cell('AXOpeningResume')))
    lines += ['', '说明：全部发生在暂停菜单内，游戏倒计时冻结，因此这些时间不消耗轴的游戏秒，'
              '但会占用同秒链式行所依赖的 cut-in 冻结窗口。']
    (OUT / 'real_data.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
