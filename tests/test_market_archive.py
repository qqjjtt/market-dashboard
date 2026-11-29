import pandas as pd
import pytest

import store
from market_archive import archive_range, fetch_day


class Source:
    def trade_days_between(self, start, end):
        return [end]

    def daily_bars(self, day):
        return pd.DataFrame([[day, "000001.SZ", 10, 12, 8, 11, 100, 110]],
                            columns="trade_date ts_code open high low close vol amount".split())

    def daily_bar_universe(self, day):
        return self.daily_bars(day)[["ts_code", "trade_date"]]


def test_archive_units_and_retry(tmp_path):
    src = Source()
    archive_range(src, tmp_path, "20261127", "20261127")
    path = tmp_path / "20261127.csv.gz"
    before = path.read_bytes()
    bars = pd.read_csv(path)
    assert bars.volume_lots.iloc[0] == 100 and bars.amount_thousand_cny.iloc[0] == 110
    archive_range(src, tmp_path, "20261127", "20261127")
    assert path.read_bytes() == before


def test_reject_wrong_date_and_partial_market():
    src = Source()
    src.daily_bar_universe = lambda day: pd.DataFrame({"trade_date": [day, day], "ts_code": ["000001.SZ", "000002.SZ"]})
    with pytest.raises(ValueError, match="覆盖"):
        fetch_day(src, "20261127")
    src.daily_bars = lambda day: Source().daily_bars("20261126")
    with pytest.raises(ValueError, match="交易日"):
        fetch_day(src, "20261127")


def test_rebuild_keeps_old_metrics_and_unreadable_file(tmp_path):
    payload = {"meta": {"trade_date": "20261127"}, "temperature": {"score": 10, "count": 20}}
    store.update_daily(tmp_path, payload)
    del payload["temperature"]["count"]
    store.update_daily(tmp_path, payload)
    path = tmp_path / store.DAILY_FILE
    assert "temperature.count" in path.read_text()
    path.write_text("bad header\n")
    with pytest.raises(ValueError):
        store.update_daily(tmp_path, payload)
    assert path.read_text() == "bad header\n"


def test_degraded_snapshot_keeps_previous(tmp_path):
    from build import archive
    good = {"meta": {"trade_date": "20261127"}, "temperature": {"score": 42}}
    path = archive(good, tmp_path)
    before = path.read_bytes()
    archive({"meta": {"trade_date": "20261127", "warnings": ["行情缺失"]}}, tmp_path)
    assert path.read_bytes() == before
