import json
import pytest

import config
import intraday_server as isrv
import intraday_tracker as it


def test_minute_grid_241_points():
    grid = it.build_minute_grid()
    assert len(grid) == 241
    assert grid[0] == "09:30" and grid[120] == "11:30"
    assert grid[121] == "13:01" and grid[-1] == "15:00"


def test_to_secid_and_tx_sym():
    assert it.to_secid("512480.SH") == "1.512480"
    assert it.to_secid("159755.SZ") == "0.159755"
    assert it.to_secid("BK1036") == "90.BK1036"
    assert it.to_tx_sym("512480.SH") == "sh512480"
    assert it.to_tx_sym("159755.SZ") == "sz159755"


def test_align_intraday_curves_matches_target_flow():
    bars = [
        ("09:30", 1.000, 10_000_000.0),
        ("09:31", 1.010, 20_000_000.0),
        ("09:32", 1.005, 15_000_000.0),
        ("09:33", 1.020, 35_000_000.0),
    ]
    res = it.align_intraday_curves(bars, pre_close=1.000, target_net_flow_yi=12.5)
    assert res["last_idx"] == 3
    assert res["pct"] == [0.0, 1.0, 0.5, 2.0]
    assert res["amt"] == [0.1, 0.3, 0.45, 0.8]
    assert len(res["flow"]) == 4
    assert res["flow"][-1] == pytest.approx(12.5, abs=0.05)


def test_parse_em_ths_tx_intraday():
    em_json = json.dumps({
        "data": {
            "preClose": 1.0,
            "trends": [
                "2026-11-27 09:30,1.01,1000,10100000.0",
                "2026-11-27 09:31,1.02,2000,20400000.0",
            ],
        }
    })
    em_res = it._parse_em_intraday(em_json)
    assert em_res["date"] == "20261127" and em_res["pre_close"] == 1.0
    assert len(em_res["bars"]) == 2 and em_res["bars"][1] == ("09:31", 1.02, 20400000.0)

    ths_txt = 'quotebridge_v4_time_hs_512480_today({"hs_512480":{"date":"20261127","pre":"1.00","data":"0930,1.01,10100000,1.01,1000;0931,1.02,20400000,1.015,2000"}})'
    ths_res = it._parse_ths_intraday(ths_txt, "512480")
    assert ths_res["date"] == "20261127" and ths_res["pre_close"] == 1.0
    assert len(ths_res["bars"]) == 2 and ths_res["bars"][0] == ("09:30", 1.01, 10100000.0)

    tx_txt = json.dumps({
        "data": {
            "sh512480": {
                "data": [
                    {
                        "date": "20261127",
                        "prec": "1.00",
                        "data": [
                            "0930 1.01 1000 10100000.00",
                            "0931 1.02 3000 30500000.00",
                        ],
                    }
                ]
            }
        }
    })
    tx_res = it._parse_tx_intraday(tx_txt, "sh512480")
    assert tx_res["date"] == "20261127" and tx_res["pre_close"] == 1.0
    # 腾讯累计成交额转单分钟增量：30500000 - 10100000 = 20400000
    assert tx_res["bars"][0] == ("09:30", 1.01, 10100000.0)
    assert tx_res["bars"][1] == ("09:31", 1.02, 20400000.0)


def test_holdings_prefer_large_cap_weights_inside_etf():
    html = (
        '<table><tr><td>序号</td><td>股票代码</td></tr>'
        '<tr><td>1</td><td>688981</td><td>中芯国际</td><td>9.20%</td></tr>'
        '<tr><td>2</td><td>002371</td><td>北方华创</td><td>3.10%</td></tr>'
        '<tr><td>3</td><td>603501</td><td>韦尔股份</td><td>1.20%</td></tr></table>'
    )
    held = it.parse_etf_holdings(html)
    assert [row["code"] for row in held] == ["688981.SH", "002371.SZ", "603501.SH"]
    quotes = {
        "688981.SH": {"mv_yi": 800},
        "002371.SZ": {"mv_yi": 2200},
        "603501.SH": {"mv_yi": 400, "pct": 9},
        "300308.SZ": {"mv_yi": 5000, "pct": 10},
    }
    chosen, weights = it.select_large_cap_weights(held, ["300308.SZ"], quotes, limit=2)
    assert chosen == ["002371.SZ", "688981.SH"]
    assert weights["688981.SH"] == pytest.approx(9.2)
    fallback, empty = it.select_large_cap_weights([], ["300308.SZ", "002371.SZ"], quotes, limit=1)
    assert fallback == ["300308.SZ"] and empty == {}


def test_history_reader_rejects_other_files(tmp_path):
    (tmp_path / "2026-11-27.json").write_text('{"sectors":[]}', encoding="utf-8")
    (tmp_path / "manifest.json").write_text('{"dates":["2026-11-27"]}', encoding="utf-8")
    (tmp_path / "notes.txt").write_text("nope", encoding="utf-8")
    assert isrv.read_history("/history/intraday/2026-11-27.json", tmp_path).startswith(b"{")
    assert isrv.read_history("/history/intraday/manifest.json", tmp_path).startswith(b"{")
    assert isrv.read_history("/history/intraday/../secrets.json", tmp_path) is None
    assert isrv.read_history("/history/intraday/notes.txt", tmp_path) is None


def test_build_demo_intraday_payload_and_export(tmp_path):
    p = it.build_demo_intraday_payload("20261106")
    assert p["meta"]["trade_date"] == "20261106"
    assert len(p["grid"]) == 241
    assert len(p["sectors"]) == len(config.INTRADAY_ETFS)
    s0 = p["sectors"][0]
    assert len(s0["pct_curve"]) == 241 and len(s0["flow_curve"]) == 241
    assert len(s0["leaders"]) == 4 and len(s0["leaders"][0]["pct_curve"]) == 241

    out_html = tmp_path / "intraday.html"
    isrv.export_static(str(out_html), demo=True)
    text = out_html.read_text(encoding="utf-8")
    assert "/*__INTRADAY_DATA__*/null" not in text
    assert "板块资金流向与 ETF 强弱 · 分时曲线" in text


def _yahoo_json(day_ts, rows, prev=1.0):
    """rows: [(HH:MM 起点标记, close, volume)]，day_ts 为北京当日 00:00 的 Unix 秒。"""
    stamps = [day_ts + int(h[:2]) * 3600 + int(h[3:]) * 60 for h, _, _ in rows]
    return json.dumps({"chart": {"result": [{
        "meta": {"chartPreviousClose": prev},
        "timestamp": stamps,
        "indicators": {"quote": [{"open": [1.01] + [None] * (len(rows) - 1),
                                  "close": [c for _, c, _ in rows], "volume": [v for _, _, v in rows]}]},
    }]}})


DAY_TS = 1795708800  # 2026-11-27 00:00 北京


def test_yahoo_labels_shift_to_minute_end_and_keep_close_auction():
    txt = _yahoo_json(DAY_TS, [("09:30", 1.02, 100), ("11:29", 1.03, 0), ("13:00", 1.04, 50),
                               ("14:56", 1.05, 10), ("15:00", 1.06, 0)])
    res = it._parse_yahoo_intraday(txt)
    assert res["date"] == "20261127" and res["pre_close"] == 1.0 and res["source"] == "Yahoo"
    assert [hm for hm, _, _ in res["bars"]] == ["09:30", "09:31", "11:30", "13:01", "14:57", "15:00"]
    assert res["bars"][0][1] == 1.01 and res["bars"][1] == ("09:31", 1.02, 102.0)


def test_yahoo_fetch_builds_symbol_url_and_skips_beijing():
    seen = []

    def fake(url, referer=None, encoding="utf-8", timeout=8):
        seen.append(url)
        return _yahoo_json(DAY_TS, [("14:56", 1.0, 1), ("15:00", 1.0, 0)])

    assert it.fetch_yahoo_intraday("159998.SZ", http_get=fake)["bars"][-1][0] == "15:00"
    assert "159998.SZ" in seen[0] and "interval=1m" in seen[0]
    assert it.fetch_yahoo_intraday("430047.BJ", http_get=fake) is None


def test_scale_bar_amounts_matches_daily_turnover():
    intra = {"bars": [("09:31", 1.0, 3e7), ("09:32", 1.0, 1e7)], "source": "Yahoo"}
    out = it.scale_bar_amounts(intra, 0.8)
    assert [round(a) for _, _, a in out["bars"]] == [6e7, 2e7]
    assert it.scale_bar_amounts(intra, None) is intra


def test_build_http_get_accepts_tracker_keywords(monkeypatch):
    """回归：sources._http_get 不收 timeout 时，CI 上全部分钟线请求抛 TypeError，分时页一直空。"""
    import inspect
    import sources
    assert set(inspect.signature(it._http_get).parameters) <= set(inspect.signature(sources._http_get).parameters)
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return "好".encode("gbk")

    def fake_urlopen(req, timeout):
        seen["ua"], seen["timeout"] = req.get_header("User-agent"), timeout
        return Resp()

    monkeypatch.setattr(sources.urllib.request, "urlopen", fake_urlopen)
    assert sources._http_get("https://x/", referer="r", encoding="gbk", timeout=4.5) == "好"
    assert seen["timeout"] == 4.5
    sources._http_get("https://query1.finance.yahoo.com/v8/finance/chart/512480.SS")
    assert seen["ua"] == "Mozilla/5.0"
