import json
from datetime import datetime, timezone

import pytest

from intraday_archive import archive_intraday, fallback_intraday, publish_intraday
from intraday_tracker import MINUTE_GRID


DAY = "20261127"
ISO = "2026-11-27"
CLOSE = datetime(2026, 11, 27, 7, tzinfo=timezone.utc)  # 15:00 Shanghai


def _chart():
    n = len(MINUTE_GRID)
    return {
        "meta": {"trade_date": DAY, "sampled_at": "15:00", "points_count": n, "total_grid": n},
        "grid": MINUTE_GRID,
        "volume": {"date": DAY, "today_cum_yi": [0.1] * n},
        "sectors": [{"trade_date": DAY, "has_close_bar": True, "pct_curve": [0.0] * n,
                     "flow_curve": [0.0] * n, "amt_curve": [0.1] * n, "leaders": []}],
    }


def _payload():
    return {"meta": {"trade_date": DAY, "demo": False}, "intraday": _chart()}


def test_archive_and_publish_keep_prior_files(tmp_path):
    history, out = tmp_path / "history", tmp_path / "site"
    path = archive_intraday(_payload(), history, now=CLOSE)
    assert path == history / "intraday" / f"{ISO}.json"
    assert json.loads(path.read_text()) == _chart()
    original = path.read_bytes()
    previous = path.with_name("2026-11-26.json")
    previous.write_bytes(b'{"old":true}')
    path.with_name("2026-02-30.json").write_text("{}")
    modified = _payload()
    modified["intraday"]["sectors"][0]["pct_curve"][-1] = 1.0
    assert archive_intraday(modified, history, now=CLOSE) == path
    assert path.read_bytes() == original

    publish_intraday(history, out)
    target = out / "history" / "intraday"
    assert (target / path.name).read_bytes() == original
    assert (target / previous.name).read_bytes() == b'{"old":true}'
    assert not (target / "2026-02-30.json").exists()
    for directory in (target, path.parent):
        assert json.loads((directory / "manifest.json").read_text()) == {"dates": [ISO, "2026-11-26"]}


@pytest.mark.parametrize("problem", ["before-close", "future-chart", "stale-chart", "demo",
                                     "short-chart", "missing-etf-close", "stale-etf", "stale-volume", "short-volume",
                                     "stale-leader", "missing-chart"])
def test_skip_ineligible_chart(tmp_path, problem):
    payload = _payload()
    chart = payload["intraday"]
    now = CLOSE
    if problem == "before-close":
        now = CLOSE.replace(hour=6, minute=59)
    elif problem == "future-chart":
        now = CLOSE.replace(day=26, hour=12)
    elif problem == "stale-chart":
        chart["meta"]["trade_date"] = "20261126"
    elif problem == "demo":
        payload["meta"]["demo"] = True
    elif problem == "short-chart":
        chart["meta"]["points_count"] -= 1
    elif problem == "missing-etf-close":
        chart["sectors"][0]["has_close_bar"] = False
    elif problem == "stale-etf":
        chart["sectors"][0]["trade_date"] = "20261126"
    elif problem == "stale-volume":
        chart["volume"]["date"] = "20261126"
    elif problem == "short-volume":
        chart["volume"]["today_cum_yi"].pop()
    elif problem == "stale-leader":
        chart["sectors"][0]["leaders"] = [dict(chart["sectors"][0], trade_date="20261126")]
    elif problem == "missing-chart":
        payload["intraday"] = None
    assert archive_intraday(payload, tmp_path, now=now) is None
    assert not (tmp_path / "intraday").exists()


def test_publish_empty_archive(tmp_path):
    history, out = tmp_path / "history", tmp_path / "site"
    publish_intraday(history, out)
    assert json.loads((out / "history" / "intraday" / "manifest.json").read_text()) == {"dates": []}


@pytest.mark.parametrize("now", [
    datetime(2026, 11, 27, 16, 40, tzinfo=timezone.utc),  # 次日 00:40 才跑到的 21:00 定时任务
    datetime(2026, 11, 29, 2, tzinfo=timezone.utc),       # 周末才跑
])
def test_late_run_still_archives_last_closed_session(tmp_path, now):
    payload = _payload()
    payload["meta"]["trade_date"] = "20261126"  # 构建回退到别的交易日也不影响：以分时自身日期为准
    path = archive_intraday(payload, tmp_path, now=now)
    assert path == tmp_path / "intraday" / f"{ISO}.json"


def test_publish_daily_copies_archives_and_lists_newest_first(tmp_path):
    from intraday_archive import publish_daily
    history, out = tmp_path / "history", tmp_path / "site"
    history.mkdir()
    for d in ("2026-11-26", "2026-11-27"):
        (history / f"{d}.json").write_text('{"meta":{"trade_date":"%s"}}' % d.replace("-", ""))
    (history / "notes.json").write_text("{}")
    publish_daily(history, out)
    assert json.loads((out / "history" / "manifest.json").read_text()) == {"dates": ["2026-11-27", "2026-11-26"]}
    assert (out / "history" / "2026-11-26.json").exists() and not (out / "history" / "notes.json").exists()


def _empty(day):
    return {"meta": {"trade_date": day, "points_count": 0, "source": "无分时数据"}, "grid": MINUTE_GRID,
            "sectors": []}


SUNDAY = datetime(2026, 11, 29, 3, tzinfo=timezone.utc)        # 周日 11:00 北京
MONDAY_NOON = datetime(2026, 11, 30, 2, tzinfo=timezone.utc)   # 周一 10:00 北京，盘中


def test_fallback_uses_latest_complete_archive_when_ci_gets_no_points(tmp_path):
    archive_intraday(_payload(), tmp_path, now=CLOSE)
    (tmp_path / "intraday" / "2026-11-28.json").write_text('{"meta":{}}')  # 不完整的不用
    chart = fallback_intraday(_empty("20261129"), tmp_path, now=SUNDAY)
    assert chart["meta"]["trade_date"] == DAY and chart["meta"]["archived"] is True
    assert chart["meta"]["points_count"] == len(MINUTE_GRID)
    assert fallback_intraday(None, tmp_path, now=SUNDAY)["meta"]["trade_date"] == DAY


def test_fallback_keeps_live_chart_and_in_session_empty_chart(tmp_path):
    archive_intraday(_payload(), tmp_path, now=CLOSE)
    live = _chart()
    assert fallback_intraday(live, tmp_path, now=SUNDAY) is live
    in_session = _empty("20261130")
    assert fallback_intraday(in_session, tmp_path, now=MONDAY_NOON) is in_session
    nothing = _empty("20261129")
    assert fallback_intraday(nothing, tmp_path / "none", now=SUNDAY) is nothing
