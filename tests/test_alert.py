import json

import alert
import healthcheck as hc

OK_PAGE = None


def _page(tmp_path, payload):
    p = tmp_path / "index.html"
    p.write_text("<script>\nconst DATA = " + json.dumps(payload, ensure_ascii=False) + ";\n</script>", encoding="utf-8")
    return str(p)


def _payload(**over):
    D = "20261127"
    cards = lambda keys: [{"key": k, "label": k, "value": 1.0, "date": "202610"} for k in keys]
    data = {
        "meta": {"trade_date": D, "expected_trade_date": D, "generated_at": "2026-11-27 21:05", "warnings": []},
        "indices": [{}], "liquidity_index": {"date": D, "value": 50}, "sector_flow": {"date": D},
        "watch": {"date": D}, "concentration": {"date": D}, "temperature": {"series": [1]},
        "valuation": {"pb": {"date": D}, "chips": {"date": D}}, "seesaw": {"status": "ok", "asof": "2026-11-27"},
        "limit_page": True,
        "intraday": {"meta": {"trade_date": D, "points_count": 241, "total_grid": 241, "source": "东财"}},
        "eco_calendar": {"status": "ok", "events": [{}]},
        "liquidity": {"macro": cards(hc.CN_CARDS), "external": cards(hc.US_CARDS)},
    }
    data.update(over)
    return data


def test_healthy_page_has_no_problems(tmp_path):
    assert alert.collect_problems(_page(tmp_path, _payload()), "success", "build") == []
    assert hc.health_summary(_payload())["status"] == "ok"


def test_module_checks_catch_stale_and_missing(tmp_path):
    bad = _payload(meta={"trade_date": "20261126", "expected_trade_date": "20261127", "generated_at": "x", "warnings": []},
                   sector_flow={"date": "20261125"}, limit_page=False, seesaw={"status": "unavailable"},
                   intraday={"meta": {"trade_date": "20261126", "points_count": 241, "total_grid": 241,
                                      "archived": True}})
    got = {p["item"]: p for p in alert.collect_problems(_page(tmp_path, bad), "success", "build")}
    assert got["交易日"]["level"] == "fail" and "11/27" in got["交易日"]["detail"]
    assert "11/25" in got["板块资金流"]["detail"]
    assert {"涨停地图", "资金跷跷板", "盘中分时"} <= set(got)
    assert hc.health_summary(bad)["items"][0]["level"] == "fail"   # 问题排在前面


def test_intraday_in_session_partial_chart_is_ok():
    data = _payload(intraday={"meta": {"trade_date": "20261130", "points_count": 90, "total_grid": 241}})
    item = next(r for r in hc.check_modules(data) if r["item"] == "盘中分时")
    assert item["level"] == "ok"
    data["intraday"]["meta"]["trade_date"] = "20261127"
    assert next(r for r in hc.check_modules(data) if r["item"] == "盘中分时")["level"] == "warn"


def test_job_failure_without_page_and_verify_stage(tmp_path):
    missing = str(tmp_path / "none.html")
    items = [p["item"] for p in alert.collect_problems(missing, "failure", "build")]
    assert items == ["页面生成"]
    assert [p["item"] for p in alert.collect_problems(missing, "failure", "verify")] == ["上线核对"]
    assert alert.collect_problems(missing, "success", "verify") == []


def test_tushare_ip_limit_named_first(tmp_path):
    status = tmp_path / "tushare-status.json"
    status.write_text(json.dumps({"reason": "ip_limit", "api": "trade_cal",
                                  "detail": "Exception：您的IP数量超限，最大数量为10个！"}, ensure_ascii=False),
                      encoding="utf-8")
    missing = str(tmp_path / "none.html")
    got = alert.collect_problems(missing, "failure", "build", tushare_status=str(status))
    assert [p["item"] for p in got] == ["Tushare 接口", "页面生成"]
    assert got[0]["level"] == "fail" and "IP数量超限" in got[0]["detail"]
    # 没有状态文件 / 文件坏了 / 不是 IP 问题：不多报
    assert alert.tushare_problem(str(tmp_path / "nope.json")) is None
    status.write_text("{bad", encoding="utf-8")
    assert alert.tushare_problem(str(status)) is None
    status.write_text('{"reason": "other"}', encoding="utf-8")
    assert alert.tushare_problem(str(status)) is None
    # verify 阶段不看它
    assert [p["item"] for p in alert.collect_problems(missing, "failure", "verify", tushare_status=str(status))] == ["上线核对"]


def test_fetch_fail_names_ip_limit():
    meta = {"warnings": ["两融余额 取数失败（IPLimited: margin: Tushare 拒绝了本机 IP）"], "tushare_blocked": "IP数量超限"}
    item = hc._fetch_fail_result(meta)
    assert item["level"] == "warn" and "两融余额" in item["detail"] and "IP 数超限" in item["detail"]
    assert "IP 数超限" in hc._fetch_fail_result({"warnings": [], "tushare_blocked": "x"})["detail"]
    assert hc._fetch_fail_result({"warnings": []})["level"] == "ok"


class FakeGH:
    def __init__(self, issues=None):
        self.issues, self.calls = issues or [], []

    def call(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "GET":
            return self.issues
        if method == "POST" and path == "/issues":
            return {"number": 7}
        return {}


P1 = [hc._res("warn", "盘中分时", "0 个分钟点")]


def test_sync_opens_issue_with_mention_and_label():
    gh, sent = FakeGH(), []
    msg = alert.sync(gh, P1, "RUN", "qqjjtt", "2026-11-27 21:05", notify=lambda t, x: sent.append(t))
    method, path, body = gh.calls[-1]
    assert msg == "新开告警 #7" and (method, path) == ("POST", "/issues")
    assert body["labels"] == [alert.LABEL] and body["body"].startswith("@qqjjtt ") and "盘中分时" in body["title"]
    assert sent


def test_sync_same_problems_only_updates_body_changed_problems_comment():
    issue = {"number": 3, "body": alert.issue_body(P1, "R", None, None)}
    gh = FakeGH([issue])
    assert "只更新" in alert.sync(gh, [hc._res("warn", "盘中分时", "日期变了")], "RUN", "o", None)
    assert [c[0] for c in gh.calls] == ["GET", "PATCH"]
    gh = FakeGH([issue])
    assert "已评论" in alert.sync(gh, P1 + [hc._res("fail", "交易日", "x")], "RUN", "o", None)
    assert gh.calls[-1][1] == "/issues/3/comments"


def test_sync_recovery_closes_issue():
    gh = FakeGH([{"number": 3, "body": ""}, {"number": 9, "pull_request": {}}])
    assert alert.sync(gh, [], "RUN", "o", None) == "已恢复，关闭 #3"
    assert gh.calls[-1] == ("PATCH", "/issues/3", {"state": "closed", "state_reason": "completed"})
    assert alert.sync(FakeGH(), [], "RUN", "o", None) == "全部正常，无告警"


def test_main_never_fails_without_token(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    assert alert.main(["--html", str(tmp_path / "none.html"), "--job-status", "failure"]) == 0
    assert "页面生成" in capsys.readouterr().out


def test_fetch_failures_from_build_warnings_are_reported():
    data = _payload(meta={"trade_date": "20261127", "expected_trade_date": "20261127", "generated_at": "x",
                          "warnings": ["margin 调用失败（Exception：x），第 1 次重试",
                                       "两融余额 取数失败（SourceError: margin 调用失败）",
                                       "Shibor 取数失败（SourceError: shibor）", "两融余额 取数失败（again）"]})
    item = next(r for r in hc.check_modules(data) if r["item"] == "取数失败")
    assert item["level"] == "warn" and item["detail"].startswith("两融余额、Shibor（")
    assert next(r for r in hc.check_modules(_payload()) if r["item"] == "取数失败")["level"] == "ok"


def test_source_error_brief_hides_secrets(monkeypatch):
    import sources
    monkeypatch.setenv("TUSHARE_TOKEN", "tok123")
    e = Exception("服务繁忙 tok123 请访问 https://tushare.pro/x?a=1 abcdefghijklmnopqrstuvwxyz0123")
    out = sources._brief(e)
    assert "tok123" not in out and "http" not in out and "abcdefghij" not in out and out.startswith("服务繁忙")
    assert sources._brief(Exception("抱歉，您每分钟最多访问该接口500次 key=SECRET123")) == "抱歉，您每分钟最多访问该接口500次 key=***"


def test_concept_flow_freshness_checked_only_when_present():
    assert "概念资金流" not in {r["item"] for r in hc.check_modules(_payload())}
    stale = _payload(concept_flow={"date": "20261126"})
    item = next(r for r in hc.check_modules(stale) if r["item"] == "概念资金流")
    assert item["level"] == "warn" and "11/26" in item["detail"]
    fresh = _payload(concept_flow={"date": "20261127"})
    assert next(r for r in hc.check_modules(fresh) if r["item"] == "概念资金流")["level"] == "ok"


def test_github_call_retries_network_errors_but_not_4xx():
    import io

    import pytest
    import urllib.error

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    calls, slept = [], []

    def flaky(req, timeout):
        calls.append(req.full_url)
        if len(calls) < 3:
            raise urllib.error.URLError("timed out")
        return Resp(b'{"ok": true}')

    gh = alert.GitHub("o/r", "t", urlopen=flaky, sleep=slept.append)
    assert gh.call("GET", "/issues") == {"ok": True}
    assert len(calls) == 3 and slept == [5, 15]

    def forbidden(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    calls.clear(); slept.clear()
    with pytest.raises(urllib.error.HTTPError):
        alert.GitHub("o/r", "t", urlopen=forbidden, sleep=slept.append).call("GET", "/issues")
    assert len(calls) == 1 and slept == []

    def down(req, timeout):
        calls.append(1)
        raise TimeoutError()

    calls.clear(); slept.clear()
    with pytest.raises(TimeoutError):
        alert.GitHub("o/r", "t", urlopen=down, sleep=slept.append).call("GET", "/issues")
    assert len(calls) == 4 and slept == [5, 15, 30]
