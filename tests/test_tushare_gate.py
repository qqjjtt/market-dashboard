import multiprocessing as mp
import time

import pytest

import config
from sources import TushareSource
from tushare_gate import TushareGate, gated


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make_gate(clock, gap=(3.0, 5.0), path=None, slept=None):
    def sleep(s):
        if slept is not None:
            slept.append(round(s, 3))
        clock.sleep(s)
    return TushareGate(path=path, max_per_min=4, gap=gap, clock=clock, sleep=sleep, rand=lambda a, b: b)


def test_config_rules():
    assert config.TUSHARE_MAX_PER_MIN == 4
    assert config.TUSHARE_GAP_SECONDS == (3.0, 5.0)


def test_waits_gap_after_previous_call_returns():
    clock, slept = Clock(), []
    g = make_gate(clock, slept=slept)
    starts = []

    def call():
        starts.append(clock())
        clock.t += 2.0          # 接口本身耗时 2 秒
        return "ok"

    assert g.run(call) == "ok"
    g.run(call)
    assert slept == [5.0]                       # 上一个返回后再等 3–5 秒（这里随机数取上限 5）
    assert starts[1] - starts[0] == 7.0


def test_fifth_call_in_a_minute_waits_for_next_minute():
    clock, slept = Clock(), []
    g = make_gate(clock, gap=(0.0, 0.0), slept=slept)
    starts = []
    for _ in range(5):
        g.run(lambda: starts.append(clock()))
    assert starts[:4] == [1000.0] * 4
    assert starts[4] == 1060.0                  # 第 5 次等到第 1 次满 60 秒
    # 任意 60 秒窗口内不超过 4 次
    for i, t in enumerate(starts):
        assert sum(1 for u in starts if t <= u < t + 60) <= 4


def test_with_real_gap_never_more_than_four_per_minute():
    clock = Clock()
    g = make_gate(clock, gap=(3.0, 3.0))
    starts = []
    for _ in range(12):
        g.run(lambda: starts.append(clock()))
    for t in starts:
        assert sum(1 for u in starts if t <= u < t + 60) <= 4
    assert all(b - a >= 3.0 for a, b in zip(starts, starts[1:]))


def test_failed_call_still_counts_and_reraises():
    clock = Clock()
    g = make_gate(clock, gap=(0.0, 0.0))

    def boom():
        raise RuntimeError("x")

    for _ in range(4):
        with pytest.raises(RuntimeError):
            g.run(boom)
    started = []
    g.run(lambda: started.append(clock()))
    assert started == [1060.0]


def test_state_is_shared_through_file(tmp_path):
    clock = Clock()
    path = tmp_path / "gate.json"
    a = make_gate(clock, gap=(0.0, 0.0), path=path)
    b = make_gate(clock, gap=(0.0, 0.0), path=path)      # 另一个进程里的闸门
    for _ in range(4):
        a.run(lambda: None)
    started = []
    b.run(lambda: started.append(clock()))
    assert started == [1060.0]


def _worker(path, q):
    g = TushareGate(path=path, max_per_min=100, gap=(0.0, 0.0))

    def call():
        q.put(("start", time.time()))
        time.sleep(0.3)
        q.put(("end", time.time()))
    for _ in range(2):
        g.run(call)


def test_calls_are_serial_across_processes(tmp_path):
    path = tmp_path / "gate.json"
    q = mp.Queue()
    procs = [mp.Process(target=_worker, args=(path, q)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(20)
    events = sorted((q.get() for _ in range(8)), key=lambda e: e[1])
    kinds = [k for k, _ in events]
    assert kinds == ["start", "end"] * 4          # 一个返回后才开始下一个，没有重叠


def test_gated_wraps_every_api_call():
    clock = Clock()
    g = make_gate(clock, gap=(0.0, 0.0))

    class Pro:
        token = "t"

        def daily(self, **kw):
            return kw

    pro = gated(Pro(), g)
    assert pro.token == "t"
    for _ in range(5):
        assert pro.daily(trade_date="20261207") == {"trade_date": "20261207"}
    assert clock() == 1060.0


def test_tushare_source_uses_gate():
    clock = Clock()
    g = make_gate(clock, gap=(0.0, 0.0))
    seen = []

    class Pro:
        def trade_cal(self, **kw):
            seen.append(clock())
            import pandas as pd
            return pd.DataFrame({"cal_date": ["20261207"]})

    src = TushareSource(Pro(), sleep=lambda s: None, clock=lambda: 0.0, gate=g)
    for _ in range(5):
        src.call("trade_cal")
    assert seen == [1000.0] * 4 + [1060.0]
