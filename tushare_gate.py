"""Tushare 调用闸门：本机所有进程共用，所有调用串行，并且限速。

规则（config.TUSHARE_MAX_PER_MIN / TUSHARE_GAP_SECONDS）：
- 串行：同一时刻只有一个调用在途，等上一个返回后才发下一个（跨进程，用文件锁）；
- 间隔：上一个调用返回后随机等 3–5 秒再发下一个；
- 每分钟上限：任意 60 秒内最多 4 次，第 5 次强制等到最早那次满 60 秒（即下一分钟）。

用法：
    from tushare_gate import gate
    df = gate().run(lambda: pro.daily(trade_date="20261207"))
或把整个 pro 对象包起来：pro = gated(ts.pro_api(token))

调用记录存在 TUSHARE_GATE_FILE（默认 ~/.cache/market-dashboard/tushare_gate.json），
同一台机器上的构建、分时看板、etf_flow 等脚本一起计数。
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import random
import time
from contextlib import contextmanager
from pathlib import Path

import config

log = logging.getLogger(__name__)
WINDOW = 60.0


def default_path() -> Path:
    env = os.environ.get("TUSHARE_GATE_FILE")
    if env:
        return Path(env)
    return Path.home() / ".cache" / "market-dashboard" / "tushare_gate.json"


class TushareGate:
    def __init__(self, path: Path | None = None, max_per_min: int | None = None, gap: tuple[float, float] | None = None,
                 clock=time.time, sleep=time.sleep, rand=random.uniform):
        self.path = path            # None：只在本进程内计数（测试用）
        self.max_per_min = config.TUSHARE_MAX_PER_MIN if max_per_min is None else max_per_min
        self.gap = config.TUSHARE_GAP_SECONDS if gap is None else gap
        self._clock, self._sleep, self._rand = clock, sleep, rand
        self._mem = {"calls": [], "last_end": None}

    # ---------------------------------------------------------------- 状态（跨进程）
    @contextmanager
    def _locked(self):
        if self.path is None:
            yield
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(".lock"), "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)   # 别的进程正在等或正在调用时，这里会一直排队
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self) -> dict:
        if self.path is None:
            return self._mem
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(state, dict) and isinstance(state.get("calls"), list):
                return state
        except (OSError, ValueError):
            pass
        return {"calls": [], "last_end": None}

    def _save(self, state: dict) -> None:
        if self.path is None:
            self._mem = state
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---------------------------------------------------------------- 等待规则
    def wait_needed(self, state: dict, now: float, gap: float) -> float:
        """距离可以发下一个调用还要等几秒。"""
        recent = sorted(t for t in state.get("calls", []) if now - t < WINDOW)
        wait = 0.0
        if len(recent) >= self.max_per_min:
            # 已满 max_per_min 次：等到其中最早那次满 60 秒
            wait = max(wait, recent[-self.max_per_min] + WINDOW - now)
        last_end = state.get("last_end")
        if last_end is not None:
            wait = max(wait, last_end + gap - now)
        return max(0.0, wait)

    def run(self, fn):
        """排队、等够间隔与每分钟额度后执行 fn()，返回它的结果；fn 抛的异常原样抛出（失败的调用同样计数）。"""
        with self._locked():
            gap = self._rand(*self.gap)
            while True:
                state = self._load()
                wait = self.wait_needed(state, self._clock(), gap)
                if wait <= 0:
                    break
                if wait > 10:
                    log.info("Tushare 本分钟已调用 %d 次，等 %.0f 秒到下一分钟", self.max_per_min, wait)
                self._sleep(wait)
            now = self._clock()
            state["calls"] = [t for t in state.get("calls", []) if now - t < WINDOW] + [now]
            self._save(state)
            try:
                return fn()
            finally:
                state = self._load()
                state["last_end"] = self._clock()
                self._save(state)


_GATE: TushareGate | None = None


def gate() -> TushareGate:
    """本进程共用的闸门（状态文件见 default_path）。"""
    global _GATE
    if _GATE is None:
        _GATE = TushareGate(default_path())
    return _GATE


class _Gated:
    """把 tushare pro 对象的每个接口调用都送进闸门。"""

    def __init__(self, pro, g: TushareGate | None = None):
        self._pro, self._gate = pro, g

    def __getattr__(self, name):
        attr = getattr(self._pro, name)
        if not callable(attr):
            return attr

        def call(*args, **kw):
            return (self._gate or gate()).run(lambda: attr(*args, **kw))
        return call


def gated(pro, g: TushareGate | None = None):
    return _Gated(pro, g)
