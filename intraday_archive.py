"""Archive complete A-share intraday charts and stage them for static hosting."""
import json
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from atomic_files import write_bytes
from render import archive_json, compact_json

SH = ZoneInfo("Asia/Shanghai")
CLOSE = "15:00"


def _iso_date(value: str) -> str | None:
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return day.isoformat() if value in (day.isoformat(), day.strftime("%Y%m%d")) else None


def _has_points(series, size: int) -> bool:
    return isinstance(series, list) and len(series) == size


def _complete(intraday: dict, trade_date: str) -> bool:
    meta = intraday.get("meta") or {}
    grid = intraday.get("grid") or []
    size = len(grid)
    if (not grid or grid[-1] != CLOSE or _iso_date(meta.get("trade_date")) != trade_date
            or meta.get("demo") or meta.get("sampled_at") != CLOSE
            or meta.get("points_count") != size or meta.get("total_grid") != size):
        return False

    volume = intraday.get("volume") or {}
    if volume.get("date") or volume.get("today_cum_yi"):
        if (_iso_date(volume.get("date")) != trade_date
                or not _has_points(volume.get("today_cum_yi"), size)):
            return False

    def closed(item, curves):
        return (item.get("has_close_bar") is True and _iso_date(item.get("trade_date")) == trade_date
                and all(_has_points(item.get(key), size) for key in curves))

    sectors = intraday.get("sectors") or []
    if not sectors or not all(closed(s, ("pct_curve", "flow_curve", "amt_curve")) for s in sectors):
        return False
    return all(
        not (leader.get("pct_curve") or leader.get("flow_curve"))
        or closed(leader, ("pct_curve", "flow_curve"))
        for sector in sectors for leader in (sector.get("leaders") or [])
    )


def _atomic_write(path: Path, data: bytes) -> None:
    if path.is_file() and path.read_bytes() == data:
        return
    write_bytes(path, data)


def archive_intraday(payload: dict, directory: str | Path, *, now: datetime) -> Path | None:
    """把一张已完整收盘的分时图存到它自己的交易日下。

    以分时数据自带的交易日为准，不看构建请求的是哪天：CI 定时任务常晚到午夜后或周末才跑，
    东财此时返回的仍是上一交易日的完整分时，照样存；当天 15:00 前、未来日期、演示数据或不完整的图都不存。
    同一交易日已存过的不覆盖。
    """
    now = now.astimezone(SH) if now.tzinfo else now.replace(tzinfo=SH)
    meta = payload.get("meta") or {}
    intraday = payload.get("intraday")
    if meta.get("demo") or not isinstance(intraday, dict):
        return None
    trade_date = _iso_date((intraday.get("meta") or {}).get("trade_date"))
    today = now.date().isoformat()
    if (trade_date is None or trade_date > today or (trade_date == today and now.time() < time(15))
            or not _complete(intraday, trade_date)):
        return None
    path = Path(directory) / "intraday" / f"{trade_date}.json"
    if not path.exists():
        write_bytes(path, compact_json(intraday).encode("utf-8"), overwrite=False)
    return path


def _in_session(now: datetime) -> bool:
    return now.weekday() < 5 and time(9, 15) <= now.time() <= time(15, 5)


def fallback_intraday(intraday, directory: str | Path, *, now: datetime):
    """CI 跑在境外，东财/同花顺/腾讯的分时常取不到（0 个分钟点）。此时换成最近一张已存档的完整分时图，
    免得页面挂一张空图。交易时段内且图是当天的仍保留空图，交给浏览器端实时补行情。"""
    now = now.astimezone(SH) if now.tzinfo else now.replace(tzinfo=SH)
    meta = (intraday.get("meta") or {}) if isinstance(intraday, dict) else {}
    if isinstance(intraday, dict) and meta.get("points_count"):
        return intraday
    if (isinstance(intraday, dict) and _in_session(now)
            and _iso_date(meta.get("trade_date")) == now.date().isoformat()):
        return intraday
    today = now.date().isoformat()
    source = Path(directory) / "intraday"
    for path in sorted(source.glob("*.json"), reverse=True):
        day = _iso_date(path.stem)
        if day != path.stem or day > today:
            continue
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(old, dict) and _complete(old, day):
            old_meta = old.setdefault("meta", {})
            old_meta["archived"] = True
            old_meta["live_diag"] = meta.get("diag")  # 保留本次实时取数为何失败
            old_meta["source"] = f"{old_meta.get('source') or '存档'} · 存档"
            return old
    return intraday


def publish_intraday(directory: str | Path, out_dir: str | Path) -> None:
    """Stage date files and an index that lists the existing archive newest first."""
    source = Path(directory) / "intraday"
    target = Path(out_dir) / "history" / "intraday"
    files = sorted((p for p in source.glob("*.json")
                    if p.is_file() and _iso_date(p.stem) == p.stem), reverse=True)
    if source.resolve() != target.resolve():
        for path in files:
            _atomic_write(target / path.name, path.read_bytes())
    manifest = archive_json({"dates": [p.stem for p in files]}).encode("utf-8")
    _atomic_write(source / "manifest.json", manifest)
    _atomic_write(target / "manifest.json", manifest)


def publish_daily(directory: str | Path, out_dir: str | Path) -> None:
    """把每日存档 directory/YYYY-MM-DD.json 发布到 out_dir/history/，并写最新在前的日期清单，供页面「历史」回看。"""
    source, target = Path(directory), Path(out_dir) / "history"
    files = sorted((p for p in source.glob("*.json") if p.is_file() and _iso_date(p.stem) == p.stem), reverse=True)
    if source.resolve() != target.resolve():
        for path in files:
            _atomic_write(target / path.name, path.read_bytes())
    _atomic_write(target / "manifest.json", archive_json({"dates": [p.stem for p in files]}).encode("utf-8"))
