import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

import earnings_calendar as ec

NOW = datetime(2026, 11, 29, 21, tzinfo=ZoneInfo("Asia/Shanghai"))
ROWS = [
    {"symbol": "AVGO", "name": "Broadcom Inc.", "marketCap": "$1,436,200,000,000", "time": "time-after-hours",
     "fiscalQuarterEnding": "Oct/2026", "epsForecast": "$3.45"},
    {"symbol": "TINY", "name": "Tiny Co", "marketCap": "$900,000,000", "time": "time-pre-market", "epsForecast": "$0.10"},
    {"symbol": "DE", "name": "Deere", "marketCap": "$120,000,000,000", "time": "time-not-supplied",
     "epsForecast": "$4.07", "eps": "$3.89", "surprise": "-4.42"},
    {"symbol": "NA", "name": "No cap", "marketCap": "N/A"},
]


def test_parse_us_rows_keeps_large_caps_and_maps_fields():
    out = ec.parse_us_rows("20261209", ROWS)
    assert [e["code"] for e in out] == ["AVGO", "DE"]
    avgo, de = out
    assert avgo["time"] == "盘后" and avgo["eps_fore"] == 3.45 and avgo["eps"] is None and avgo["cap"] == 14362
    assert de["time"] is None and de["eps"] == 3.89 and de["surprise"] == -4.42


class FakePro:
    def daily_basic(self, **kw):
        return pd.DataFrame({"ts_code": ["600519.SH", "000001.SZ", "300999.SZ"], "total_mv": [2e8, 1.5e7, 1e4]})

    def stock_basic(self, **kw):
        return pd.DataFrame({"ts_code": ["600519.SH", "000001.SZ"], "name": ["贵州茅台", "平安银行"]})

    def disclosure_date(self, end_date):
        if end_date == "20261231":
            return pd.DataFrame({"ts_code": ["600519.SH", "000001.SZ", "300999.SZ"], "ann_date": [None] * 3,
                                 "end_date": [end_date] * 3, "pre_date": ["20261215", "20270320", "20261210"],
                                 "actual_date": [None, None, None]})
        if end_date == "20260930":
            return pd.DataFrame({"ts_code": ["000001.SZ"], "ann_date": ["x"], "end_date": [end_date],
                                 "pre_date": ["20261020"], "actual_date": ["20261118"]})
        return pd.DataFrame()


def test_fetch_cn_filters_top_caps_and_window():
    out = ec.fetch_cn(FakePro(), "20261127", date(2026, 11, 29), "20261115", "20270113", top_n=2)
    got = {(e["code"], e["date"], e["period"], e["status"]) for e in out}
    assert got == {("600519.SH", "20261215", "2026 年报", "预约"), ("000001.SZ", "20261118", "2026 三季报", "已披露")}
    assert next(e for e in out if e["code"] == "600519.SH")["name"] == "贵州茅台"


def test_build_merges_store_and_keeps_failed_days(tmp_path):
    path = tmp_path / "earnings_cal.json"
    old = [
        {"date": "20261201", "region": "us", "code": "OLD", "name": "kept: day failed", "cap": 1},
        {"date": "20261202", "region": "us", "code": "GONE", "name": "replaced", "cap": 1},
        {"date": "20260601", "region": "us", "code": "ANCIENT", "name": "too old", "cap": 1},
    ]
    path.write_text(json.dumps({"events": old}))

    def get(url):
        if url.endswith("2026-12-01"):
            raise OSError("down")
        if url.endswith("2026-12-02"):
            return {"data": {"rows": ROWS[:1]}}
        return {"data": {"rows": []}}

    res = ec.build(path, now=NOW, us_get=get, sleep=lambda s: None)
    codes = {e["code"] for e in res["events"]}
    assert codes == {"OLD", "AVGO"} and res["us_failed_days"] == 1 and res["status"] == "partial"
    stored = {e["code"] for e in json.loads(path.read_text())["events"]}
    assert stored == {"OLD", "AVGO"}
