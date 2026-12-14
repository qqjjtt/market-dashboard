"""TushareSource 单元测试：全部使用假 pro 对象，不触网、不使用真实 token。"""
from datetime import datetime, timedelta

import json
import logging

import pandas as pd
import pytest

from sources import AuthError, IPLimited, PermissionDenied, SourceError, TushareSource


class FakePro:
    """api 名 -> DataFrame / 异常 / callable(**kw)。记录每次调用。"""

    def __init__(self, **apis):
        self.apis = apis
        self.calls = []

    def __getattr__(self, name):
        if name in ("apis", "calls"):
            raise AttributeError(name)

        def fn(**kw):
            self.calls.append((name, kw))
            v = self.apis[name]
            if isinstance(v, Exception):
                raise v
            if callable(v):
                return v(**kw)
            return v.copy()

        return fn


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def make(pro, **kw):
    slept = []
    src = TushareSource(pro, sleep=slept.append, clock=kw.pop("clock", Clock()), **kw)
    return src, slept


# ---------------------------------------------------------------- call()

def test_retry_backoff():
    state = {"n": 0}

    def flaky(**kw):
        state["n"] += 1
        if state["n"] <= 2:
            raise Exception("timeout")
        return pd.DataFrame({"a": [1]})

    src, slept = make(FakePro(daily=flaky))
    df = src.call("daily", trade_date="20261105")
    assert slept == [2, 4] and len(df) == 1


def test_retry_gives_up():
    src, slept = make(FakePro(daily=Exception("timeout")))
    with pytest.raises(SourceError):
        src.call("daily", trade_date="20261105")
    assert slept == [2, 4, 8]


def test_permission_no_retry():
    src, slept = make(FakePro(yc_cb=Exception("抱歉，您没有接口(yc_cb)访问权限，权限的具体详情访问：x")))
    with pytest.raises(PermissionDenied):
        src.call("yc_cb")
    assert slept == []


def test_rate_limit_is_retried_not_permission():
    msg = "抱歉，您访问接口(us_daily)频率超限(1次/分钟)，权限的具体详情访问：x"
    src, slept = make(FakePro(us_daily=Exception(msg)))
    with pytest.raises(SourceError):
        src.call("us_daily")
    assert slept == [2, 4, 8]


def test_token_error_is_fatal_no_retry(caplog):
    """「token不对」重试没有意义：立即抛 AuthError（SourceError 子类），不等待、不泄露消息。"""
    pro = FakePro(daily=Exception("您的token不对，请确认。SECRET123"))
    src, slept = make(pro)
    with caplog.at_level(logging.WARNING, logger="sources"):
        with pytest.raises(AuthError):
            src.call("daily", trade_date="20261105")
    assert slept == [] and len(pro.calls) == 1
    assert issubclass(AuthError, SourceError)
    assert all("SECRET123" not in r.getMessage() for r in caplog.records)


def test_none_result_becomes_empty_df():
    src, _ = make(FakePro(daily=lambda **kw: None))
    df = src.call("daily")
    assert isinstance(df, pd.DataFrame) and df.empty


def test_throttle():
    src, slept = make(FakePro(daily=pd.DataFrame({"a": [1]})), max_calls_per_min=2)
    src.call("daily")
    src.call("daily")
    assert slept == []
    src.call("daily")
    assert len(slept) == 1 and slept[0] == pytest.approx(60)


def test_throttle_window_slides():
    clock = Clock()
    src, slept = make(FakePro(daily=pd.DataFrame({"a": [1]})), max_calls_per_min=2, clock=clock)
    src.call("daily")
    src.call("daily")
    clock.t = 61
    src.call("daily")
    assert slept == []


# ---------------------------------------------------------------- 单位与列

def test_units():
    pro = FakePro(
        fund_share=pd.DataFrame({"trade_date": ["20261105"], "fd_share": [12345.0]}),
        fund_daily=pd.DataFrame({"trade_date": ["20261105"], "close": [4.5], "amount": [123456.0]}),
        fund_adj=pd.DataFrame({"ts_code": ["510300.SH"], "trade_date": ["20261105"], "adj_factor": [2.0]}),
        margin=pd.DataFrame({"trade_date": ["20261105", "20261105"], "exchange_id": ["SSE", "SZSE"],
                             "rzrqye": [1.25e9, 1.25e9]}),
        moneyflow_mkt_dc=pd.DataFrame({"trade_date": ["20261105"], "net_amount": [-5.0e10]}),
        daily=pd.DataFrame({"ts_code": ["000001.SZ"], "pct_chg": [1.0], "amount": [123456.0]}),
    )
    src, _ = make(pro)
    assert src.etf_share("510300.SH", "20261101", "20261105").share.iloc[0] == pytest.approx(1.2345)
    assert src.etf_daily("510300.SH", "20261101", "20261105").amount.iloc[0] == pytest.approx(1.23456)
    adj = src.etf_adj("510300.SH", "20261101", "20261105")
    assert list(adj.columns) == ["trade_date", "adj_factor"] and adj.adj_factor.iloc[0] == 2.0
    m = src.margin("20261101", "20261105")
    assert len(m) == 1 and m.balance.iloc[0] == pytest.approx(25.0)
    assert src.market_flow("20261101", "20261105").net_amount.iloc[0] == pytest.approx(-500.0)
    assert src.stock_daily("20261105").amount.iloc[0] == pytest.approx(1.23456)


def test_trade_date_is_str():
    pro = FakePro(fund_share=pd.DataFrame({"trade_date": [20261105], "fd_share": [1.0]}))
    src, _ = make(pro)
    assert src.etf_share("510300.SH", "20261101", "20261105").trade_date.iloc[0] == "20261105"


def test_empty_returns_empty_df_with_columns():
    src, _ = make(FakePro(daily=pd.DataFrame(), margin=pd.DataFrame(), fund_share=pd.DataFrame()))
    d = src.stock_daily("20261105")
    assert d.empty and list(d.columns) == ["ts_code", "pct_chg", "amount"]
    assert src.margin("20261101", "20261105").empty
    assert list(src.etf_share("510300.SH", "20261101", "20261105").columns) == ["trade_date", "share"]


def test_trade_days():
    cal = pd.DataFrame({"cal_date": ["20261104", "20261102", "20261103", "20261105"]})
    pro = FakePro(trade_cal=cal)
    src, _ = make(pro)
    assert src.trade_days("20261105", 3) == ["20261103", "20261104", "20261105"]
    name, kw = pro.calls[0]
    assert kw["end_date"] == "20261105" and kw["is_open"] == 1


def test_etf_names():
    pro = FakePro(fund_basic=pd.DataFrame({"ts_code": ["510300.SH", "510500.SH"], "name": ["沪深300ETF", "中证500ETF"]}))
    src, _ = make(pro)
    assert src.etf_names(["510300.SH", "999999.SH"]) == {"510300.SH": "沪深300ETF"}


def test_sw_members_paginates():
    def page(**kw):
        off = kw.get("offset", 0)
        n = 3000 if off == 0 else 5
        return pd.DataFrame({"ts_code": [f"{i}" for i in range(n)], "l1_name": "a", "l2_name": "b",
                             "l3_name": "c", "extra": 1})

    pro = FakePro(index_member_all=page)
    src, _ = make(pro)
    df = src.sw_members()
    assert len(df) == 3005 and list(df.columns) == ["ts_code", "l1_name", "l2_name", "l3_name"]
    assert pro.calls[0][1]["is_new"] == "Y" and pro.calls[1][1]["offset"] == 3000


def test_sw_members_permission_returns_none():
    src, _ = make(FakePro(index_member_all=Exception("抱歉，您没有接口(index_member_all)访问权限")))
    assert src.sw_members() is None


def test_etf_minutes_permission_returns_none():
    src, _ = make(FakePro(stk_mins=Exception("抱歉，您没有接口(stk_mins)访问权限")))
    assert src.etf_minutes("510300.SH", "20261105", "20261105") is None


def test_etf_minutes_window_and_columns():
    mins = pd.DataFrame({"trade_time": ["2026-11-05 09:31:00"], "amount": [1.0], "close": [1.0]})
    pro = FakePro(stk_mins=mins)
    src, _ = make(pro)
    df = src.etf_minutes("510300.SH", "20261104", "20261105")
    assert list(df.columns) == ["trade_time", "amount"]
    assert len(pro.calls) == 1  # 一次调用覆盖整个区间
    kw = pro.calls[0][1]
    assert kw["freq"] == "1min" and kw["start_date"] == "2026-11-04 09:30:00" and kw["end_date"] == "2026-11-05 15:00:00"


def test_etf_minutes_ascending():
    mins = pd.DataFrame({"trade_time": ["2026-11-05 09:32:00", "2026-11-05 09:31:00"], "amount": [2.0, 1.0]})
    src, _ = make(FakePro(stk_mins=mins))
    assert list(src.etf_minutes("510300.SH", "20261105", "20261105").amount) == [1.0, 2.0]


def test_api_min_interval_stk_mins():
    pro = FakePro(stk_mins=pd.DataFrame({"trade_time": ["t"], "amount": [1.0]}),
                  daily=pd.DataFrame({"a": [1]}))
    src, slept = make(pro)
    src.etf_minutes("510300.SH", "20261105", "20261105")
    assert slept == []
    src.call("daily")
    src.call("daily")
    assert slept == []  # 其他接口不受间隔限制
    src.etf_minutes("510159.SZ", "20261105", "20261105")
    assert len(slept) == 1 and slept[0] == pytest.approx(61)


def test_api_min_interval_elapsed_no_wait():
    clock = Clock()
    pro = FakePro(stk_mins=pd.DataFrame({"trade_time": ["t"], "amount": [1.0]}))
    src, slept = make(pro, clock=clock)
    src.etf_minutes("510300.SH", "20261105", "20261105")
    clock.t = 30
    src.etf_minutes("510300.SH", "20261105", "20261105")
    assert slept == [pytest.approx(31)]


def test_stk_mins_rate_limit_returns_none_without_retry(caplog):
    pro = FakePro(stk_mins=Exception("抱歉，您访问接口(stk_mins)频率超限(1次/分钟)，权限的具体详情"))
    src, slept = make(pro)
    with caplog.at_level(logging.WARNING, logger="sources"):
        assert src.etf_minutes("510300.SH", "20261105", "20261105") is None
    assert slept == [] and len(pro.calls) == 1
    assert any("频率超限" in r.getMessage() for r in caplog.records)


def test_other_api_rate_limit_still_retried():
    src, slept = make(FakePro(daily=Exception("抱歉，您访问接口(daily)频率超限(1次/分钟)")))
    with pytest.raises(SourceError):
        src.call("daily")
    assert slept == [2, 4, 8]


def test_retry_warning_hides_secrets(caplog):
    secret = "key=SECRET123 boom"
    src, _ = make(FakePro(daily=Exception(secret)))
    with caplog.at_level(logging.WARNING, logger="sources"):
        with pytest.raises(SourceError):
            src.call("daily")
    retry_logs = [r.getMessage() for r in caplog.records if "重试" in r.getMessage()]
    assert len(retry_logs) == 3
    assert all("Exception" in m and "SECRET123" not in m for m in retry_logs)


IP_MSG = "您的IP数量超限，最大数量为10个！"


def test_ip_limit_fails_fast_and_stops_later_calls(caplog, monkeypatch, tmp_path):
    status = tmp_path / "tushare-status.json"
    monkeypatch.setenv("TUSHARE_STATUS_FILE", str(status))
    pro = FakePro(trade_cal=Exception(IP_MSG), daily=pd.DataFrame({"a": [1]}))
    src, slept = make(pro)
    with caplog.at_level(logging.WARNING, logger="sources"):
        with pytest.raises(IPLimited) as ei:
            src.call("trade_cal")
    assert isinstance(ei.value, SourceError)          # 调用方原有的 SourceError 兜底照样接得住
    assert len(pro.calls) == 1 and slept == []        # 不重试、不等待
    assert "IP数量超限" in src.ip_blocked
    assert any("拒绝了本机 IP" in r.getMessage() for r in caplog.records)
    with pytest.raises(IPLimited):
        src.call("daily")                             # 换接口也不再发出请求
    assert len(pro.calls) == 1
    st = json.loads(status.read_text(encoding="utf-8"))
    assert st == {"reason": "ip_limit", "api": "trade_cal", "detail": src.ip_blocked}


def test_ip_limit_marks_github_run_so_retry_skips(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("TUSHARE_STATUS_FILE", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    src, _ = make(FakePro(daily=Exception(IP_MSG)))
    with pytest.raises(IPLimited):
        src.call("daily")
    assert "::error title=tushare-ip-limit::" in capsys.readouterr().out


def test_ip_limit_without_status_file_env(monkeypatch, tmp_path):
    monkeypatch.delenv("TUSHARE_STATUS_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    src, _ = make(FakePro(daily=Exception(IP_MSG)))
    with pytest.raises(IPLimited):
        src.call("daily")
    assert list(tmp_path.iterdir()) == []


def test_concept_flow_and_members():
    flow = pd.DataFrame({"trade_date": [20261127], "ts_code": ["885001.TI"], "name": ["存储芯片"], "lead_stock": ["x"],
                         "net_amount": [12.3], "pct_change": [4.5], "company_num": [40]})
    members = pd.DataFrame({"ts_code": ["885001.TI"] * 3, "con_code": ["000001.SZ", "600000.SH", "300001.SZ"],
                            "con_name": ["a", "b", "c"], "is_new": ["Y", "N", None]})
    pro = FakePro(moneyflow_cnt_ths=flow, ths_member=members)
    src, _ = make(pro)
    got = src.concept_flow("20261127", "20261127")
    assert list(got.columns) == ["trade_date", "ts_code", "name", "net_amount", "pct_change", "company_num"]
    assert got["trade_date"].tolist() == ["20261127"]
    assert src.concept_members("885001.TI") == {"000001.SZ", "300001.SZ"}   # is_new = N 的已移出
    assert pro.calls[-1] == ("ths_member", {"ts_code": "885001.TI", "fields": "ts_code,con_code,con_name,is_new"})


def test_missing_columns_warns_and_returns_empty(caplog):
    src, _ = make(FakePro(daily=pd.DataFrame({"ts_code": ["a"], "foo": [1]})))
    with caplog.at_level(logging.WARNING, logger="sources"):
        d = src.stock_daily("20261105")
    assert d.empty and list(d.columns) == ["ts_code", "pct_chg", "amount"]
    assert any("缺少预期列" in r.getMessage() for r in caplog.records)


def test_margin_drops_partial_day_and_warns(caplog):
    df = pd.DataFrame({
        "trade_date": ["20261104"] * 3 + ["20261105"] * 2,
        "exchange_id": ["SSE", "SZSE", "BSE", "SSE", "SZSE"],
        "rzrqye": [1e10, 1e10, 1e9, 1e10, 1e10],
    })
    src, _ = make(FakePro(margin=df))
    with caplog.at_level(logging.WARNING, logger="sources"):
        m = src.margin("20261104", "20261105")
    assert list(m.trade_date) == ["20261104"] and m.balance.iloc[0] == pytest.approx(210.0)
    assert any("margin" in r.getMessage() and "20261105" in r.getMessage() for r in caplog.records)


def test_margin_all_nan_day_dropped_not_zero():
    nan = float("nan")
    df = pd.DataFrame({
        "trade_date": ["20261104"] * 2 + ["20261105"] * 2,
        "exchange_id": ["SSE", "SZSE"] * 2,
        "rzrqye": [1e10, 1e10, nan, nan],
    })
    src, _ = make(FakePro(margin=df))
    m = src.margin("20261104", "20261105")
    assert list(m.trade_date) == ["20261104"]


def test_limit_counts():
    lim = pd.DataFrame({"ts_code": list("abcd"), "limit": ["U", "U", "D", "Z"]})
    src, _ = make(FakePro(limit_list_d=lim))
    assert src.limit_counts("20261105") == {"up": 2, "down": 1}
    src2, _ = make(FakePro(limit_list_d=pd.DataFrame()))
    assert src2.limit_counts("20261105") == {"up": None, "down": None}


def test_inst_net_buy_unit_yuan_and_dedupe():
    # 同一席位同时在买入榜/卖出榜（side 0/1）会重复出现，应只计一次；单位元 -> 亿元
    ti = pd.DataFrame({
        "ts_code": ["a", "a", "a", "b"],
        "exalter": ["机构专用", "机构专用", "某营业部", "机构专用"],
        "buy": [3e8, 3e8, 9e8, 1e8], "sell": [1e8, 1e8, 0.0, 0.0],
        "net_buy": [2e8, 2e8, 9e8, 1e8], "side": [0, 1, 0, 0],
    })
    src, _ = make(FakePro(top_inst=ti))
    assert src.inst_net_buy("20261105") == pytest.approx(3.0)
    src2, _ = make(FakePro(top_inst=pd.DataFrame()))
    assert src2.inst_net_buy("20261105") is None


def test_shibor_renames_1w_1y():
    sh = pd.DataFrame({"date": ["20261105"], "on": [1.3], "1w": [1.4], "2w": [1.5], "1y": [1.6]})
    src, _ = make(FakePro(shibor=sh))
    df = src.shibor("20261101", "20261105")
    assert list(df.columns) == ["date", "on", "w1", "y1"] and df.w1.iloc[0] == 1.4 and df.y1.iloc[0] == 1.6


def test_repo_renames_weight_to_rate():
    rp = pd.DataFrame({"ts_code": ["DR007.IB"] * 2, "trade_date": ["20261106", "20261105"],
                       "weight": [1.345, 1.34], "repo_maturity": ["7D", "7D"]})
    pro = FakePro(repo_daily=rp)
    src, _ = make(pro)
    df = src.repo("DR007.IB", "20261101", "20261106")
    assert list(df.columns) == ["trade_date", "rate"]
    assert list(df.trade_date) == ["20261105", "20261106"] and df.rate.iloc[-1] == 1.345
    assert pro.calls[0][1]["ts_code"] == "DR007.IB"


def test_social_financing_columns():
    sf = pd.DataFrame({"month": ["202610", "202609"], "stk_endval": [4.4e5, 4.38e5], "inc_month": [1, 2]})
    pro = FakePro(sf_month=sf)
    src, _ = make(pro)
    df = src.social_financing("202409", "202610")
    assert list(df.columns) == ["month", "stk_endval"] and list(df.month) == ["202609", "202610"]
    assert pro.calls[0][1] == {"start_m": "202409", "end_m": "202610"}


def test_bond_fut_and_fx():
    pro = FakePro(
        fut_daily=pd.DataFrame({"ts_code": ["T.CFX"], "trade_date": ["20261105"], "close": [108.0]}),
        fx_daily=pd.DataFrame({"ts_code": ["UKOIL"], "trade_date": ["20261105"], "bid_close": [70.5]}),
    )
    src, _ = make(pro)
    assert src.bond_fut_10y("20261101", "20261105").close.iloc[0] == 108.0
    assert pro.calls[0][1]["ts_code"] == "T.CFX"
    fx = src.fx("UKOIL", "20261101", "20261105")
    assert list(fx.columns) == ["trade_date", "close"] and fx.close.iloc[0] == 70.5


def test_us_yields_and_m2():
    pro = FakePro(
        us_tycr=pd.DataFrame({"date": ["20261105"], "m1": [1], "y2": [3.9], "y10": [4.2]}),
        cn_m=pd.DataFrame({"month": ["202610"], "m1_yoy": [5.0], "m2_yoy": [8.0], "m1": [1]}),
    )
    src, _ = make(pro)
    assert list(src.us_yields("20261101", "20261105").columns) == ["date", "y2", "y10"]
    assert list(src.m2("202610", "202610").columns) == ["month", "m1_yoy", "m2_yoy"]


# ---------------------------------------------------------------- major_news

FMT = "%Y-%m-%d %H:%M:%S"


def _news_pro(rows):
    """模拟 major_news：窗口内按时间倒序返回最新的 800 行（与真实接口行为一致）。"""
    state = {"calls": []}

    def fake(start_date, end_date, fields=None):
        state["calls"].append((start_date, end_date))
        sel = [r for r in rows if start_date <= r[0] <= end_date]
        sel.sort(key=lambda r: r[0], reverse=True)
        sel = sel[:800]
        return pd.DataFrame({"pub_time": [r[0] for r in sel], "title": [r[1] for r in sel],
                             "src": "x", "url": "u"})

    return FakePro(major_news=fake), state


def _rows(n, day="2026-11-05"):
    base = datetime.strptime(f"{day} 00:00:00", FMT)
    return [((base + timedelta(seconds=10 * i)).strftime(FMT), f"T{i}") for i in range(n)]


def test_major_news_pages_backwards_until_window_exhausted():
    rows = _rows(2000)
    pro, st = _news_pro(rows)
    src, _ = make(pro)
    df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert len(df) == 2000 and df.title.is_unique
    assert len(st["calls"]) == 3  # 800 + 800 + 400，没有按固定时间窗口空转
    assert list(df.columns) == ["pub_time", "src", "title", "url"]
    assert df.pub_time.is_monotonic_increasing


def test_major_news_single_call_when_under_cap():
    pro, st = _news_pro(_rows(100))
    src, _ = make(pro)
    df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert len(df) == 100 and len(st["calls"]) == 1


def test_major_news_call_budget_caps_calls_and_warns(caplog):
    pro, st = _news_pro(_rows(4000))
    src, _ = make(pro)
    with caplog.at_level(logging.WARNING, logger="sources"):
        df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59", max_calls=2)
    assert len(st["calls"]) == 2 and len(df) == 1599  # 两页共享一条边界行，去重后少一条
    # 保留的是最新的行，且告警说明覆盖到哪里
    assert df.pub_time.max() == _rows(4000)[-1][0]
    assert any("仅覆盖" in r.getMessage() for r in caplog.records)


def test_major_news_same_second_page_still_progresses():
    rows = [("2026-11-05 10:00:00", f"S{i}") for i in range(800)] + [("2026-11-05 09:00:00", "early")]
    pro, st = _news_pro(rows)
    src, _ = make(pro)
    df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59", max_calls=5)
    assert "early" in set(df.title) and len(st["calls"]) <= 3


def test_major_news_quota_error_returns_partial_without_retry(caplog):
    rows = _rows(2000)
    inner, st = _news_pro(rows)

    def fake(start_date, end_date, fields=None):
        if len(st["calls"]) >= 1:
            st["calls"].append("blocked")
            raise Exception("抱歉，您访问接口(major_news)频率超限(30次/小时)，具体频次详情：https://tushare.pro/document/1?doc_id=108。")
        return inner.apis["major_news"](start_date, end_date, fields)

    src, slept = make(FakePro(major_news=fake))
    with caplog.at_level(logging.WARNING, logger="sources"):
        df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert len(df) == 800 and slept == []  # 第二页被限额拦下，不重试
    assert len(st["calls"]) == 2
    assert any("配额" in r.getMessage() for r in caplog.records)


def test_major_news_source_error_keeps_partial_pages(caplog):
    """第 2 页重试耗尽（SourceError，非配额）→ 保留第 1 页并 WARNING，不抛。"""
    inner, st = _news_pro(_rows(2000))

    def fake(start_date, end_date, fields=None):
        if len(st["calls"]) >= 1:
            st["calls"].append("down")
            raise Exception("timeout")
        return inner.apis["major_news"](start_date, end_date, fields)

    src, slept = make(FakePro(major_news=fake))
    with caplog.at_level(logging.WARNING, logger="sources"):
        df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert len(df) == 800 and slept == [2, 4, 8]
    assert any("取数失败" in r.getMessage() and "仅覆盖" in r.getMessage() for r in caplog.records)


def test_major_news_quota_error_before_any_data_returns_empty():
    pro = FakePro(major_news=Exception("抱歉，您访问接口(major_news)频率超限(40次/天)，具体频次详情"))
    src, slept = make(pro)
    df = src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert df.empty and list(df.columns) == ["pub_time", "src", "title", "url"] and slept == []


def test_news_coverage_ok_partial_failed():
    pro, _ = _news_pro(_rows(300))
    src, _ = make(pro)
    assert src.last_news_coverage()["status"] == "failed"  # 尚未调用
    src.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert src.last_news_coverage() == {"status": "ok", "since": None}

    # 预算用尽 → partial，since = 已覆盖的最早时刻
    pro2, _ = _news_pro(_rows(2000))
    src2, _ = make(pro2)
    df = src2.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59", max_calls=1)
    cov = src2.last_news_coverage()
    assert cov["status"] == "partial" and cov["since"] == df["pub_time"].min()

    # 第二页配额错误 → partial；第一页就配额错误 → failed（since 为 None）
    inner, st = _news_pro(_rows(2000))

    def quota_after_first(start_date, end_date, fields=None):
        if st["calls"]:
            raise Exception("抱歉，您访问接口(major_news)频率超限(30次/小时)")
        return inner.apis["major_news"](start_date, end_date, fields)

    src3, _ = make(FakePro(major_news=quota_after_first))
    src3.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert src3.last_news_coverage()["status"] == "partial"
    src4, _ = make(FakePro(major_news=Exception("抱歉，您访问接口(major_news)频率超限(40次/天)")))
    src4.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert src4.last_news_coverage() == {"status": "failed", "since": None}
    # 重试耗尽的普通错误且无数据 → failed
    src5, _ = make(FakePro(major_news=Exception("timeout")))
    src5.major_news("2026-11-05 00:00:00", "2026-11-05 23:59:59")
    assert src5.last_news_coverage()["status"] == "failed"


def test_major_news_empty():
    src, _ = make(FakePro(major_news=pd.DataFrame()))
    df = src.major_news("2026-11-06 00:00:00", "2026-11-06 03:00:00")
    assert df.empty and list(df.columns) == ["pub_time", "src", "title", "url"]


def test_from_env_requires_token(monkeypatch):
    monkeypatch.delenv("TUSHARE_TOKEN", raising=False)
    with pytest.raises(SourceError):
        TushareSource.from_env()


def test_results_sorted_ascending():
    pro = FakePro(fund_daily=pd.DataFrame({"trade_date": ["20261105", "20261103", "20261104"],
                                           "close": [3.0, 1.0, 2.0], "amount": [1.0, 1.0, 1.0]}))
    src, _ = make(pro)
    assert list(src.etf_daily("510300.SH", "20261101", "20261105").close) == [1.0, 2.0, 3.0]


# ---------------------------------------------------------------- 配额类频控不重试 / fx 残缺日线

@pytest.mark.parametrize("quota", ["40次/天", "30次/小时"])
def test_daily_or_hourly_quota_is_not_retried_for_any_api(quota):
    from sources import RateLimited
    pro = FakePro(daily=Exception(f"抱歉，您访问接口(daily)频率超限({quota})，具体频次详情"))
    src, slept = make(pro)
    with pytest.raises(RateLimited):
        src.call("daily")
    assert slept == [] and len(pro.calls) == 1


def _fx_frame(ticks, last_dates=None):
    dates = last_dates or [f"2026110{i}" for i in range(1, len(ticks) + 1)]
    return pd.DataFrame({"ts_code": "UKOIL", "trade_date": dates, "bid_close": [100.0 + i for i in range(len(ticks))],
                         "tick_qty": ticks})


def test_fx_drops_stub_bar_and_warns_when_latest(caplog):
    df = _fx_frame([380000, 390000, 400000, 3])
    src, _ = make(FakePro(fx_daily=df))
    with caplog.at_level(logging.WARNING, logger="sources"):
        out = src.fx("UKOIL", "20261101", "20261105")
    assert list(out.trade_date) == ["20261101", "20261102", "20261103"]
    assert list(out.columns) == ["trade_date", "close"]
    assert any("不完整" in r.getMessage() and "UKOIL" in r.getMessage() for r in caplog.records)


def test_fx_keeps_interior_low_tick_bars(caplog):
    df = _fx_frame([380000, 4, 400000, 390000])  # 中间一根（如周末空桩）不动，只看最新一根
    src, _ = make(FakePro(fx_daily=df))
    with caplog.at_level(logging.WARNING, logger="sources"):
        out = src.fx("UKOIL", "20261101", "20261105")
    assert list(out.trade_date) == ["20261101", "20261102", "20261103", "20261104"]
    assert not caplog.records


def test_fx_tick_regime_change_is_not_mistaken_for_stub():
    # 真实数据：USDOLLAR 的 tick_qty 在 10/30 前后由 ~10 万降到 ~1 万，最新几根都是完整日线
    df = _fx_frame([99434, 112230, 1, 8344, 7974, 12194, 9872])
    src, _ = make(FakePro(fx_daily=df))
    assert len(src.fx("USDOLLAR", "20261101", "20261107")) == 7


def test_fx_without_tick_qty_keeps_all_rows():
    df = _fx_frame([1, 1, 1]).drop(columns="tick_qty")
    src, _ = make(FakePro(fx_daily=df))
    assert len(src.fx("UKOIL", "20261101", "20261105")) == 3


def test_fut_mapping_columns_and_sort():
    fm = pd.DataFrame({"ts_code": ["T.CFX"] * 3, "trade_date": ["20261106", "20261104", "20261105"],
                       "mapping_ts_code": ["T2612.CFX", "T2612.CFX", "T2612.CFX"]})
    pro = FakePro(fut_mapping=fm)
    src, _ = make(pro)
    df = src.fut_mapping("T.CFX", "20261101", "20261106")
    assert list(df.columns) == ["trade_date", "mapping_ts_code"]
    assert list(df.trade_date) == ["20261104", "20261105", "20261106"]
    kw = pro.calls[0][1]
    assert kw["ts_code"] == "T.CFX" and kw["start_date"] == "20261101" and kw["end_date"] == "20261106"


def test_fut_mapping_empty_keeps_columns():
    src, _ = make(FakePro(fut_mapping=pd.DataFrame()))
    df = src.fut_mapping("SC.INE", "20261101", "20261106")
    assert df.empty and list(df.columns) == ["trade_date", "mapping_ts_code"]


def test_trade_days_between_sorted_with_future():
    cal = pd.DataFrame({"cal_date": ["20261125", "20261120", "20261123"], "is_open": [1, 1, 1]})
    pro = FakePro(trade_cal=cal)
    src, _ = make(pro)
    assert src.trade_days_between("20261120", "20261130") == ["20261120", "20261123", "20261125"]
    kw = pro.calls[0][1]
    assert kw["exchange"] == "SSE" and kw["is_open"] == 1 and kw["end_date"] == "20261130"
    src2, _ = make(FakePro(trade_cal=pd.DataFrame()))
    assert src2.trade_days_between("20261120", "20261130") == []


def test_sw_classify_columns():
    df = pd.DataFrame({"index_code": ["801081.SI"], "industry_name": ["半导体"], "level": ["L2"],
                       "parent_code": ["801080.SI"], "x": 1})
    pro = FakePro(index_classify=df)
    src, _ = make(pro)
    out = src.sw_classify()
    assert list(out.columns) == ["index_code", "industry_name", "level", "parent_code"]
    assert pro.calls[0][1]["src"] == "SW2021"


def test_sw_daily_range_paginates_sorted():
    def page(**kw):
        n = 4000 if kw.get("offset", 0) == 0 else 3
        return pd.DataFrame({"ts_code": "801081.SI", "trade_date": ["20261105"] * n, "name": "半导体Ⅱ",
                             "pct_change": 1.0, "amount": 2.0, "float_mv": 3.0, "extra": 1})

    pro = FakePro(sw_daily=page)
    src, _ = make(pro)
    df = src.sw_daily_range("20260920", "20261105")
    assert len(df) == 4003 and list(df.columns) == ["ts_code", "trade_date", "name", "pct_change", "amount", "float_mv"]
    assert pro.calls[1][1]["offset"] == 4000 and pro.calls[0][1]["start_date"] == "20260920"


def test_winner_rate_paginates_and_circ_mv():
    def cyq(**kw):
        n = 6000 if kw.get("offset", 0) == 0 else 2
        return pd.DataFrame({"ts_code": [f"{i}" for i in range(n)], "winner_rate": 50.0, "extra": 1})

    pro = FakePro(cyq_perf=cyq, daily_basic=pd.DataFrame({"ts_code": ["600519.SH"], "circ_mv": [1.0], "x": 1}))
    src, _ = make(pro)
    assert len(src.winner_rate("20261105")) == 6002
    assert pro.calls[0][1]["trade_date"] == "20261105"
    mv = src.circ_mv("20261105")
    assert list(mv.columns) == ["ts_code", "circ_mv"] and len(mv) == 1


# ---------------------------------------------------------------- 估值·筹码

def test_index_pb_columns_and_call():
    pro = FakePro(index_dailybasic=pd.DataFrame({"trade_date": [20261106, 20261105], "pb": [1.33, 1.30],
                                                 "extra": [1, 2]}))
    src, _ = make(pro)
    d = src.index_pb("000300.SH", "20161106", "20261106")
    assert list(d.columns) == ["trade_date", "pb"] and list(d.trade_date) == ["20261105", "20261106"]
    name, kw = pro.calls[0]
    assert name == "index_dailybasic" and kw["ts_code"] == "000300.SH" and kw["fields"] == "trade_date,pb"
    assert make(FakePro(index_dailybasic=pd.DataFrame()))[0].index_pb("x", "a", "b").empty


def test_market_stats_sums_and_drops_missing_market(caplog):
    df = pd.DataFrame({
        "trade_date": ["20261104", "20261104", "20261105", "20261105", "20261106"],
        "ts_code": ["SH_MARKET", "SZ_MARKET", "SH_MARKET", "SZ_MARKET", "SH_MARKET"],
        "float_mv": [575067.0, 320548.0, 575000.0, 320000.0, 575100.0],
        "amount": [7733.0, 8857.0, 7000.0, 8000.0, 7500.0],
    })
    src, _ = make(FakePro(daily_info=df))
    with caplog.at_level(logging.WARNING, logger="sources"):
        m = src.market_stats("20261104", "20261106")
    assert list(m.columns) == ["trade_date", "float_mv", "amount"]
    assert list(m.trade_date) == ["20261104", "20261105"]  # 20261106 只有沪市 → 丢弃
    assert m.float_mv.iloc[0] == pytest.approx(895615.0) and m.amount.iloc[0] == pytest.approx(16590.0)
    assert any("daily_info" in r.getMessage() and "20261106" in r.getMessage() for r in caplog.records)
    assert make(FakePro(daily_info=pd.DataFrame()))[0].market_stats("a", "b").empty


def test_margin_detail_excludes_bse_scales_and_drops_partial_day(caplog):
    df = pd.DataFrame({
        "trade_date": ["20261104"] * 3 + ["20261105"] * 1,
        "exchange_id": ["SSE", "SZSE", "BSE", "SSE"],
        "rzye": [1.1688e12, 0.9e12, 5e9, 1.2e12],
        "rzmre": [8e10, 7e10, 1e9, 8e10],
    })
    src, _ = make(FakePro(margin=df))
    with caplog.at_level(logging.WARNING, logger="sources"):
        m = src.margin_detail("20261104", "20261105")
    assert list(m.columns) == ["trade_date", "rzye", "rzmre"]
    assert list(m.trade_date) == ["20261104"]
    assert m.rzye.iloc[0] == pytest.approx(20688.0) and m.rzmre.iloc[0] == pytest.approx(1500.0)
    assert any("margin" in r.getMessage() and "20261105" in r.getMessage() for r in caplog.records)
    assert make(FakePro(margin=pd.DataFrame()))[0].margin_detail("a", "b").empty


def test_eco_cal_columns_and_order():
    cols = ["date", "time", "country", "event", "value", "pre_value", "fore_value"]
    raw = pd.DataFrame({
        "date": ["20261113", "20261109", "20261109"], "time": ["17:00", "09:30", "09:00"],
        "country": ["中国"] * 3, "event": ["c", "b", "a"], "value": [None, "0.8%", "1%"],
        "pre_value": ["1", "2", "3"], "fore_value": ["4", "5", "6"], "extra": [1, 2, 3]})
    pro = FakePro(eco_cal=raw)
    src, _ = make(pro)
    df = src.eco_cal("20261101", "20261130", "中国")
    assert list(df.columns) == cols
    assert list(df["event"]) == ["a", "b", "c"]
    name, kw = pro.calls[0]
    assert name == "eco_cal"
    assert kw["country"] == "中国" and kw["start_date"] == "20261101" and kw["end_date"] == "20261130"


def test_eco_cal_empty_has_columns():
    src, _ = make(FakePro(eco_cal=pd.DataFrame()))
    assert list(src.eco_cal("20261101", "20261130", "美国").columns) == \
        ["date", "time", "country", "event", "value", "pre_value", "fore_value"]


def test_cn_cpi_ppi_columns():
    pro = FakePro(cn_cpi=pd.DataFrame({"month": ["202610"], "nt_yoy": [0.2], "x": [1]}),
                  cn_ppi=pd.DataFrame({"month": ["202610"], "ppi_yoy": [-1.0], "x": [1]}))
    src, _ = make(pro)
    assert list(src.cn_cpi("202601", "202610").columns) == ["month", "nt_yoy"]
    assert list(src.cn_ppi("202601", "202610").columns) == ["month", "ppi_yoy"]
    assert pro.calls[0][1]["fields"] == "month,nt_yoy" and pro.calls[1][1]["fields"] == "month,ppi_yoy"
    assert pro.calls[0][1]["start_m"] == "202601"


def test_em_and_ths_etf_minutes_parsing_and_retry():
    import json
    calls = []

    def fake_http(url, referer=None):
        calls.append((url, referer))
        if "eastmoney" in url:
            if len(calls) == 1:
                raise ConnectionError("transient disconnect")
            return json.dumps({"data": {"trends": [
                "2026-11-04 09:30,100.0",
                "2026-11-05 14:31,250.5",
                "2026-11-06 09:31,999.0",
            ]}})
        return 'quotebridge_v4_time_hs_159919_today({"hs_159919":{"date":"20261105","data":"0930,4.14,1000,4.14,200;1435,4.15,3000,4.14,600"}})'

    src, slept = make(FakePro(), http_get=fake_http)
    em_df = src.em_etf_minutes("510300.SH", "20261104", "20261105")
    assert slept == [pytest.approx(0.3)]
    assert "secid=1.510300" in calls[0][0]
    assert list(em_df["trade_time"]) == ["2026-11-04 09:30:00", "2026-11-05 14:31:00"]
    assert list(em_df["amount"]) == [100.0, 250.5]

    ths_df = src.ths_etf_minutes("159919.SZ", "20261104", "20261105")
    assert "hs_159919/today.js" in calls[-1][0]
    assert list(ths_df["trade_time"]) == ["2026-11-05 09:30:00", "2026-11-05 14:35:00"]
    assert list(ths_df["amount"]) == [1000.0, 3000.0]
    # 日期不在请求区间内 → None
    assert src.ths_etf_minutes("159919.SZ", "20261101", "20261104") is None
