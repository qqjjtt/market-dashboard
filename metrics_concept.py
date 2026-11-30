"""同花顺概念板块：剔除泛概念、热门概念打分与去重（纯函数，不联网）。

概念清单以同花顺为准，每次构建现取；这里只决定哪些算「题材」、哪些最近最热。
"""
from __future__ import annotations

import re

import numpy as np
import pandas as pd

import config

_EXCLUDE_RE = re.compile(config.CONCEPT_EXCLUDE_RE)


def is_theme(name) -> bool:
    """是不是题材类概念：资金通道、持股、业绩预告、次新、地域、同花顺自编指数等一律不算。"""
    n = str(name or "").strip()
    return bool(n) and n not in config.CONCEPT_EXCLUDE and not _EXCLUDE_RE.search(n)


def theme_flow(df: pd.DataFrame | None) -> pd.DataFrame:
    """概念资金流只留题材类概念，并把 name 列改名为 industry（与行业资金流共用排行 / 矩阵函数）。"""
    cols = ["trade_date", "ts_code", "industry", "net_amount", "pct_change", "company_num"]
    if not isinstance(df, pd.DataFrame) or df.empty:
        return pd.DataFrame({c: pd.Series(dtype=object if c in ("trade_date", "ts_code", "industry") else float)
                             for c in cols})
    d = df.rename(columns={"name": "industry"}).copy()
    d["trade_date"] = d["trade_date"].astype(str)
    d["industry"] = d["industry"].astype(str).str.strip()
    d = d[d["industry"].map(is_theme)]
    for c in ("net_amount", "pct_change", "company_num"):
        d[c] = pd.to_numeric(d[c], errors="coerce")
    d = d.drop_duplicates(["trade_date", "industry"], keep="last")
    return d[cols].sort_values(["trade_date", "industry"], kind="stable").reset_index(drop=True)


def hot_concepts(df: pd.DataFrame | None, end: str, cfg: dict) -> list[dict]:
    """题材概念热度排名（按分数降序，rank 从 1 起）。

    取 ≤ end 的最近 recent_days 个交易日：pct_n = 每日涨跌幅复利累计（%），
    flow = 区间净流入合计 ÷ 成分股数（亿元/只，大概念不因成分多而占便宜）；
    score = w_pct × pct_n 名次分位 + w_flow × flow 名次分位。
    end 当日没有数据、成分股数不在 [min_members, max_members]、区间内有缺失的概念不参与。
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return []
    d = df[df["trade_date"].astype(str) <= str(end)]
    dates = sorted(d["trade_date"].astype(str).unique())[-int(cfg["recent_days"]):]
    if not dates or dates[-1] != str(end):
        return []
    win = d[d["trade_date"].astype(str).isin(dates)]
    cand = []
    for name, g in win.groupby("industry"):
        g = g.sort_values("trade_date")
        last = g[g["trade_date"].astype(str) == str(end)]
        if last.empty or len(g) < len(dates) or g[["net_amount", "pct_change"]].isna().any().any():
            continue
        members = last["company_num"].iloc[0]
        if not (pd.notna(members) and cfg["min_members"] <= members <= cfg["max_members"]):
            continue
        net = float(g["net_amount"].sum())
        cand.append(dict(code=str(last["ts_code"].iloc[0]), name=str(name), members=int(members),
                         pct_n=float((np.prod(1 + g["pct_change"].to_numpy(dtype=float) / 100) - 1) * 100),
                         net_n=net, flow=net / float(members)))
    if not cand:
        return []
    f = pd.DataFrame(cand)
    f["score"] = cfg["w_pct"] * f["pct_n"].rank(pct=True) + cfg["w_flow"] * f["flow"].rank(pct=True)
    f = f.sort_values(["score", "code"], ascending=[False, True], kind="stable").reset_index(drop=True)
    f["rank"] = f.index + 1
    return f.to_dict("records")


def overlap(a: set, b: set) -> float:
    """成分重合度 = 交集 ÷ 较小一方的成分数；任一方为空 → 0。"""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def pick_concepts(ranked: list[dict], members: dict[str, set], n: int, max_overlap: float,
                  taken: set[str] = frozenset()) -> list[dict]:
    """按分数依次挑：成分为空、名字已被占用（taken：热力墙已有的行名）、与已选概念成分重合超过 max_overlap 的跳过。"""
    chosen: list[dict] = []
    for r in ranked:
        if len(chosen) >= n:
            break
        codes = members.get(r["code"]) or set()
        if not codes or r["name"] in taken:
            continue
        if any(overlap(codes, members[c["code"]]) > max_overlap for c in chosen):
            continue
        chosen.append(r)
    return chosen
