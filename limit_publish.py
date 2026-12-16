"""把涨停地图接进盘后构建：生成 site/limit.html，并把轮动记录、逐日涨停股和逐日页面数据存进 history/limit/。

CI 上没有本机的 data/limit_cache，所以构建前先用仓库里的存档补齐缓存（轮动记录、逐日涨停股），
构建后再把新定稿的部分写回存档；总图的「涨停地图」标签用 iframe 打开发布出去的 limit.html。
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import limit_tracker as lt
from atomic_files import write_text
from render import archive_json, compact_json, to_json

log = logging.getLogger(__name__)

TEMPLATE = Path(__file__).resolve().parent / "limit_template.html"
PLACEHOLDER = "/*__LIMIT_DATA__*/null"
SNAPSHOT_FLAG = "/*__LIMIT_SNAPSHOT__*/false"
SUBDIR = "limit"
DAYS_DIR = "days"
PAGE = "limit.html"
STOCK_KEYS = ("ts_code", "name", "limit", "limit_times", "stat_label", "is_trend", "sw_l1", "sw_l2", "sw_l3",
              "primary_concept", "concepts", "pct_chg", "first_time", "last_time", "open_times",
              "fd_yi", "amount_yi", "turnover")
META_KEYS = ("trade_date", "trade_date_fmt", "latest_available_date", "generated_at", "lookback_days",
             "source_scope", "coverage")
PROMO_KEYS = ("overall_promo_rate", "promoted_count", "prev_count")


def _iso(day: str) -> str:
    return f"{day[:4]}-{day[4:6]}-{day[6:]}"


def day_record(payload: dict) -> dict:
    """页面回放某一天所需的最小数据：去掉页面不用的矩阵、天梯等大块；个股只留页面用到的字段，按列存（cols + rows），页面载入时还原。"""
    history = payload.get("history") or {}
    return {
        "meta": {k: payload["meta"].get(k) for k in META_KEYS},
        "overview": payload.get("overview") or {},
        "promotion": {k: (payload.get("promotion") or {}).get(k) for k in PROMO_KEYS},
        "history": {"daily": [{"available": x.get("available")} for x in history.get("daily", [])]},
        "stocks": {k: {"cols": list(STOCK_KEYS),
                       "rows": [[s.get(f) for f in STOCK_KEYS] for s in (payload.get("stocks") or {}).get(k, [])]}
                   for k in ("up", "zha", "down")},
    }


def page_payload(payload: dict) -> dict:
    """嵌进 limit.html 的数据：当天的回放数据，加上全程的轮动记录、板块走势和近 20 日上板统计。"""
    return {**day_record(payload), "rotation_log": payload.get("rotation_log") or [], "trend": payload.get("trend") or {},
            "board_stats": payload.get("board_stats") or {}}


def seed_cache(archive: Path, cache: Path) -> None:
    """用仓库存档补齐本机缓存：缺的逐日涨停股直接拷入，轮动记录按日期合并（缓存里已有的日子不覆盖）。"""
    src = archive / SUBDIR
    if not src.is_dir():
        return
    cache.mkdir(parents=True, exist_ok=True)
    stocks = src / lt.SNAPSHOT_DIR
    if stocks.is_dir():
        (cache / lt.SNAPSHOT_DIR).mkdir(exist_ok=True)
        for p in stocks.glob("*.csv"):
            dst = cache / lt.SNAPSHOT_DIR / p.name
            if not dst.exists():
                shutil.copyfile(p, dst)
    saved = _read_log(src / lt.ROTATION_LOG)
    if saved:
        mine = _read_log(cache / lt.ROTATION_LOG)
        merged = {**saved, **mine}
        if merged != mine:
            write_text(cache / lt.ROTATION_LOG, json.dumps({"days": [merged[d] for d in sorted(merged)]}, ensure_ascii=False))


def _read_log(path: Path) -> dict:
    try:
        days = json.loads(path.read_text(encoding="utf-8")).get("days", [])
    except (OSError, ValueError, AttributeError):
        return {}
    return {r["date"]: r for r in days if isinstance(r, dict) and r.get("v") == lt.ROTATION_VERSION and r.get("date")}


def persist_cache(cache: Path, archive: Path) -> None:
    """把缓存里已定稿的轮动记录和逐日涨停股写回存档（只写有变化的文件）。"""
    dst = archive / SUBDIR
    stocks = cache / lt.SNAPSHOT_DIR
    if stocks.is_dir():
        (dst / lt.SNAPSHOT_DIR).mkdir(parents=True, exist_ok=True)
        for p in stocks.glob("*.csv"):
            out = dst / lt.SNAPSHOT_DIR / p.name
            data = p.read_bytes()
            if not out.exists() or out.read_bytes() != data:
                out.write_bytes(data)
    records = _read_log(cache / lt.ROTATION_LOG)
    if records:
        dst.mkdir(parents=True, exist_ok=True)
        text = json.dumps({"days": [records[d] for d in sorted(records)]}, ensure_ascii=False, indent=0) + "\n"
        out = dst / lt.ROTATION_LOG
        if not out.exists() or out.read_text(encoding="utf-8") != text:
            write_text(out, text)


def archive_day(payload: dict, archive: Path) -> Path | None:
    """当天数据已定稿（轮动记录里没有标「未定稿」）才存逐日回放数据，同一天覆盖。"""
    day = payload["meta"]["trade_date"]
    rec = next((r for r in payload.get("rotation_log") or [] if r.get("date") == day), None)
    if not payload.get("overview", {}).get("available") or rec is None or rec.get("provisional"):
        return None
    path = archive / SUBDIR / DAYS_DIR / f"{_iso(day)}.json"
    write_text(path, compact_json(day_record(payload)))
    return path


def publish(archive: Path | None, out_dir: Path, payload: dict) -> Path:
    """写 out_dir/limit.html（离线快照模式），并把逐日回放数据和日期清单发布到 out_dir/limit/days/。"""
    tpl = TEMPLATE.read_text(encoding="utf-8")
    if tpl.count(PLACEHOLDER) != 1 or tpl.count(SNAPSHOT_FLAG) != 1:
        raise ValueError("涨停地图模板缺少唯一的数据占位符")
    html = tpl.replace(SNAPSHOT_FLAG, "true", 1).replace(PLACEHOLDER, to_json(page_payload(payload)), 1)
    page = out_dir / PAGE
    write_text(page, html)
    target = out_dir / SUBDIR / DAYS_DIR
    dates = []
    if archive is not None:
        src = archive / SUBDIR / DAYS_DIR
        for p in sorted(src.glob("*.json")) if src.is_dir() else []:
            target.mkdir(parents=True, exist_ok=True)
            if src.resolve() != target.resolve():
                shutil.copyfile(p, target / p.name)
            dates.append(p.stem)
    target.mkdir(parents=True, exist_ok=True)
    write_text(target / "manifest.json", archive_json({"dates": sorted(dates, reverse=True)}))
    return page


def build(trade_date: str, out_dir: str | Path, archive: str | Path | None, *, store: lt.LimitDataStore | None = None) -> Path:
    """盘后构建入口：补齐缓存 → 算当天涨停地图 → 写回存档 → 发布页面。失败时抛异常，由调用方降级。"""
    store = store or lt.LimitDataStore()
    arch = Path(archive) if archive else None
    if arch is not None:
        seed_cache(arch, store.cache_dir)
    payload = lt.build_dashboard_payload(store, target_date=trade_date)
    if arch is not None:
        persist_cache(store.cache_dir, arch)
        saved = archive_day(payload, arch)
        if saved:
            log.info("已存档涨停地图 %s", saved)
    return publish(arch, Path(out_dir), payload)
