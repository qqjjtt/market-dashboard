"""按交易日补齐 TuShare 不复权日线。成交量为手，成交额为千元。"""
import argparse
import gzip
import sys
import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from healthcheck import extract_payload
from atomic_files import write_bytes, write_text
from sources import IPLimited, SourceError, TushareSource


class ArchiveSource(TushareSource):
    def daily_bars(self, trade_date):
        fields = "trade_date,ts_code,open,high,low,close,vol,amount"
        return self._paged("daily", fields.split(","), 3000, trade_date=trade_date, fields=fields)

    def daily_bar_universe(self, trade_date):
        fields = "trade_date,ts_code"
        return self._paged("daily_basic", fields.split(","), 3000, trade_date=trade_date, fields=fields)


def fetch_day(source, day):
    bars = source.daily_bars(day)
    if bars.empty or not bars.trade_date.astype(str).eq(day).all():
        raise ValueError(f"{day} 日线为空或交易日错误")
    bars = bars.copy()
    if bars.ts_code.isna().any() or bars.ts_code.duplicated().any():
        raise ValueError(f"{day} 证券代码缺失或重复")
    prices = bars[["open", "high", "low", "close"]]
    if (not np.isfinite(bars.iloc[:, 2:].to_numpy(dtype=float)).all()
            or (prices <= 0).any().any() or (bars[["vol", "amount"]] < 0).any().any()
            or not prices.max(axis=1).eq(bars.high).all()
            or not prices.min(axis=1).eq(bars.low).all()):
        raise ValueError(f"{day} 行情数值无效")
    basic = source.daily_bar_universe(day)
    if basic.empty or not basic.trade_date.astype(str).eq(day).all():
        raise ValueError(f"{day} 缺少同日覆盖率基准")
    expected = set(basic.ts_code)
    if len(expected.intersection(bars.ts_code)) < len(expected) * .98:
        raise ValueError(f"{day} 日线覆盖不足 98%")
    return bars.rename(columns={"vol": "volume_lots", "amount": "amount_thousand_cny"}).sort_values("ts_code")


def archive_range(source, root, start, end):
    days = source.trade_days_between(start, end)
    if not days:
        raise ValueError("区间内未取得交易日")
    root.mkdir(parents=True, exist_ok=True)
    for day in days:
        path = root / f"{day}.csv.gz"
        if path.is_file():
            continue
        bars = fetch_day(source, day)
        data = gzip.compress(bars.to_csv(index=False).encode(), mtime=0)
        write_bytes(path, data, overwrite=False)
        print(f"{day} {len(bars)} 条日线")
    return days


if __name__ == "__main__":
    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    cutoff = now.date() - timedelta(days=int(now.hour < 18))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", default=cutoff.strftime("%Y%m%d"))
    parser.add_argument("--start", help="默认从已有最早日线开始检查缺档，首次回查 10 个自然日")
    parser.add_argument("--snapshot-dir", type=Path, help="逐日核对看板快照并生成存档清单")
    parser.add_argument("--check-page", type=Path, help="部署前核对页面交易日")
    parser.add_argument("--dir", type=Path, default=Path("db/bars/tushare"))
    args = parser.parse_args()
    end = datetime.strptime(args.end, "%Y%m%d").date()
    existing = sorted(args.dir.glob("[0-9]" * 8 + ".csv.gz"))
    first = args.start or (existing[0].name[:8] if existing else None)
    start = datetime.strptime(first, "%Y%m%d").date() if first else end - timedelta(days=9)
    if not start <= end <= cutoff:
        parser.error("日期范围无效或尚未收盘")
    try:
        days = archive_range(ArchiveSource.from_env(), args.dir, start.strftime("%Y%m%d"), args.end)
    except IPLimited as e:
        # sources.py 已打印原因和 tushare-ip-limit 注解；这里只给一句话，不甩 Traceback
        sys.exit(f"行情存档中止：{e}。名额空出来后下一次定时构建会再试")
    except SourceError as e:
        sys.exit(f"行情存档中止：{e}")
    if args.snapshot_dir:
        manifest = args.dir / "coverage.json"
        records = {row["trade_date"]: row for row in json.loads(manifest.read_text())} if manifest.exists() else {}
        for day in days:
            bars_path = args.dir / f"{day}.csv.gz"
            digest = hashlib.sha256(bars_path.read_bytes()).hexdigest()
            previous = records.get(day, {})
            if previous.get("sha256") and previous["sha256"] != digest:
                raise ValueError(f"{day} 已归档日线校验和不一致")
            stamp = previous.get("archived_at") or datetime.fromtimestamp(
                bars_path.stat().st_mtime, ZoneInfo("Asia/Shanghai")).isoformat()
            snapshot = args.snapshot_dir / f"{day[:4]}-{day[4:6]}-{day[6:]}.json"
            records[day] = {"trade_date": day, "bars": "archived", "source": "tushare.daily",
                            "adjustment": "none", "archived_at": stamp, "sha256": digest,
                            "snapshot": "archived" if snapshot.is_file() else "missing"}
        write_text(manifest, json.dumps([records[key] for key in sorted(records)], indent=2) + "\n")
    if args.check_page:
        payload = extract_payload(args.check_page.read_text(encoding="utf-8")) or {}
        actual = payload.get("meta", {}).get("trade_date")
        allowed = {days[-1]}
        if now.hour < 18:
            allowed.add(now.strftime("%Y%m%d"))
        if actual not in allowed:
            raise SystemExit(f"页面交易日 {actual} 与归档交易日 {days[-1]} 不匹配")
        benchmark = args.dir / f"{days[-1]}.csv.gz"
        expected = len(pd.read_csv(benchmark, usecols=["ts_code"]))
        count = payload["meta"].get("daily_stock_count", 0)
        if count < expected * .98:
            raise SystemExit(f"页面日线覆盖不足，实际 {count}，归档基准 {expected}")
