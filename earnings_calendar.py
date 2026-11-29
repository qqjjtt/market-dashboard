"""财报日历：美股大市值公司财报日程（Nasdaq）+ A 股大市值公司定期报告预约/实际披露日（Tushare disclosure_date）。

存档在 data/earnings_cal.json：每次构建重取「过去 PAST_DAYS 天 ~ 未来 AHEAD_DAYS 天」，
取到的日期整体替换，取不到的日期保留存档里的旧数据；超过 KEEP_DAYS 的旧事件丢掉。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from atomic_files import write_bytes

log = logging.getLogger("earnings_calendar")

PAST_DAYS = 14
AHEAD_DAYS = 45
KEEP_DAYS = 120
US_MIN_CAP = 5e10        # 美元；只列 500 亿美元以上的公司
CN_TOP_N = 100           # A 股按总市值取前 100
NASDAQ_URL = "https://api.nasdaq.com/api/calendar/earnings?date={}"
US_TIME = {"time-pre-market": "盘前", "time-after-hours": "盘后"}
CN_PERIOD = {"0331": "一季报", "0630": "半年报", "0930": "三季报", "1231": "年报"}


def _d(s: str) -> date:
    return datetime.strptime(s, "%Y%m%d").date()


def _money(v) -> float | None:
    try:
        return float(str(v).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _nasdaq_get(url: str) -> dict:
    # Nasdaq 的防护会拦 urllib（403），requests 正常；简短 UA + JSON Accept
    import requests
    r = requests.get(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=15)
    r.raise_for_status()
    return r.json()


def parse_us_rows(day: str, rows: list[dict], min_cap: float = US_MIN_CAP) -> list[dict]:
    out = []
    for r in rows or []:
        cap = _money(r.get("marketCap"))
        if not r.get("symbol") or cap is None or cap < min_cap:
            continue
        out.append({
            "date": day, "region": "us", "code": r["symbol"], "name": r.get("name") or r["symbol"],
            "time": US_TIME.get(r.get("time")), "period": r.get("fiscalQuarterEnding") or None,
            "eps_fore": _money(r.get("epsForecast")), "eps": _money(r.get("eps")),
            "surprise": _money(r.get("surprise")), "cap": round(cap / 1e8),  # 亿美元
        })
    return out


def fetch_us(days: list[str], get=_nasdaq_get, sleep=time.sleep) -> tuple[dict[str, list], list[str]]:
    """逐日取 Nasdaq 财报日程。返回 ({day: events}, 失败的日期)。"""
    got, failed = {}, []
    for i, day in enumerate(days):
        if i:
            sleep(0.3)
        try:
            data = get(NASDAQ_URL.format(f"{day[:4]}-{day[4:6]}-{day[6:]}")) or {}
            got[day] = parse_us_rows(day, ((data.get("data") or {}).get("rows")) or [])
        except Exception as e:  # noqa: BLE001
            log.warning("美股财报日程 %s 取数失败（%s）", day, type(e).__name__)
            failed.append(day)
    return got, failed


def cn_periods(today: date) -> list[str]:
    """可能在窗口内披露的报告期：上年年报、本年一季/半年/三季报、本年年报。"""
    y = today.year
    return [f"{y - 1}1231", f"{y}0331", f"{y}0630", f"{y}0930", f"{y}1231"]


def fetch_cn(pro, trade_date: str, today: date, lo: str, hi: str, names: dict | None = None,
             top_n: int = CN_TOP_N) -> list[dict]:
    mv = pro.daily_basic(trade_date=trade_date, fields="ts_code,total_mv")
    mv = mv.dropna().sort_values("total_mv", ascending=False).head(top_n)
    caps = dict(zip(mv["ts_code"], mv["total_mv"]))  # 万元
    if names is None or not all(c in names for c in caps):
        basic = pro.stock_basic(fields="ts_code,name")
        names = {**dict(zip(basic["ts_code"], basic["name"])), **(names or {})}
    out = []
    for period in cn_periods(today):
        df = pro.disclosure_date(end_date=period)
        if df is None or df.empty:
            continue
        for row in df.itertuples(index=False):
            if row.ts_code not in caps:
                continue
            actual = row.actual_date if isinstance(row.actual_date, str) and row.actual_date else None
            pre = row.pre_date if isinstance(row.pre_date, str) and row.pre_date else None
            day = actual or pre
            if not day or not lo <= day <= hi:
                continue
            out.append({
                "date": day, "region": "cn", "code": row.ts_code, "name": names.get(row.ts_code, row.ts_code),
                "period": f"{period[:4]} {CN_PERIOD[period[4:]]}", "status": "已披露" if actual else "预约",
                "cap": round(caps[row.ts_code] / 1e4),  # 亿元
            })
    return out


def load_store(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return data
    except (OSError, ValueError):
        pass
    return {"events": []}


def save_store(path, store: dict) -> None:
    body = json.dumps(store, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    p = Path(path)
    if p.is_file() and p.read_bytes() == body:
        return
    write_bytes(p, body)


def weekdays(lo: date, hi: date) -> list[str]:
    out, d = [], lo
    while d <= hi:
        if d.weekday() < 5:
            out.append(d.strftime("%Y%m%d"))
        d += timedelta(days=1)
    return out


def merge(store: dict, us: dict[str, list], cn: list[dict] | None, today: date, window: tuple[str, str]) -> dict:
    """美股：取到的日期整体替换；A 股：取到了就整体替换窗口内的 A 股事件。再丢掉 KEEP_DAYS 前的旧事件。"""
    lo, hi = window
    keep_from = (today - timedelta(days=KEEP_DAYS)).strftime("%Y%m%d")

    def stale(e):
        if e.get("region") == "us":
            return e.get("date") in us
        return cn is not None and lo <= e.get("date", "") <= hi

    events = [e for e in store.get("events") or [] if not stale(e)]
    for evs in us.values():
        events.extend(evs)
    events.extend(cn or [])
    events = [e for e in events if e.get("date", "") >= keep_from]
    events.sort(key=lambda e: (e["date"], e["region"], -(e.get("cap") or 0)))
    return {"events": events}


def build(path, *, now: datetime, pro=None, trade_date: str | None = None, names: dict | None = None,
          us_get=_nasdaq_get, sleep=time.sleep) -> dict:
    today = now.date()
    lo, hi = today - timedelta(days=PAST_DAYS), today + timedelta(days=AHEAD_DAYS)
    lo_s, hi_s = lo.strftime("%Y%m%d"), hi.strftime("%Y%m%d")
    store = load_store(path) if path else {"events": []}
    us, failed = fetch_us(weekdays(lo, hi), get=us_get, sleep=sleep)
    cn = None
    if pro is not None and trade_date:
        try:
            cn = fetch_cn(pro, trade_date, today, lo_s, hi_s, names)
        except Exception as e:  # noqa: BLE001
            log.warning("A 股披露日程取数失败（%s）", type(e).__name__)
    new = merge(store, us, cn, today, (lo_s, hi_s))
    if path:
        try:
            save_store(path, new)
        except Exception as e:  # noqa: BLE001
            log.warning("财报日历存档写入失败（%s）", type(e).__name__)
    events = [e for e in new["events"] if lo_s <= e["date"] <= hi_s]
    if us and not failed and cn is not None:
        status = "ok"
    elif us or cn is not None:
        status = "partial"   # 部分日期/市场没取到，用的是存档
    else:
        status = "stale" if events else "failed"
    return {"today": today.strftime("%Y%m%d"), "start": lo_s, "end": hi_s, "events": events, "status": status,
            "us_failed_days": len(failed), "cn_ok": cn is not None}
