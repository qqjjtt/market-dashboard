"""构建体检与上线核对（只用标准库）。

两种用法：
  python healthcheck.py site/index.html [--live-url URL]
      体检刚构建好的页面（关键数据是否齐全、有没有漏跑），永远 exit 0，不拦发布；
      结论写进 GITHUB_OUTPUT（status、generated_at）和 GITHUB_STEP_SUMMARY。
  python healthcheck.py --verify-live URL --expect-generated TEXT [--status S]
      部署后轮询线上页面，确认已更新到本次版本；没更新到、或体检结论是 fail 时 exit 1（运行标红）。
  python healthcheck.py --gate URL --event EVENT
      定时运行的闸门：只在时段窗口内、且本时段线上还没更新过时才构建；结论写进 GITHUB_OUTPUT（run=true|false）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SH = ZoneInfo("Asia/Shanghai")
# 北京时间的两个定时点（构建开始时刻）。Tushare 闸门限速后（每分钟最多 4 次、间隔 3–5 秒）一次构建约 1 小时，
# 所以比原来的 12:30、21:00 提前约 1 小时开始，页面大致在 12:30、21:00 前后上线
SLOTS = ((11, 35), (20, 0))
# 每个时段允许构建的窗口（北京时间，含两端）。GitHub 定时会晚到几小时，所以 workflow 里多放几条 cron，
# 落进窗口的第一条构建，其余的由闸门跳过。窗口比定时点早 10 分钟开：按时到达的 cron（11:33、19:58）
# 常常比定时点早一两分钟，之前窗口从 11:35、20:00 才开，按时那条全被跳过。晚上窗口放到 23:30，接住晚到的那几条
WINDOWS = (((11, 25), (14, 0)), ((19, 50), (23, 30)))
# 早上补跑窗口（周二至周六）：前一个工作日晚上时段没构建成（GitHub 定时晚到、落在窗口外被跳过）时，
# 7 点前后补跑一次，页面仍是前一交易日收盘后的数据；晚上已构建过就跳过
MORNING = ((7, 0), (9, 0))
CN_CARDS = ("cn_cpi", "cn_ppi")
US_CARDS = ("us_cpi", "us_ppi", "us_nfp", "us_unrate")
ICON = {"ok": "✅", "warn": "⚠️", "fail": "❌"}


def extract_payload(html: str) -> dict | None:
    """取页面里嵌入的 `const DATA = ...;` JSON；取不到或 JSON 坏返回 None。"""
    m = re.search(r"const DATA = ([^\n]*);\n", html or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _res(level: str, item: str, detail: str) -> dict:
    return {"level": level, "item": item, "detail": detail}


def _dict(v) -> dict:
    return v if isinstance(v, dict) else {}


def _list(v) -> list:
    return v if isinstance(v, list) else []


def _find_card(cards, key):
    return next((c for c in _list(cards) if isinstance(c, dict) and c.get("key") == key), None)


def _calendar_result(data: dict) -> dict:
    eco = data.get("eco_calendar")
    events = _list(eco.get("events")) if isinstance(eco, dict) else []
    if not isinstance(eco, dict) or eco.get("status") == "failed" or not events:
        return _res("fail", "财经日历", "取数失败或没有事件")
    if eco.get("status") == "stale":
        return _res("warn", "财经日历", "本次未能刷新，用的是存档")
    return _res("ok", "财经日历", f"{len(events)} 条事件")


def _card_result(cards, key, miss_level: str) -> dict:
    card = _find_card(cards, key)
    if card is None or card.get("value") is None:
        return _res(miss_level, f"卡片 {key}", "缺失或无数据")
    v = card["value"]
    v = f"{v:.2f}".rstrip("0").rstrip(".") if isinstance(v, float) else v
    return _res("ok", f"卡片 {card.get('label') or key}", f"{v}{card.get('unit') or ''}（{card.get('date')}）")


def _md(d) -> str:
    d = str(d or "")
    return f"{d[4:6]}/{d[6:8]}" if len(d) == 8 and d.isdigit() else (d or "—")


def _fresh(item: str, got, D: str, level: str = "warn") -> dict:
    """模块数据日期应等于页面交易日；缺失或落后都报。"""
    got = str(got) if got else ""
    if not got:
        return _res(level, item, "缺失")
    if D and got < D:
        return _res(level, item, f"数据停在 {_md(got)}，页面交易日是 {_md(D)}")
    return _res("ok", item, _md(got))


def _trade_day_result(meta: dict) -> dict:
    D, want = str(meta.get("trade_date") or ""), str(meta.get("expected_trade_date") or "")
    if want and D < want:
        return _res("fail", "交易日", f"{_md(want)} 的全市场日线没取到，页面停在 {_md(D)}")
    return _res("ok", "交易日", _md(D))


def _intraday_result(data: dict, D: str) -> dict:
    intra = data.get("intraday")
    if not isinstance(intra, dict):
        return _res("warn", "盘中分时", "缺失")
    m = _dict(intra.get("meta"))
    day, pts, total = str(m.get("trade_date") or ""), m.get("points_count") or 0, m.get("total_grid") or 0
    if m.get("archived"):
        return _res("warn", "盘中分时", f"实时分时没取到，显示的是 {_md(day)} 的存档")
    if not pts:
        return _res("warn", "盘中分时", "0 个分钟点（分时数据源全部取不到）")
    if total and pts < total and day <= D:   # 已收盘的交易日却不完整；盘中构建（当天、晚于页面交易日）不算
        return _res("warn", "盘中分时", f"{_md(day)} 只有 {pts}/{total} 个分钟点")
    return _res("ok", "盘中分时", f"{_md(day)} {pts}/{total} · {m.get('source') or '—'}")


_FETCH_FAIL = re.compile(r"^(.+?) 取数失败（")


def _fetch_fail_result(meta: dict) -> dict:
    """构建告警里「某某 取数失败」的条目：接口重试后仍失败、页面上这一块是空的或用的旧数据。
    Tushare 拒绝了本机 IP（meta.tushare_blocked）时，原因写成 IP 数超限。"""
    labels = list(dict.fromkeys(m.group(1) for w in _list(meta.get("warnings"))
                                if (m := _FETCH_FAIL.match(str(w)))))
    blocked = meta.get("tushare_blocked")
    if not labels and not blocked:
        return _res("ok", "取数失败", "没有")
    why = "Tushare 拒绝了本次构建的 IP：token 的 IP 数超限" if blocked else "接口重试后仍失败"
    more = f" 等 {len(labels)} 项" if len(labels) > 5 else ""
    names = "、".join(labels[:5]) + more if labels else "部分数据"
    return _res("warn", "取数失败", f"{names}（{why}）")


def check_modules(data: dict) -> list[dict]:
    """逐个面板看数据有没有、是不是当天的。只看页面数据本身，不联网。"""
    meta = _dict(data.get("meta"))
    D = str(meta.get("trade_date") or "")
    out = [_trade_day_result(meta)]
    out.append(_res("fail", "指数行情", "缺失") if not _list(data.get("indices"))
               else _res("ok", "指数行情", f"{len(_list(data.get('indices')))} 个"))
    li = _dict(data.get("liquidity_index"))
    out.append(_res("warn", "流动性指数", "没有读数") if li.get("value") is None
               else _fresh("流动性指数", li.get("date"), D))
    out.append(_fresh("板块资金流", _dict(data.get("sector_flow")).get("date"), D))
    if "concept_flow" in data:   # 同花顺概念口径（板块流向「概念」+ 热力墙热门概念）
        out.append(_fresh("概念资金流", _dict(data.get("concept_flow")).get("date"), D))
    out.append(_fresh("国家队", _dict(data.get("watch")).get("date"), D))
    out.append(_fresh("散户情绪·集中度", _dict(data.get("concentration")).get("date"), D))
    if not _list(_dict(data.get("temperature")).get("series")):
        out.append(_res("warn", "散户情绪·温度", "缺失"))
    val = _dict(data.get("valuation"))
    out.append(_fresh("估值", _dict(val.get("pb")).get("date"), D))
    out.append(_fresh("筹码", _dict(val.get("chips")).get("date"), D))
    ss = data.get("seesaw")
    if isinstance(ss, dict):
        out.append(_res("ok", "资金跷跷板", _md(str(ss.get("asof") or "").replace("-", ""))) if ss.get("status") == "ok"
                   else _res("warn", "资金跷跷板", f"状态 {ss.get('status') or '缺失'}"))
    if data.get("limit_page") is False:
        out.append(_res("warn", "涨停地图", "本次没有生成"))
    elif data.get("limit_page") is True:
        out.append(_res("ok", "涨停地图", "已生成"))
    out.append(_intraday_result(data, D))
    out.append(_fetch_fail_result(meta))
    return out


def check_payload(data: dict | None) -> list[dict]:
    if data is None:
        return [_res("fail", "页面数据", "页面里找不到数据")]
    liq = _dict(data.get("liquidity"))
    out = check_modules(data)
    out.append(_calendar_result(data))
    out += [_card_result(liq.get("macro"), k, "fail") for k in CN_CARDS]
    out += [_card_result(liq.get("external"), k, "warn") for k in US_CARDS]
    n = len(_list(_dict(data.get("meta")).get("warnings")))
    out.append(_res("ok", "构建告警", f"{n} 条"))
    return out


def health_summary(data: dict | None) -> dict:
    """给页面用的体检结论：整体状态 + 各项结果（问题在前）。"""
    results = check_payload(data)
    rank = {"fail": 0, "warn": 1, "ok": 2}
    results.sort(key=lambda r: rank.get(r["level"], 3))
    return {"status": overall(results), "items": results}


def overall(results: list[dict]) -> str:
    levels = {r["level"] for r in results}
    return "fail" if "fail" in levels else "warn" if "warn" in levels else "ok"


def expected_slots(start: datetime, end: datetime) -> list[datetime]:
    """北京时间 (start, end] 内所有工作日的 SLOTS 定时点，升序。不看 A 股节假日。"""
    start, end = start.astimezone(SH), end.astimezone(SH)
    out = []
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day <= end:
        if day.weekday() < 5:
            for h, m in SLOTS:
                s = day.replace(hour=h, minute=m)
                if start < s <= end:
                    out.append(s)
        day += timedelta(days=1)
    return out


def _deadline(slot: datetime, grace: timedelta) -> datetime:
    """定时点最晚该在何时上线：中午时段过宽限期；晚上时段还有第二天早上的补跑，到补跑窗口结束才算漏。"""
    if (slot.hour, slot.minute) == SLOTS[-1]:
        (h, m) = MORNING[1]
        return (slot + timedelta(days=1)).replace(hour=h, minute=m)
    return slot + grace


def missed_slots(prev_generated: str | None, now: datetime, grace_hours: float = 3.0) -> list[str]:
    """上次上线之后、已过最晚上线时间仍没跑的定时点（"MM-DD HH:MM"）。"""
    if not prev_generated:
        return []
    prev = datetime.strptime(prev_generated, "%Y-%m-%d %H:%M").replace(tzinfo=SH)
    grace = timedelta(hours=grace_hours)
    return [s.strftime("%m-%d %H:%M") for s in expected_slots(prev, now + timedelta(days=1))
            if _deadline(s, grace) <= now]


def summary_markdown(results: list[dict], warnings: list[str], missed: list[str]) -> str:
    lines = ["## 构建体检", "", "| 结果 | 项目 | 说明 |", "| --- | --- | --- |"]
    for r in results:
        lines.append(f"| {ICON.get(r['level'], r['level'])} | {r['item']} | {r['detail']} |")
    if missed:
        lines += ["", "**漏跑的定时点：** " + "、".join(missed)]
    if warnings:
        lines += ["", f"<details><summary>构建告警原文（{len(warnings)} 条）</summary>", ""]
        lines += [f"- {w}" for w in warnings]
        lines += ["", "</details>"]
    return "\n".join(lines) + "\n"


def _fetch_url(url: str, timeout: float = 20) -> str:
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(f"{url}{sep}t={int(time.time())}", headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310
        return r.read().decode("utf-8", "replace")


def _generated_at(html: str) -> str | None:
    return _dict(_dict(extract_payload(html)).get("meta")).get("generated_at")


def live_check(url: str, now: datetime | None = None, fetch=None) -> list[dict]:
    """用线上（上一版）页面的生成时间检查有没有漏跑；返回要追加的结果项。"""
    now = now or datetime.now(SH)
    fetch = fetch or _fetch_url
    try:
        prev = _generated_at(fetch(url))
    except Exception:  # noqa: BLE001
        prev = None
    if prev is None:
        return [_res("warn", "漏跑检查", "无法读取线上页面，未检查漏跑")]
    try:
        missed = missed_slots(prev, now)
    except Exception:  # noqa: BLE001
        return [_res("warn", "漏跑检查", "线上页面生成时间格式无法识别，未检查漏跑")]
    if missed:
        return [dict(_res("fail", "漏跑检查", "漏跑或严重延迟：" + "、".join(missed)), missed=missed)]
    return []


def gate(event: str, now: datetime, prev_generated: str | None) -> tuple[bool, str]:
    """定时运行要不要构建：(是否构建, 原因)。推送、手动触发一律构建。"""
    if event != "schedule":
        return True, f"{event} 触发，直接构建"
    now = now.astimezone(SH)
    (mh1, mm1), (mh2, mm2) = MORNING
    if 1 <= now.weekday() <= 5 and now.replace(hour=mh1, minute=mm1, second=0, microsecond=0) <= now \
            <= now.replace(hour=mh2, minute=mm2, second=59, microsecond=0):
        last = now - timedelta(days=1)                      # 前一个工作日（周二至周六的前一天都是工作日）
        (eh, em), _ = WINDOWS[-1]
        evening = last.replace(hour=eh, minute=em, second=0, microsecond=0)
        try:
            prev = datetime.strptime(prev_generated or "", "%Y-%m-%d %H:%M").replace(tzinfo=SH)
        except ValueError:
            return True, "读不到线上页面的生成时间，早上补跑"
        if prev >= evening:
            return False, f"昨晚已构建过（线上 {prev_generated}），早上不补跑"
        return True, f"昨晚 {last:%m-%d} {eh:02d}:{em:02d} 时段没构建，早上补跑"
    if now.weekday() >= 5:
        return False, "周末不跑"
    for (h1, m1), (h2, m2) in WINDOWS:
        start = now.replace(hour=h1, minute=m1, second=0, microsecond=0)
        end = now.replace(hour=h2, minute=m2, second=59, microsecond=0)
        if start <= now <= end:
            try:
                prev = datetime.strptime(prev_generated or "", "%Y-%m-%d %H:%M").replace(tzinfo=SH)
            except ValueError:
                return True, "读不到线上页面的生成时间，照常构建"
            if prev >= start:
                return False, f"本时段已构建过（线上 {prev_generated}）"
            return True, f"落在 {h1:02d}:{m1:02d}–{h2:02d}:{m2:02d} 窗口内，构建"
    return False, f"{now:%H:%M} 不在任何时段窗口内"


def run_gate(url: str, event: str, now: datetime | None = None, fetch=None) -> int:
    """闸门：结论写进 GITHUB_OUTPUT（run=true|false）和 Summary；永远返回 0。"""
    now = now or datetime.now(SH)
    fetch = fetch or _fetch_url
    try:
        prev = _generated_at(fetch(url)) if event == "schedule" else None
    except Exception:  # noqa: BLE001
        prev = None
    try:
        ok, why = gate(event, now, prev if isinstance(prev, str) else None)
    except Exception as e:  # noqa: BLE001
        ok, why = True, f"闸门异常（{type(e).__name__}），照常构建"
    msg = f"{'构建' if ok else '跳过'}：{why}"
    print(msg)
    _append("GITHUB_OUTPUT", f"run={'true' if ok else 'false'}\n")
    _append("GITHUB_STEP_SUMMARY", f"## 定时闸门\n\n- {msg}\n")
    return 0


def _append(env_name: str, text: str) -> None:
    path = os.environ.get(env_name)
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


def _emit(results: list[dict], warnings: list, missed: list, generated_at) -> None:
    md = summary_markdown(results, warnings, missed)
    print(md)
    _append("GITHUB_STEP_SUMMARY", md)
    _append("GITHUB_OUTPUT", f"status={overall(results)}\ngenerated_at={generated_at or ''}\n")


def run_check(html_path: str, live_url: str | None, now: datetime | None = None, fetch=None) -> int:
    """体检；任何异常都只记一项 fail 并照常写输出，永远返回 0（不拦发布）。"""
    fetch = fetch or _fetch_url
    generated_at, results, warnings, missed = "", [], [], []
    try:
        with open(html_path, encoding="utf-8") as f:
            payload = extract_payload(f.read())
        meta = _dict(_dict(payload).get("meta"))
        g = meta.get("generated_at")
        generated_at = g if isinstance(g, str) else ""
        warnings = [str(w) for w in _list(meta.get("warnings"))]
        results = check_payload(payload)
        if live_url:
            results += live_check(live_url, now, fetch)
        missed = [m for r in results for m in r.get("missed", [])]
    except Exception as e:  # noqa: BLE001
        results = results + [_res("fail", "体检脚本", f"体检脚本异常：{type(e).__name__}")]
    try:
        _emit(results, warnings, missed, generated_at)
    except Exception as e:  # noqa: BLE001
        print(f"体检结果写入失败：{type(e).__name__}")
    return 0  # 体检不拦发布


def verify_live(url: str, expect: str, status: str | None, timeout: float = 360, interval: float = 30,
                fetch=None, sleep=time.sleep) -> int:
    """轮询线上页面直到 generated_at 等于期望值；没更新到、或体检 fail 返回 1。"""
    if not expect:
        md = "## 上线核对\n\n- ❌ 构建未给出生成时间\n"
        print(md)
        _append("GITHUB_STEP_SUMMARY", md)
        return 1
    fetch = fetch or (lambda u: _fetch_url(u, timeout=10))
    waited, seen, ok = 0.0, None, False
    while True:
        try:
            seen = _generated_at(fetch(url))
        except Exception:  # noqa: BLE001
            seen = None
        if seen == expect:
            ok = True
            break
        if waited >= timeout:
            break
        sleep(interval)
        waited += interval
    lines = ["## 上线核对", ""]
    lines.append(f"- {'✅' if ok else '❌'} 线上页面生成时间：{seen or '读取失败'}（期望 {expect}）")
    if status:
        lines.append(f"- {ICON.get(status, status)} 构建体检结论：{status}")
    md = "\n".join(lines) + "\n"
    print(md)
    _append("GITHUB_STEP_SUMMARY", md)
    return 0 if ok and status != "fail" else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="构建体检与上线核对")
    ap.add_argument("html", nargs="?", help="构建出的 index.html 路径")
    ap.add_argument("--live-url", help="线上页面地址，用来检查漏跑")
    ap.add_argument("--verify-live", metavar="URL", help="部署后核对线上页面是否已更新")
    ap.add_argument("--expect-generated", default="", help="期望的 meta.generated_at")
    ap.add_argument("--status", help="build 阶段体检结论 ok|warn|fail")
    ap.add_argument("--gate", metavar="URL", help="定时闸门：判断这次定时运行要不要构建")
    ap.add_argument("--event", default="schedule", help="触发事件 github.event_name")
    ap.add_argument("--timeout", type=float, default=360)
    ap.add_argument("--interval", type=float, default=30)
    a = ap.parse_args(argv)
    if a.gate:
        return run_gate(a.gate, a.event)
    if a.verify_live:
        return verify_live(a.verify_live, a.expect_generated, a.status, a.timeout, a.interval)
    if not a.html:
        ap.error("需要 HTML_PATH 或 --verify-live")
    return run_check(a.html, a.live_url)


if __name__ == "__main__":
    sys.exit(main())
