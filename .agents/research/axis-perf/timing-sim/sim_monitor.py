"""Faithful replay of the production `_monitor_row` against a simulated battle HUD.

Why this is defensible: instead of re-implementing the axis decision logic, the
script imports `src/pcr_maa/axis_runner_native.py` and calls the real
`NativeAxisRunner._monitor_row`.  Only the two seams the production code depends
on are simulated:

  * `_poll_tick()` -> one HUD read (screenshot + clock OCR + 5 UB gauges + AUTO),
    including tick duration, slow-read tail, unreadable frames and gauge flashes;
  * `time.sleep()` -> advances the simulated wall clock.

The simulated battle has a countdown clock that advances one game second per
W = 1000/speed ms of *running* time, cut-in freezes that stop the clock, UB
gauges that drop on release and refill over game time, and an optional earlier
unrelated release by the same character.

Everything is synthetic + model-based; numbers are estimates, not device
measurements.  Empirical tick-period inputs come from
.runtime/axis-stage2/probes/*/probe.json (see analyze_real_data.py).

Run:  .venv\\Scripts\\python.exe .agents/research/axis-perf/timing-sim/sim_monitor.py
Out:  timing-sim/out/monitor_results.md / .json
"""
import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path.insert(0, str(ROOT / 'src'))

from pcr_maa import axis_runner_native as mod                # noqa: E402

OUT = HERE / 'out'
MS = 1.0
SPEEDS = (1, 2, 3, 4)            # 3x is hypothetical: the game/calibration only has 1/2/4
TARGET = 60
LEAD_GAME_SECONDS = 3
TRIALS = 1200
BOSS_ROW_DELAY_MS = mod.BOSS_ROW_DELAY * 1000

# ---- tick-duration models (ms) -------------------------------------------------
# All models are estimates from mixed evidence, not a controlled benchmark.
# dev: probe_ticks.py 20261122-143000 (p50 253.4 / p95 254.5 / max 2274.3, n=100)
#      + axis runs (mean 250.1-248.6, slowest 304-305; one 1.2 s slow read).
# dev-stress: probe runs 20261122-143640/143840 (p50 455.8; unexplained degradation).
# owner: GUI Owner real log 2026-11-23 20:11-20:16 (lead-provided): AXBattleTick
#      example 439 ms, request interval p50 510 / p95 695 / max 791 ms; earlier
#      acceptance run mean 388.4 / max 2620.6.  Screenshot alone is p50 205 /
#      p95 256 ms, so the owner path cannot get materially below ~440 ms/tick.
TICK_MODELS = {
    'dev': dict(base=253.4, base_sd=1.2, bump=305.0, bump_sd=1.0, bump_p=0.05,
                slow_p=0.004, slow_lo=1100.0, slow_hi=2800.0),
    'dev-stress': dict(base=455.8, base_sd=1.5, bump=457.3, bump_sd=1.0, bump_p=0.05,
                       slow_p=0.008, slow_lo=1400.0, slow_hi=2300.0),
    'owner': dict(base=440.0, base_sd=12.0, bump=600.0, bump_sd=35.0, bump_p=0.10,
                  slow_p=0.006, slow_lo=1400.0, slow_hi=2700.0),
}
MONITOR_SLEEP_MS = mod.MONITOR_SLEEP * 1000


def draw_tick_ms(model, rng):
    p = TICK_MODELS[model]
    r = rng.random()
    if r < p['slow_p']:
        return rng.uniform(p['slow_lo'], p['slow_hi'])
    if r < p['slow_p'] + p['bump_p']:
        return max(1.0, rng.gauss(p['bump'], p['bump_sd']))
    return max(1.0, rng.gauss(p['base'], p['base_sd']))


def draw_freeze_ms(freeze_2x_ms, speed):
    """Cut-in freeze real duration.  Animation length in *game time* is assumed
    constant, so real duration scales as 1/speed.  `freeze_2x_ms` is the measured
    real duration at 2x (docs: 2-5 s; probe stalls at 2x: 1.5-2.7 s)."""
    if freeze_2x_ms <= 0:
        return 0.0
    return freeze_2x_ms * 2.0 / speed


class Phase:
    """One real-time phase of the simulated battle.

    kind='run': game clock advances (rate 1 game second per W ms).
    kind='freeze': game clock is stopped.
    `v0` is the running-game-time (virtual ms) at phase start.
    """
    __slots__ = ('t0', 'dur', 'v0', 'kind')

    def __init__(self, t0, dur, v0, kind):
        self.t0, self.dur, self.v0, self.kind = t0, dur, v0, kind


class SimBattle:
    def __init__(self, rng, *, speed, tick_model, freeze_2x_ms=2000.0,
                 refill_game_sec=3.0, flash_p=0.0, unreadable_p=0.01,
                 earlier_release_seconds=2, earlier_release=True,
                 target_release=True):
        self.rng = rng
        self.W = 1000.0 / speed
        self.tick_model = tick_model
        self.freeze_2x_ms = freeze_2x_ms
        self.refill_game_sec = refill_game_sec
        self.flash_p = flash_p
        self.unreadable_p = unreadable_p
        self.target_release = target_release
        self.t = 0.0
        self.reads = 0
        self.slow_reads = 0
        self.reads_log = []
        self.return_t = None
        self.hard_cap_ms = 60000.0

        # virtual (running) time landmarks
        self.v_start = 0.0
        self.v_target_second = LEAD_GAME_SECONDS * self.W          # clock turns to S
        self.u_target = rng.uniform(0.0, self.W) * 0.999           # release offset in S
        if target_release:
            self.v_target_release = self.v_target_second + self.u_target
        else:
            self.v_target_release = float('inf')                    # negative case: no row release
        self.v_prev_release = None
        self.v_prev_end = None
        # a same-slot earlier (unrelated) UB: `k` game seconds before the recorded
        # one.  A UB only releases from a (near) full gauge, so the axis is only
        # physically possible when k >= refill_game_sec; sensitivities cover both.
        self.prev_gap_game_sec = None
        if earlier_release and earlier_release_seconds:
            gap = earlier_release_seconds
            self.v_prev_release = self.v_target_second - gap * self.W + rng.uniform(0.0, self.W)
            self.prev_gap_game_sec = gap
            if self.v_prev_release < 0:
                self.v_prev_release = None

        # build the real-time phase timeline
        self.phases = []
        t = 0.0

        def add_run(until_v):
            nonlocal t
            if until_v > self.v_current:
                self.phases.append(Phase(t, until_v - self.v_current, self.v_current, 'run'))
                t += until_v - self.v_current
                self.v_current = until_v

        def add_freeze():
            nonlocal t
            dur = draw_freeze_ms(freeze_2x_ms, speed) * rng.uniform(0.8, 1.3)
            if dur > 0:
                self.phases.append(Phase(t, dur, self.v_current, 'freeze'))
                t += dur
            return t

        self.v_current = 0.0
        self.t_prev_release = None
        if self.v_prev_release is not None:
            add_run(self.v_prev_release)
            self.t_prev_release = t
            add_freeze()
            self.v_prev_end = self.v_current
        if self.target_release:
            add_run(self.v_target_release)
            self.t_target_release = t
            add_freeze()
        else:
            self.t_target_release = float('inf')
        add_run(float('inf'))
        self.phases[-1] = Phase(self.phases[-1].t0, 60000.0 - self.phases[-1].t0,
                                self.phases[-1].v0, 'run')
        self.t_end = self.phases[-1].t0 + 60000.0
        # The row loop starts at an arbitrary phase inside the current game
        # second; this phase is what decides whether a read lands exactly on the
        # target second, so it must be random.
        self.t = rng.uniform(0.0, self.W) - 1e-9

    # ---- time mapping ---------------------------------------------------------
    def v_of_t(self, t):
        for ph in self.phases:
            if t < ph.t0 + ph.dur:
                if ph.kind == 'run':
                    return ph.v0 + (t - ph.t0)
                return ph.v0
        return self.phases[-1].v0 + self.phases[-1].dur

    def remaining(self, t):
        v = self.v_of_t(t)
        value = TARGET + LEAD_GAME_SECONDS - int(math.floor(v / self.W + 1e-9))
        return max(0, value)

    def _refill(self, v_since_resume):
        """Gauge refill is per *game* second, i.e. per W of running time."""
        rate = 0.96 / self.refill_game_sec
        return min(0.98, 0.02 + rate * (v_since_resume / self.W))

    def true_gauge(self, t):
        """Gauge fraction of the target slot at real time t (0.02 after release)."""
        v = self.v_of_t(t)
        if self.v_prev_release is None:
            return 0.98 if v < self.v_target_release else 0.02
        if v < self.v_prev_release:
            return 0.98
        if v >= self.v_target_release:
            return 0.02
        v_prev_resume = self.v_prev_end if self.v_prev_end is not None else self.v_prev_release
        if v < v_prev_resume:
            return 0.02
        return self._refill(v - v_prev_resume)

    # ---- one HUD read ---------------------------------------------------------
    def poll_tick(self, runner):
        if self.t > self.hard_cap_ms:
            raise SimTimeout()
        sample_t = self.t
        self.reads += 1
        cost = draw_tick_ms(self.tick_model, self.rng)
        if cost > 800:
            self.slow_reads += 1
        self.t += cost
        if self.rng.random() < self.unreadable_p:
            return None
        remaining = self.remaining(sample_t)
        gauge = self.true_gauge(sample_t)
        if self.rng.random() < self.flash_p:
            gauge = gauge * self.rng.uniform(0.1, 0.6)
        fractions = [0.5] * 5
        fractions[self.display_slot] = gauge
        self.last_sample_t = sample_t
        tick = dict(page='battle', paused=False, result=False,
                    remaining_seconds=remaining, ub_ready=[True] * 5,
                    ub_fractions=fractions, auto=False)
        self.reads_log.append((sample_t, remaining, gauge, tick))
        return tick


class SimTimeout(Exception):
    pass


def make_runner(battle, slot):
    runner = object.__new__(mod.NativeAxisRunner)
    runner.axis_deadline = float('inf')
    runner.last_gauge = [None] * 5
    runner.last_clock = None
    runner.monitor_trace = []
    runner.current_pending = None
    runner.tick_times = []
    runner.tick_clocks = []
    runner.tick_count = 0
    runner.read_failures = 0
    runner.checkpoint = lambda: None
    runner.save_frame = lambda label, detail=None: battle.misses.append((label, detail))
    runner._poll_tick = lambda: battle.poll_tick(runner)
    battle.display_slot = slot
    battle.misses = []
    battle.accepted_sample_t = None
    return runner


def run_trial(rng, *, kind, speed, tick_model, freeze_2x_ms=2000.0, label='', **battle_kw):
    battle = SimBattle(rng, speed=speed, tick_model=tick_model,
                       freeze_2x_ms=freeze_2x_ms, **battle_kw)
    slot = rng.randrange(5)
    runner = make_runner(battle, slot)
    display = [10, 11, 12, 13, 14]

    real_sleep = mod.time.sleep

    def fake_sleep(seconds):
        battle.t += seconds * 1000.0
    mod.time.sleep = fake_sleep
    try:
        if kind == 'ub':
            row = dict(remaining_seconds=TARGET, unit_id=display[slot])
            tick = runner._monitor_row(row, display)
            accepted_remaining = tick['remaining_seconds']
        else:
            # BOSS row: production code requires an exact `remaining == target` read.
            row = dict(remaining_seconds=TARGET, unit_id=0)
            tick = runner._monitor_row(row, display)
            accepted_remaining = tick['remaining_seconds']
        battle.return_t = battle.t
    except SimTimeout:
        return dict(status='timeout', reads=battle.reads, slow=battle.slow_reads)
    except RuntimeError as exc:
        text = str(exc) or type(exc).__name__
        if 'axis_runner_miss' not in text:
            raise
        return dict(status='miss', reads=battle.reads, slow=battle.slow_reads,
                    reason=text.split(':')[-3:])
    finally:
        mod.time.sleep = real_sleep

    if kind == 'boss':
        ok = accepted_remaining == TARGET
        return dict(status='ok' if ok else 'bad_second', reads=battle.reads,
                    slow=battle.slow_reads, accepted=accepted_remaining)

    # UB row: identify the read that produced the accepted tick (the drop read)
    # by object identity, then check which release event the drop spans.
    log = battle.reads_log
    drop_index = next((i for i, entry in enumerate(log) if entry[3] is tick), None)
    if drop_index is None or drop_index == 0:
        return dict(status='bad', reads=battle.reads, slow=battle.slow_reads)
    drop_sample = log[drop_index][0]
    prev_sample = log[drop_index - 1][0]
    target = battle.t_target_release
    prev_rel_t = battle.t_prev_release
    if prev_sample < target <= drop_sample:
        status = 'ok'
    elif prev_rel_t is not None and prev_sample < prev_rel_t <= drop_sample:
        status = 'false_accept'          # accepted an earlier, unrelated release
    else:
        status = 'bad'                   # accepted a drop with no release in between
    game_sec = (battle.v_of_t(battle.return_t) - battle.v_of_t(target)) / battle.W
    return dict(status=status, reads=battle.reads, slow=battle.slow_reads,
                accepted=accepted_remaining,
                latency_ms=round(battle.return_t - target, 1),
                latency_game_sec=round(game_sec, 3))


def summarize(trials, kind):
    n = len(trials)
    status = {}
    for tr in trials:
        status[tr['status']] = status.get(tr['status'], 0) + 1
    out = dict(n=n, status=status)
    ok = [tr for tr in trials if tr['status'] == 'ok']
    if ok:
        reads = [tr['reads'] for tr in ok]
        out['reads_mean'] = round(sum(reads) / len(reads), 2)
        if kind == 'ub':
            lat = sorted(tr['latency_ms'] for tr in ok)
            out['latency_ms'] = dict(mean=round(sum(lat) / len(lat), 1),
                                     p50=round(lat[len(lat) // 2], 1),
                                     p95=round(lat[int(len(lat) * .95)], 1),
                                     max=round(lat[-1], 1))
            out['latency_game_sec'] = round(
                sum(tr['latency_game_sec'] for tr in ok) / len(ok), 3)
    out['fail_rate'] = round(1 - status.get('ok', 0) / n, 4)
    return out


SCENARIOS = []
for speed in SPEEDS:
    for model in ('dev', 'owner'):
        # normal battle: consecutive unrelated UBs are >=4 game seconds apart and
        # gauge refill is ~3 game seconds, so the gauge is full before the release
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=2000.0,
                              earlier_release_seconds=4, refill_game_sec=3.0,
                              label='普通（释放间隔 4 游戏秒，回满 3 秒）'))
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=2000.0,
                              earlier_release_seconds=2, refill_game_sec=1.5,
                              label='连发（间隔 2 游戏秒，回满 1.5 秒）'))
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=0.0,
                              earlier_release_seconds=4, refill_game_sec=3.0,
                              label='无 cut-in 冻结（最坏情况）'))
        # BOSS/time-point rows: no gauge evidence and no guaranteed cut-in freeze,
        # so this is the worst case the current code has to survive.
        SCENARIOS.append(dict(kind='boss', speed=speed, tick_model=model,
                              freeze_2x_ms=0.0, earlier_release=False,
                              label='BOSS/时间点行'))
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=2000.0,
                              earlier_release_seconds=1, refill_game_sec=1.0,
                              target_release=False,
                              label='负例：本行 UB 未发动，S+1 有无关发动'))
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=0.0,
                              earlier_release_seconds=1, refill_game_sec=1.0,
                              target_release=False,
                              label='负例+无冻结：S+1 无关发动（检验区间证明）'))
# noise sensitivity: 2% single-read gauge flashes + 3% unreadable frames
for speed in (2, 4):
    for model in ('dev', 'owner'):
        SCENARIOS.append(dict(kind='ub', speed=speed, tick_model=model, freeze_2x_ms=2000.0,
                              earlier_release_seconds=2, refill_game_sec=1.5,
                              flash_p=0.02, unreadable_p=0.03,
                              label='连发 + 2%闪光 + 3%读失败'))
        SCENARIOS.append(dict(kind='boss', speed=speed, tick_model=model, freeze_2x_ms=0.0,
                              earlier_release=False, unreadable_p=0.03,
                              label='BOSS + 3%读失败'))


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    for sc in SCENARIOS:
        rng = random.Random(20261123)
        trials = [run_trial(rng, **sc) for _ in range(TRIALS)]
        summary = summarize(trials, sc['kind'])
        row = dict(scenario=sc, **summary)
        results.append(row)
        print(sc['kind'], 'speed', sc['speed'], sc['tick_model'],
              'freeze', sc['freeze_2x_ms'], '->', summary['status'],
              'fail', summary['fail_rate'], flush=True)
    (OUT / 'monitor_results.json').write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')

    lines = ['# `_monitor_row` 回放仿真（模型假设见 sim_monitor.py 头注释）', '',
             f'每种场景 {TRIALS} 次；目标秒 {TARGET}；release 在该秒内均匀分布；'
             'cut-in 冻结取 2x 实测 2000 ms（随机 0.8–1.3 倍）并按 1/倍速 缩放（0 表示无冻结）；'
             '读数 unreadable 1%、gauge flash 0。', '',
             '| 行类型 | 场景 | 倍速 | tick 模型 | 冻结(2x,ms) | 成功 | miss | 其他 '
             '| 失败率 | 成功时读数均值 | 检测延迟 p50/p95 (ms) |',
             '|---|---|---:|---|---:|---:|---:|---:|---:|---:|---|']
    for r in results:
        sc = r['scenario']
        st = r['status']
        lat = r.get('latency_ms')
        lat_s = '{}/{}'.format(lat['p50'], lat['p95']) if lat else '-'
        other = st.get('false_accept', 0) + st.get('bad_second', 0) + st.get('timeout', 0)
        lines.append('| {} | {} | {}x | {} | {} | {} | {} | {} | {} | {} | {} |'.format(
            sc['kind'].upper(), sc.get('label', ''), sc['speed'], sc['tick_model'],
            int(sc['freeze_2x_ms']), st.get('ok', 0), st.get('miss', 0), other,
            r['fail_rate'], r.get('reads_mean', '-'), lat_s))
    (OUT / 'monitor_results.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
