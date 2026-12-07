"""Clock-source / sampling-requirement model for the axis monitor (offline, no device).

Three questions:
  A. Given the empirical read-cycle distribution G (tick + MONITOR_SLEEP), what is
     the probability that a BOSS/time-point row (which the production code accepts
     only on an exact `remaining_seconds == target` read) misses its second?
     -> closed form  p_second = E[(G-W)+] / E[G]   (W = 1000/speed ms)
        p_row    = p_second (one specific second; steady state)
        "<=1 game second lateness" policy: fails only for gaps > 2W.
  B. If a cheap read (screenshot + clock-ROI hash, no OCR) is used at a higher
     rate, what does it buy?  Detecting the boundary into second S needs at least
     one cheap read inside S, i.e. the same coverage probability with G_cheap.
  C. Cost accounting: full OCR reads per 90 game seconds for the baseline vs a
     hybrid that only does full reads on events + periodic re-anchor.

Input distributions are mixtures/lognormals fitted to real data:
  dev   : probe_ticks 20261122-143000 (253.4 / 254.5 / 2274 ms) + run slow reads
  owner : lead-provided GUI Owner log 2026-11-23 20:11-20:16
          (AXBattleTick 439 ms, request interval p50 510 / p95 695 / max 791 ms);
          earlier acceptance run mean 388.4 / max 2620 ms is the optimistic case
  cheap : screenshot p50 205 / p95 256 ms + ~10 ms local ROI hash (lead log)

Run:  .venv\\Scripts\\python.exe .agents/research/axis-perf/timing-sim/sim_clock.py
Out:  timing-sim/out/clock_results.md / .json
"""
import json
import math
import random
import statistics
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / 'out'
SPEEDS = (1, 2, 3, 4)

# (name, kind, params) -- all durations in ms
MODELS = {
    'dev': ('mixture', dict(groups=[(.946, 303.4), (.050, 355.0),
                                    (.004, 2000.0)])),
    # median 510, p95 695  => lognormal sigma = ln(695/510)/1.645
    'owner-log': ('lognormal', dict(median=510.0, sigma=0.188)),
    # optimistic: the 2026-11-22 acceptance run (mean 388.4, max 2620 ms), i.e.
    # mostly ~380-450 ms with a ~1% slow-read tail
    'owner-opt': ('mixture', dict(groups=[(.90, 380.0), (.09, 450.0), (.01, 1500.0)])),
    # screenshot-only read + local ROI hash, no OCR
    'cheap': ('lognormal', dict(median=215.0, sigma=0.139)),
}


def draw(model, rng):
    kind, p = MODELS[model]
    if kind == 'mixture':
        r = rng.random()
        acc = 0.0
        for w, value in p['groups']:
            acc += w
            if r <= acc:
                return value
        return p['groups'][-1][1]
    # lognormal by median
    return p['median'] * math.exp(p['sigma'] * rng.gauss(0.0, 1.0))


def coverage_table(n=200000):
    rng = random.Random(20261123)
    rows = []
    for model in MODELS:
        samples = [draw(model, rng) for _ in range(n)]
        mean = statistics.mean(samples)
        p95 = sorted(samples)[int(n * .95)]
        p99 = sorted(samples)[int(n * .99)]
        for speed in SPEEDS:
            W = 1000.0 / speed
            p_second = sum(max(0.0, g - W) for g in samples) / n / mean
            p_skip_one = p_second
            p_skip_two = sum(max(0.0, g - 2 * W) for g in samples) / n / mean
            per_game_sec = mean / W
            rows.append(dict(model=model, speed=speed, W=W, mean=round(mean, 1),
                             p95=round(p95, 1), p99=round(p99, 1),
                             reads_per_game_sec=round(1 / per_game_sec, 2),
                             boss_miss=round(p_second, 4),
                             boss_miss_lateness1=round(p_skip_two, 4)))
    return rows


def required_period():
    """What p95 read period is needed for a per-row failure budget."""
    rows = []
    for speed in SPEEDS:
        W = 1000.0 / speed
        for budget in (1e-3, 1e-2):
            # if p_second = E[(G-W)+]/E[G] <= budget and G<=W for the bulk,
            # a practical planning rule is max-G <= W*(1 - 2*budget)  ~= W
            rows.append(dict(speed=speed, W=round(W, 1),
                             budget=budget,
                             needed_gap_p95=round(W * (1 - 2 * budget), 1),
                             needed_tick_p95=round(W * (1 - 2 * budget) - 50, 1),
                             needed_gap_p95_margin2x=round(W / 1.5, 1),
                             needed_tick_p95_margin2x=round(W / 1.5 - 50, 1)))
    return rows


def cheap_boundary_detection(n=200000):
    """P(a cheap read lands inside one specific game second) = P(no gap covers
    the whole second).  Detecting the boundary into S then firing one full read
    returns S as long as the full read's screenshot is taken inside S."""
    rng = random.Random(7)
    rows = []
    for model in ('cheap', 'dev', 'owner-log'):
        samples = [draw(model, rng) for _ in range(n)]
        mean = statistics.mean(samples)
        for speed in SPEEDS:
            W = 1000.0 / speed
            p_miss = sum(max(0.0, g - W) for g in samples) / n / mean
            p_drift_two = sum(max(0.0, g - 2 * W) for g in samples) / n / mean
            rows.append(dict(model=model, speed=speed, W=round(W, 1),
                             boundary_detect=round(1 - p_miss, 4),
                             boundary_detect_as_row=round(1 - p_miss, 4),
                             skip_two_seconds=round(p_drift_two, 5)))
    return rows


def cost_accounting():
    """Full-read cost per 90 game seconds of battle monitoring.

    Baseline: one full read per read cycle; a game second is W ms of *running*
    time, so baseline full reads per game second = W / G_full.
    Hybrid:  cheap reads (screenshot + clock-ROI hash) cover every game second at
             W / G_cheap, plus one full re-anchor read per R=3 game seconds, plus
             ~2 full reads per axis event row (clock confirmation around the gauge
             drop), with 12 saved-axis rows -> 90/3 + 2*12 = 54 full reads.
    Benefit at 1x/2x: much less OCR work; at 3x/4x: a *coverage* gain because the
    cheap read is ~2.4x faster than the full read.
    """
    rows = []
    g_full = 510.0     # owner-log p50; dev is ~303
    g_cheap = 215.0
    for speed in SPEEDS:
        W = 1000.0 / speed
        baseline = W / g_full * 90
        hybrid = 90 / 3.0 + 2 * 12
        rows.append(dict(speed=speed, W=round(W, 1),
                         full_reads_baseline=round(baseline, 1),
                         full_reads_hybrid=round(hybrid, 1),
                         reduction_pct=round(100 * (1 - hybrid / baseline), 1),
                         full_reads_per_game_sec_baseline=round(W / g_full, 2),
                         cheap_reads_per_game_sec=round(W / g_cheap, 2)))
    return rows


def extrapolation_error():
    """What does time.monotonic extrapolation add on top of the last OCR value?

    Model: game clock runs one second per W; cut-ins freeze it for F ms.  The
    estimator predicts `remaining = last_ocr - (t - t_last)/W` until it notices
    that no clock-display change happened for tau_f (freeze detection delay), then
    holds the last value.  Error is measured in game seconds against the truth.
    """
    rng = random.Random(11)
    rows = []
    for speed in SPEEDS:
        W = 1000.0 / speed
        for tau_factor in (0.5, 1.0, 1.5):
            tau = tau_factor * W
            errs = []
            for _ in range(2000):
                t = 0.0
                v = 0.0
                freeze_until = None
                last_ocr = None
                last_ocr_t = None
                last_change_t = 0.0
                err_samples = []
                for _ in range(300):
                    dt = rng.uniform(20.0, 120.0)
                    t += dt
                    # clock phase
                    if freeze_until is not None and t < freeze_until:
                        running = False
                    else:
                        if freeze_until is not None:
                            v += 0.0
                            freeze_until = None
                        v += dt
                        running = True
                    if rng.random() < 0.02:      # cut-in starts
                        freeze_until = t + rng.uniform(1000.0, 4000.0)
                    ocr = int(math.floor(v / W))
                    if last_ocr is None or ocr != last_ocr:
                        last_ocr, last_ocr_t, last_change_t = ocr, t, t
                    # estimator
                    if t - last_change_t > tau:
                        est = last_ocr                 # declared frozen
                    else:
                        est = last_ocr + (t - last_ocr_t) / W
                    true_val = int(math.floor(v / W))
                    err_samples.append(abs(est - true_val))
                errs.extend(err_samples)
            errs.sort()
            rows.append(dict(speed=speed, tau_ms=round(tau, 0),
                             err_p50=round(errs[len(errs) // 2], 2),
                             err_p95=round(errs[int(len(errs) * .95)], 2),
                             err_p99=round(errs[int(len(errs) * .99)], 2),
                             frac_err_gt_0_5=round(
                                 sum(e > 0.5 for e in errs) / len(errs), 3)))
    return rows


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    coverage = coverage_table()
    required = required_period()
    boundary = cheap_boundary_detection()
    cost = cost_accounting()
    extrap = extrapolation_error()
    result = dict(coverage=coverage, required=required, boundary=boundary,
                  cost=cost, extrapolation=extrap)
    (OUT / 'clock_results.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# 时钟/采样需求模型（`sim_clock.py`，模型估计，非设备实测）', '',
             '## A. BOSS/时间点行（精确相等秒）的漏判概率', '',
             'p(某秒无读数) = E[(G-W)⁺]/E[G]，G=读数周期，W=1000/倍速 ms。'
             '“允许 ≤1 游戏秒迟到”策略只需要没有跨度 >2W 的读数间隙。', '',
             '| 读数模型 | 倍速 | G均值 | G p95 | G p99 | 读数/游戏秒 | 精确秒漏判/行 '
             '| ≤1秒迟到下漏判/行 |', '|---|---:|---:|---:|---:|---:|---:|---:|']
    for r in coverage:
        lines.append('| {} | {}x | {} | {} | {} | {} | {} | {} |'.format(
            r['model'], r['speed'], r['mean'], r['p95'], r['p99'],
            r['reads_per_game_sec'], r['boss_miss'], r['boss_miss_lateness1']))
    lines += ['', '## B. 各倍速对读数周期的要求（预算指标）', '',
              '| 倍速 | W(ms) | 每行失败预算 | 需要的 G p95 | 需要的 tick p95 '
              '| 2× 余量下 G p95 | 2× 余量下 tick p95 |',
              '|---|---:|---:|---:|---:|---:|---:|']
    for r in required:
        lines.append('| {}x | {} | {} | {} | {} | {} | {} |'.format(
            r['speed'], r['W'], r['budget'], r['needed_gap_p95'],
            r['needed_tick_p95'], r['needed_gap_p95_margin2x'],
            r['needed_tick_p95_margin2x']))
    lines += ['', '## C. 廉价读（截图+时钟 ROI 哈希）的秒边界检测能力', '',
              '检测“进入第 S 秒”的边界只需要 S 内有一次廉价读数；检测到后再发一次'
              '完整 OCR 读（截图快照发生在读开始，落在 S 内）即可得到精确 S。', '',
              '| 读数模型 | 倍速 | 边界检测率/秒 | 跨两秒概率 |', '|---|---:|---:|---:|']
    for r in boundary:
        lines.append('| {} | {}x | {} | {} |'.format(
            r['model'], r['speed'], r['boundary_detect'], r['skip_two_seconds']))
    lines += ['', '## D. 90 游戏秒战斗的完整 OCR 读次数（owner 路径 G=510ms，cheap=215ms）', '',
              '混合方案 = 廉价轮询覆盖每个游戏秒 + 每 3 游戏秒一次完整读重锚 + 每个轴事件行约 2 次'
              '完整读（96/3 + 24 = 54 次）。降低的是 OCR/读帧开销；在 3x/4x 更大的价值是'
              '覆盖率（廉价读快 2.4 倍）。', '',
              '| 倍速 | W(ms) | 基线完整读数 | 混合完整读数 | 完整读降幅 | 基线完整读/游戏秒 '
              '| 廉价读/游戏秒 |', '|---|---:|---:|---:|---:|---:|---:|']
    for r in cost:
        lines.append('| {}x | {} | {} | {} | {}% | {} | {} |'.format(
            r['speed'], r['W'], r['full_reads_baseline'], r['full_reads_hybrid'],
            r['reduction_pct'], r['full_reads_per_game_sec_baseline'],
            r['cheap_reads_per_game_sec']))
    lines += ['', '## E. 单调时钟外推误差（游戏秒）', '',
              '| 倍速 | 冻结判定延迟 τ | 误差 p50 | p95 | p99 | 误差>0.5 游戏秒占比 |',
              '|---|---:|---:|---:|---:|---:|']
    for r in extrap:
        lines.append('| {}x | {}ms | {} | {} | {} | {} |'.format(
            r['speed'], r['tau_ms'], r['err_p50'], r['err_p95'], r['err_p99'],
            r['frac_err_gt_0_5']))
    (OUT / 'clock_results.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
