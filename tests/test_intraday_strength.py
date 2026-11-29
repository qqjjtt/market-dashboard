"""盘中强弱纯计算（intraday_template.html 里的 IntradayStrength）：用 node 直接跑模板中的 JS。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="需要 node 运行模板中的 JS")


def _lib_source() -> str:
    src = (ROOT / "intraday_template.html").read_text(encoding="utf-8")
    a = src.index("/*__STRENGTH_LIB_START__*/")
    b = src.index("/*__STRENGTH_LIB_END__*/")
    return src[a:b]


def run_js(tmp_path: Path, snapshot: dict, body: str):
    """在 node 里加载 IntradayStrength，snapshot 以变量 D 注入，body 的最后一个表达式结果以 JSON 返回。"""
    script = tmp_path / "run.js"
    script.write_text(
        _lib_source()
        + "\nconst D = " + json.dumps(snapshot, ensure_ascii=False) + ";\n"
        + "const L = IntradayStrength;\n"
        + "const out = (function () { return " + body + "; })();\n"
        + "process.stdout.write(JSON.stringify(out));\n",
        encoding="utf-8",
    )
    res = subprocess.run([NODE, str(script)], capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _grid(n: int) -> list[str]:
    out, h, m = [], 9, 30
    for _ in range(n):
        out.append(f"{h:02d}:{m:02d}")
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


def _sector(code: str, name: str, pct_curve: list[float]) -> dict:
    n = len(pct_curve)
    return {
        "code": code, "name": name, "pre_close": 1.0, "open": 1.0,
        "pct": pct_curve[-1], "price": 1 + pct_curve[-1] / 100,
        "net_inflow_yi": float(n), "amount_yi": float(n), "etf_inflow_yi": 3.0,
        "pct_curve": pct_curve,
        "flow_curve": [float(i) for i in range(n)],
        "amt_curve": [float(i) * 2 for i in range(n)],
        "leaders": [{"code": "600000.SH", "name": "某股", "pre_close": 10.0, "open": 10.0,
                     "pct": pct_curve[-1], "pct_curve": pct_curve, "flow_curve": [0.5] * n, "amount_yi": 9.9}],
    }


def _snapshot() -> dict:
    n = 31
    # A：先横盘，第 10–14 分钟急拉 2%；B：从 −0.5% 稳步翻红；C：一路走弱
    a = [0.0] * 10 + [0.4 * (i + 1) for i in range(5)] + [2.0] * (n - 15)
    b = [-0.5 + 0.05 * i for i in range(n)]
    c = [-0.02 * i for i in range(n)]
    return {
        "meta": {"trade_date": "20261127", "sampled_at": "10:00", "points_count": n, "up_stocks": 100},
        "grid": _grid(n),
        "volume": {"yday_total_yi": 10000.0, "curve_pct": [float(i) for i in range(n)],
                   "today_cum_yi": [100.0 * i for i in range(n)], "today_total_yi": 3000.0},
        "indices": [{"code": "000001.SH", "name": "上证指数", "price": 3600.0, "pct": 1.0}],
        "sectors": [_sector("A.SH", "甲", a), _sector("B.SH", "乙", b), _sector("C.SZ", "丙", c)],
    }


def test_slice_at_truncates_curves_and_recomputes_quotes(tmp_path):
    s = run_js(tmp_path, _snapshot(), "L.sliceAt(D, 12)")
    a = s["sectors"][0]
    assert len(a["pct_curve"]) == 13 and len(a["flow_curve"]) == 13 and len(a["amt_curve"]) == 13
    assert a["pct"] == pytest.approx(1.2)
    assert a["price"] == pytest.approx(1.012)
    assert a["high"] == pytest.approx(1.012) and a["low"] == pytest.approx(1.0)
    assert a["net_inflow_yi"] == 12 and a["amount_yi"] == 24
    assert a["etf_inflow_yi"] is None and a["has_close_bar"] is False
    assert a["leaders"][0]["pct"] == pytest.approx(1.2)
    assert a["leaders"][0]["amount_yi"] is None  # 个股没有成交额分时，模拟中不能显示收盘值
    assert s["meta"]["sampled_at"] == "09:42" and s["meta"]["points_count"] == 13
    assert s["meta"]["up_stocks"] is None
    assert s["volume"]["curve_pct"][-1] == 12 and s["volume"]["pred_total_yi"] == pytest.approx(11200.0)
    assert s["volume"]["today_total_yi"] == 1200
    assert s["indices"][0]["close_only"] is True


def test_slice_at_end_keeps_close_fields(tmp_path):
    s = run_js(tmp_path, _snapshot(), "L.sliceAt(D, 999)")
    assert s["meta"]["sim_minute"] == 30 == s["meta"]["sim_end"]
    assert s["sectors"][0]["etf_inflow_yi"] == 3.0
    assert s["meta"]["up_stocks"] == 100
    assert s["indices"][0]["close_only"] is False


def test_slice_does_not_mutate_source(tmp_path):
    out = run_js(tmp_path, _snapshot(), "(L.sliceAt(D, 5), D.sectors[0].pct_curve.length)")
    assert out == 31


def test_strength_rows_speed_excess_and_rank_change(tmp_path):
    res = run_js(tmp_path, _snapshot(), "L.strengthRows(L.sliceAt(D, 20))")
    rows = {r["name"]: r for r in res["rows"]}
    assert res["minute"] == 20
    assert res["median"] == pytest.approx(0.5)  # 甲 2.0 / 乙 0.5 / 丙 −0.4
    assert rows["甲"]["excess"] == pytest.approx(1.5)
    assert rows["甲"]["spd5"] == pytest.approx(0.0)
    assert rows["甲"]["spd15"] == pytest.approx(2.0)
    assert rows["乙"]["spd5"] == pytest.approx(0.25)
    assert rows["丙"]["off_high"] == pytest.approx(-0.4)
    assert rows["甲"]["rank"] == 1
    # 第 5 分钟时 乙(−0.25) < 甲(0) 、丙(−0.1)；15 分钟后甲第 1、乙第 2、丙第 3
    assert rows["甲"]["rank_delta"] == 0 and rows["乙"]["rank_delta"] == 1 and rows["丙"]["rank_delta"] == -1


def test_detect_events_jump_flip_and_cooldown(tmp_path):
    ev = run_js(tmp_path, _snapshot(), "L.detectEvents(D)")
    kinds = [(e["name"], e["kind"]) for e in ev]
    assert ("甲", "急拉") in kinds
    assert kinds.count(("甲", "急拉")) == 1  # 冷却期内连续满足条件只报一次
    assert ("乙", "翻红") in kinds
    assert ("甲", "登顶") in kinds
    assert not any(k == "跳水" for _, k in kinds)
    assert [e["i"] for e in ev] == sorted((e["i"] for e in ev), reverse=True)  # 最新在前
    jump = next(e for e in ev if e["kind"] == "急拉")
    assert jump["time"] == "09:42" and jump["val"] >= 1.2


def test_events_only_use_data_up_to_cursor(tmp_path):
    ev = run_js(tmp_path, _snapshot(), "L.detectEvents(L.sliceAt(D, 11))")
    assert not any(e["kind"] == "急拉" for e in ev)


def test_archived_day_simulates_every_minute(tmp_path):
    day = ROOT / "history" / "intraday" / "2026-11-27.json"
    if not day.exists():
        pytest.skip("没有 2026-11-27 分时存档")
    snap = json.loads(day.read_text(encoding="utf-8"))
    out = run_js(tmp_path, snap, """(function () {
      var end = L.lastIdx(D), bad = [];
      for (var k = 0; k <= end; k++) {
        var s = L.sliceAt(D, k), r = L.strengthRows(s);
        if (r.rows.length !== D.sectors.length || r.minute !== k) bad.push(k);
        s.sectors.forEach(function (x) { if (x.pct_curve.length !== k + 1 || x.price === null) bad.push(k); });
      }
      var full = L.sliceAt(D, end);
      return { end: end, bad: bad, events: L.detectEvents(D).length,
               closeMatch: full.sectors.every(function (x, i) { return Math.abs(x.pct - D.sectors[i].pct) < 0.02; }) };
    })()""")
    assert out["end"] == 240 and out["bad"] == []
    assert out["closeMatch"] is True
    assert 10 <= out["events"] <= 120
