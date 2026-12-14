"""TushareSource：tushare 数据访问层（节流、重试、单位换算）。

约定：
- 每个方法返回 DataFrame，无数据返回带固定列的空 DataFrame（绝不 0 填充）；
  个别方法按约定返回 None / dict。
- ``trade_date`` 列一律为 str(YYYYMMDD)。
- token 只从环境变量 TUSHARE_TOKEN 读取，不打印、不记录、不落盘。
"""
import json
import logging
import os
import re
import time
import urllib.request
from collections import deque
from datetime import datetime, timedelta

import pandas as pd

import config
import tushare_gate

log = logging.getLogger(__name__)

_RETRY_WAITS = (2, 4, 8)  # 共 4 次尝试，失败后依次等待
_HTTP_RETRY_WAITS = (0.3, 0.8)  # 东财 / 同花顺轻量重试
_HTTP_TIMEOUT = 15
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/124 Safari/537.36")
_EM_TRENDS_URLS = (
    "https://push2his.eastmoney.com/api/qt/stock/trends2/get?secid={secid}&fields1=f1,f2,f3&fields2=f51,f57&ndays=5&iscr=0",
    "https://push2.eastmoney.com/api/qt/stock/trends2/get?secid={secid}&fields1=f1,f2,f3&fields2=f51,f57&ndays=5&iscr=0",
)
_THS_TODAY_URLS = (
    "https://d.10jqka.com.cn/v4/time/hs_{num}/today.js",
    "https://d.10jqka.com.cn/v6/time/hs_{num}/last.js",
)
_NEWS_FMT = "%Y-%m-%d %H:%M:%S"
_NEWS_PAGE_LIMIT = 800  # major_news 单次最多 800 行


def _http_get(url, referer=None, encoding="utf-8", timeout=None):
    """签名须与 intraday_tracker._http_get 一致：分时采集会传 encoding/timeout，
    之前这里不收 timeout，CI 上所有分钟线请求都抛 TypeError，分时页一直空着。"""
    # Yahoo 对完整浏览器 UA（无 cookie）回 429，用简短 UA
    headers = {"User-Agent": "Mozilla/5.0" if "finance.yahoo.com" in url else _UA}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout or _HTTP_TIMEOUT) as r:
        return r.read().decode(encoding, errors="replace")


def _secid(code):
    """510300.SH → 1.510300；159919.SZ → 0.159919。"""
    parts = str(code).split(".")
    num = parts[0]
    ex = parts[1].upper() if len(parts) > 1 else ("SH" if num.startswith(("5", "6")) else "SZ")
    return f"{1 if ex == 'SH' else 0}.{num}"


def fetch_em_minutes(code, start, end, http_get=_http_get, sleep=time.sleep):
    """东方财富近 5 日 1 分钟分时（trends2/get，push2his 主、push2 备）。
    返回列 [trade_time, amount] 升序（amount 单位：元），仅保留 [start, end]（YYYYMMDD）内的数据；
    失败或区间内无数据 → None。"""
    s_dash = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    e_dash = f"{end[:4]}-{end[4:6]}-{end[6:]}"
    secid = _secid(code)
    txt = None
    for i in range(len(_HTTP_RETRY_WAITS) + 1):
        url = _EM_TRENDS_URLS[min(i, len(_EM_TRENDS_URLS) - 1)].format(secid=secid)
        try:
            txt = http_get(url, referer="https://quote.eastmoney.com/")
            if txt:
                break
        except Exception:  # noqa: BLE001
            if i < len(_HTTP_RETRY_WAITS):
                sleep(_HTTP_RETRY_WAITS[i])
    if not txt:
        return None
    try:
        trends = ((json.loads(txt).get("data") or {}).get("trends")) or []
    except Exception:  # noqa: BLE001
        return None
    times, amounts = [], []
    for row in trends:
        parts = str(row).split(",")
        if len(parts) < 2:
            continue
        t = parts[0].strip()
        day = t[:10]
        if not (s_dash <= day <= e_dash):
            continue
        try:
            amt = float(parts[1])
        except ValueError:
            continue
        if len(t) == 16:
            t = f"{t}:00"
        times.append(t)
        amounts.append(amt)
    if not times:
        return None
    df = pd.DataFrame({"trade_time": times, "amount": amounts})
    return df.sort_values("trade_time", kind="stable").reset_index(drop=True)


def fetch_ths_minutes(code, start, end, http_get=_http_get, sleep=time.sleep):
    """同花顺当日 1 分钟分时（v4/today.js 主、v6/last.js 备）。
    返回列 [trade_time, amount] 升序（amount 单位：元），仅当返回日期在 [start, end]（YYYYMMDD）内时有效；
    失败或日期不匹配 → None。"""
    num = str(code).split(".")[0]
    txt = None
    for i in range(len(_HTTP_RETRY_WAITS) + 1):
        url = _THS_TODAY_URLS[min(i, len(_THS_TODAY_URLS) - 1)].format(num=num)
        try:
            txt = http_get(url, referer="https://stockpage.10jqka.com.cn/")
            if txt and "(" in txt and ")" in txt:
                break
        except Exception:  # noqa: BLE001
            if i < len(_HTTP_RETRY_WAITS):
                sleep(_HTTP_RETRY_WAITS[i])
    if not txt or "(" not in txt or ")" not in txt:
        return None
    try:
        payload = json.loads(txt[txt.index("(") + 1:txt.rindex(")")])
        node = payload.get(f"hs_{num}") or next(iter(payload.values()), {})
    except Exception:  # noqa: BLE001
        return None
    date = str(node.get("date") or "")
    raw = str(node.get("data") or "")
    if len(date) != 8 or not (start <= date <= end) or not raw:
        return None
    ds = f"{date[:4]}-{date[4:6]}-{date[6:]}"
    times, amounts = [], []
    for item in raw.split(";"):
        parts = item.split(",")
        if len(parts) < 3:
            continue
        hm = parts[0].strip()
        if len(hm) != 4 or not hm.isdigit():
            continue
        try:
            amt = float(parts[2])
        except ValueError:
            continue
        times.append(f"{ds} {hm[:2]}:{hm[2:]}:00")
        amounts.append(amt)
    if not times:
        return None
    df = pd.DataFrame({"trade_time": times, "amount": amounts})
    return df.sort_values("trade_time", kind="stable").reset_index(drop=True)


class PermissionDenied(Exception):
    """账号没有该接口的访问权限。"""


def _brief(e: Exception, n: int = 60) -> str:
    """异常消息的安全摘要：去掉 token / 密钥样的长串和网址后截断，用来判断失败原因（限流、服务端出错、网络）。"""
    msg = str(e)
    for name in ("TUSHARE_TOKEN", "FRED_API_KEY"):
        secret = os.environ.get(name)
        if secret:
            msg = msg.replace(secret, "***")
    msg = re.sub(r"https?://\S+", "", msg)
    msg = re.sub(r"(?i)([a-z_]*(?:key|token|secret|pass)[a-z_]*)\s*[=:]\s*\S+", r"\1=***", msg)
    # 字母数字混排的长串（token、签名之类）一律遮掉；纯数字（如「500 次」）保留
    msg = re.sub(r"(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{8,}(?![A-Za-z0-9_-])",
                 "***", msg)
    return " ".join(msg.split())[:n]


class SourceError(Exception):
    """接口调用重试后仍失败，或配置缺失。"""


class AuthError(SourceError):
    """token 无效 / 缺失（接口提示含 token）：重试没有意义，立即失败。"""


class RateLimited(SourceError):
    """频率超限且该接口不做重试（见 config.API_MIN_INTERVAL）。"""


class IPLimited(SourceError):
    """Tushare 拒绝了本机 IP：这个 token 一段时间内可用的 IP 数已满（「您的IP数量超限」）。
    名额不会在几秒内空出来，重试和换接口都没用，所以本进程之后的 Tushare 调用一律直接失败。"""


_IP_LIMIT = re.compile(r"IP[^，,。！!]{0,4}超限", re.I)


def _empty(cols):
    return pd.DataFrame({c: pd.Series(dtype="object") for c in cols})


class TushareSource:
    def __init__(self, pro, sleep=time.sleep, clock=time.monotonic,
                 max_calls_per_min=config.MAX_CALLS_PER_MIN, api_min_interval=None, http_get=_http_get, gate=None):
        self.pro = pro
        # 真实运行（真的 sleep）时所有调用都过本机共用的 Tushare 闸门；测试里注入假 sleep/clock 时不过闸门
        self._gate = gate if gate is not None else (tushare_gate.gate() if sleep is time.sleep else None)
        self._min_interval = config.API_MIN_INTERVAL if api_min_interval is None else api_min_interval
        self._last_call = {}  # api -> 上次调用时刻
        self._sleep = sleep
        self._clock = clock
        self._max_calls = max_calls_per_min
        self._times = deque()  # 最近 60 秒内的调用时刻
        self._news_cov = {"status": "failed", "since": None}  # 尚未调用过 major_news
        self._http_get = http_get
        self.ip_blocked = None  # Tushare 拒绝本机 IP 后记下原因摘要，之后不再调用

    @classmethod
    def from_env(cls):
        token = os.environ.get("TUSHARE_TOKEN")
        if not token:
            raise SourceError("环境变量 TUSHARE_TOKEN 未设置")
        import tushare as ts
        return cls(ts.pro_api(token))

    # ------------------------------------------------------------ 核心调用

    def _throttle(self):
        now = self._clock()
        while self._times and now - self._times[0] >= 60:
            self._times.popleft()
        if len(self._times) >= self._max_calls:
            wait = 60 - (now - self._times[0])
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
            self._times.popleft()
        self._times.append(now)

    def _api_gap(self, api):
        """同一接口两次调用的最小间隔（config.API_MIN_INTERVAL），叠加在全局节流之上。"""
        gap = self._min_interval.get(api)
        if gap and api in self._last_call:
            wait = gap - (self._clock() - self._last_call[api])
            if wait > 0:
                self._sleep(wait)
        self._last_call[api] = self._clock()

    def call(self, api, **kw):
        """节流 + 重试。权限错误立即抛 PermissionDenied；其余异常（含频率超限）
        等 2/4/8 秒重试，共 4 次，仍失败抛 SourceError。
        例外：消息含 "token" 的错误（token 不对）立即抛 AuthError（SourceError 子类），不重试；config.API_MIN_INTERVAL 中的接口（stk_mins），以及提示为「次/天」「次/小时」配额的频率超限，
        不重试，直接抛 RateLimited；Tushare 拒绝本机 IP（IP 数超限）抛 IPLimited，之后的调用也不再发出。"""
        if self.ip_blocked:
            raise IPLimited(f"{api}: Tushare 拒绝了本机 IP（{self.ip_blocked}），本次不再调用")
        last = None
        for attempt in range(len(_RETRY_WAITS) + 1):
            self._api_gap(api)
            self._throttle()
            try:
                fn = getattr(self.pro, api)
                df = self._gate.run(lambda: fn(**kw)) if self._gate else fn(**kw)
                return pd.DataFrame() if df is None else df
            except Exception as e:  # noqa: BLE001
                msg = str(e)
                if _IP_LIMIT.search(msg):
                    self._block_ip(api, e)
                    raise IPLimited(f"{api}: Tushare 拒绝了本机 IP（{self.ip_blocked}）") from e
                if "token" in msg.lower():
                    # 「token不对」等：重试无意义，立即失败（不记录消息，避免泄露 token）
                    log.error("%s 调用失败：token 无效或缺失（%s），不重试", api, type(e).__name__)
                    raise AuthError(f"{api}: token 无效或缺失") from e
                # 频率超限的提示里也带「权限」二字，必须先排除
                if "频率超限" not in msg and ("没有接口" in msg or "权限" in msg):
                    log.warning("接口无权限: %s", api)
                    raise PermissionDenied(f"{api}: 无访问权限") from e
                if "频率超限" in msg and (api in self._min_interval or "次/天" in msg or "次/小时" in msg):
                    # 按小时 / 按天的配额，几秒后重试没有意义（major_news 40 次/天、30 次/小时）
                    log.warning("接口频率超限，不重试: %s", api)
                    raise RateLimited(f"{api}: 频率超限") from e
                last = e
                if attempt < len(_RETRY_WAITS):
                    # 消息先去掉 token / 长串 / 网址再记，便于判断是限流、服务端出错还是网络问题
                    log.warning("%s 调用失败（%s：%s），第 %d 次重试", api, type(e).__name__, _brief(e), attempt + 1)
                    self._sleep(_RETRY_WAITS[attempt])
        raise SourceError(f"{api} 调用失败（已重试 {len(_RETRY_WAITS)} 次）: {type(last).__name__}：{_brief(last)}") from last

    def _block_ip(self, api, e):
        """记下 IP 被拒：日志写明原因；设置了 TUSHARE_STATUS_FILE 时写一份状态文件，供 alert.py 在告警里说明。"""
        self.ip_blocked = _brief(e)
        log.error("%s 调用失败：Tushare 拒绝了本机 IP（%s）。这个 token 一段时间内可用的 IP 数已满，"
                  "不再重试，本次也不再调用其他 Tushare 接口", api, self.ip_blocked)
        path = os.environ.get("TUSHARE_STATUS_FILE")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"reason": "ip_limit", "api": api, "detail": self.ip_blocked}, f, ensure_ascii=False)
            except OSError as err:
                log.warning("写 Tushare 状态文件失败（%s）", type(err).__name__)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            # 运行注解：retry.yml 看到它就不换机器重跑（换一台机器就多占一个 IP，只会更糟）
            print("::error title=tushare-ip-limit::Tushare 拒绝了本机 IP（IP 数超限），本次不重跑", flush=True)

    def _fetch(self, api, cols, rename=None, **kw):
        """调用并规整：选列、trade_date 转 str；空表返回带列的空 DataFrame。"""
        df = self.call(api, **kw)
        if rename:
            df = df.rename(columns=rename)
        if df.empty:
            return _empty(cols)
        if not all(c in df.columns for c in cols):
            log.warning("%s 返回缺少预期列 %s，按空数据处理", api, [c for c in cols if c not in df.columns])
            return _empty(cols)
        df = df[cols].copy()
        if "trade_date" in df.columns:
            df["trade_date"] = df["trade_date"].astype(str)
        for key in ("trade_date", "date", "month", "trade_time"):  # tushare 多为倒序，统一升序
            if key in df.columns:
                df = df.sort_values(key, kind="stable")
                break
        return df.reset_index(drop=True)

    # ------------------------------------------------------------ 日历与股票

    def trade_days(self, end, n):
        """≤ end 的最近 n 个开市日（SSE），升序，YYYYMMDD。"""
        end_dt = datetime.strptime(end, "%Y%m%d")
        start = (end_dt - timedelta(days=n * 2 + 20)).strftime("%Y%m%d")
        df = self.call("trade_cal", exchange="SSE", start_date=start, end_date=end, is_open=1)
        if df.empty:
            return []
        days = sorted(df["cal_date"].astype(str))
        return days[-n:]

    def trade_days_between(self, start, end):
        """[start, end] 内的 SSE 开市日，升序，YYYYMMDD；end 可晚于今天（含未来已公布的日历）。"""
        df = self.call("trade_cal", exchange="SSE", start_date=start, end_date=end, is_open=1)
        if df.empty:
            return []
        return sorted(df["cal_date"].astype(str))

    def stock_daily(self, trade_date):
        """全市场日线。amount：亿元（tushare 原值为千元，÷1e5）。"""
        df = self._fetch("daily", ["ts_code", "pct_chg", "amount"], trade_date=trade_date,
                         fields="ts_code,pct_chg,amount")
        if not df.empty:
            df["amount"] = df["amount"] / 1e5
        return df

    def stock_basic(self):
        return self._fetch("stock_basic", ["ts_code", "name", "industry"], list_status="L",
                           fields="ts_code,name,industry")

    def moneyflow(self, trade_date):
        """个股资金流向，保持万元（tushare 原值）。"""
        cols = ["ts_code"] + [f"{d}_{lv}_amount" for lv in ("sm", "md", "lg", "elg") for d in ("buy", "sell")]
        return self._fetch("moneyflow", cols, trade_date=trade_date, fields=",".join(cols))

    def sw_members(self):
        """申万行业成分（最新口径）。无权限返回 None。"""
        cols = ["ts_code", "l1_name", "l2_name", "l3_name"]
        frames, offset, limit = [], 0, 3000
        try:
            while True:
                df = self.call("index_member_all", is_new="Y", limit=limit, offset=offset)
                if df.empty:
                    break
                frames.append(df)
                if len(df) < limit:
                    break
                offset += limit
        except PermissionDenied:
            return None
        if not frames:
            return _empty(cols)
        out = pd.concat(frames, ignore_index=True)
        if not all(c in out.columns for c in cols):
            log.warning("index_member_all 返回缺少预期列，按空数据处理")
            return _empty(cols)
        return out[cols].reset_index(drop=True)

    def _paged(self, api, cols, limit, **kw):
        """limit/offset 翻页取全，选列；返回缺列 / 空表 → 带列的空 DataFrame。"""
        frames, offset = [], 0
        while True:
            df = self.call(api, limit=limit, offset=offset, **kw)
            if df.empty:
                break
            frames.append(df)
            if len(df) < limit:
                break
            offset += limit
        if not frames:
            return _empty(cols)
        out = pd.concat(frames, ignore_index=True)
        if not all(c in out.columns for c in cols):
            log.warning("%s 返回缺少预期列 %s，按空数据处理", api, [c for c in cols if c not in out.columns])
            return _empty(cols)
        out = out[cols].copy()
        if "trade_date" in out.columns:
            out["trade_date"] = out["trade_date"].astype(str)
            out = out.sort_values("trade_date", kind="stable")
        return out.reset_index(drop=True)

    def sw_classify(self):
        """申万行业分类（SW2021）：L1/L2/L3 及父级代码。"""
        cols = ["index_code", "industry_name", "level", "parent_code"]
        return self._fetch("index_classify", cols, src="SW2021")

    def sw_daily_range(self, start, end):
        """申万指数日行情（含 L1/L2/L3 及非行业指数，用 sw_classify 过滤）。amount、float_mv 保持 tushare 原值（万元）。"""
        cols = ["ts_code", "trade_date", "name", "pct_change", "amount", "float_mv"]
        return self._paged("sw_daily", cols, 4000, start_date=start, end_date=end)

    def winner_rate(self, trade_date):
        """筹码胜率（获利盘比例，%），每天 20–21 点才有当天数据。"""
        return self._paged("cyq_perf", ["ts_code", "winner_rate"], 6000, trade_date=trade_date)

    def circ_mv(self, trade_date):
        """流通市值（万元），用于加权。"""
        return self._paged("daily_basic", ["ts_code", "circ_mv"], 6000, trade_date=trade_date,
                           fields="ts_code,circ_mv")

    # ------------------------------------------------------------ ETF / 指数

    def etf_share(self, code, start, end):
        """ETF 份额。share：亿份（fd_share 为万份，÷1e4）。"""
        df = self._fetch("fund_share", ["trade_date", "fd_share"], ts_code=code, start_date=start, end_date=end)
        df = df.rename(columns={"fd_share": "share"})
        if not df.empty:
            df["share"] = df["share"] / 1e4
        return df

    def etf_daily(self, code, start, end):
        """ETF 日线。amount：亿元（原值千元，÷1e5）。"""
        df = self._fetch("fund_daily", ["trade_date", "close", "amount"], ts_code=code,
                         start_date=start, end_date=end)
        if not df.empty:
            df["amount"] = df["amount"] / 1e5
        return df

    def etf_adj(self, code, start, end):
        """ETF 复权因子（fund_adj）；拆分时成倍跳变，分红时小幅上调。"""
        return self._fetch("fund_adj", ["trade_date", "adj_factor"], ts_code=code, start_date=start, end_date=end)

    def etf_names(self, codes):
        df = self.call("fund_basic", market="E")
        if df.empty or "ts_code" not in df.columns or "name" not in df.columns:
            return {}
        want = set(codes)
        return {r.ts_code: r.name for r in df[["ts_code", "name"]].itertuples() if r.ts_code in want}

    def index_daily(self, code, start, end):
        return self._fetch("index_daily", ["trade_date", "close", "pct_chg"], ts_code=code,
                           start_date=start, end_date=end)

    def etf_minutes(self, code, start, end):
        """ETF 1 分钟线（tushare stk_mins），一次调用覆盖 start 09:30:00 至 end 15:00:00（start/end 为 YYYYMMDD，含两端）。
        列 [trade_time, amount]，升序；amount 保持 tushare 原值。
        无权限或频率超限（stk_mins 账号限额 1 次/分钟，且不重试）→ None（频率超限记 WARNING）。"""
        fmt = lambda d: f"{d[:4]}-{d[4:6]}-{d[6:]}"  # noqa: E731
        try:
            return self._fetch("stk_mins", ["trade_time", "amount"], ts_code=code, freq="1min",
                               start_date=f"{fmt(start)} 09:30:00", end_date=f"{fmt(end)} 15:00:00")
        except PermissionDenied:
            return None
        except RateLimited:
            log.warning("etf_minutes(%s) 频率超限，返回 None", code)
            return None

    def em_etf_minutes(self, code, start, end):
        """东方财富近 5 日 1 分钟分时（主源）。返回列 [trade_time, amount] 升序；失败或无数据 → None。"""
        return fetch_em_minutes(code, start, end, http_get=self._http_get, sleep=self._sleep)

    def ths_etf_minutes(self, code, start, end):
        """同花顺当日 1 分钟分时（备用源）。返回列 [trade_time, amount] 升序；失败或无数据 → None。"""
        return fetch_ths_minutes(code, start, end, http_get=self._http_get, sleep=self._sleep)

    def intraday_board(self, trade_date):
        """盘中板块 ETF 与强势股分时强弱看板数据（东财主 / 同花顺备 / 腾讯兜底）。"""
        import intraday_tracker as it
        return it.collect_intraday_payload(http_get=self._http_get)

    # ------------------------------------------------------------ 资金与情绪

    def sector_flow(self, start, end):
        """同花顺行业资金流（moneyflow_ind_ths）。net_amount：亿元（tushare 文档原单位即亿元，
        实测 半导体 -35.26 量级吻合，不换算）；pct_change：%。"""
        return self._fetch("moneyflow_ind_ths", ["trade_date", "industry", "net_amount", "pct_change"],
                           start_date=start, end_date=end)

    def concept_flow(self, start, end):
        """同花顺概念板块资金流（moneyflow_cnt_ths）。net_amount：亿元（与行业资金流同一口径，实测量级吻合）；
        pct_change：%；company_num：成分股数。单次最多 4000 行，调用方按 config.CONCEPT_FLOW['chunk'] 分段取。"""
        df = self._fetch("moneyflow_cnt_ths",
                         ["trade_date", "ts_code", "name", "net_amount", "pct_change", "company_num"],
                         start_date=start, end_date=end)
        if len(df) >= 4000:
            log.warning("moneyflow_cnt_ths %s–%s 返回 %d 行，可能被截断", start, end, len(df))
        return df

    def concept_members(self, ts_code):
        """同花顺概念成分（ths_member）→ 成分股代码集合；剔除已被移出板块的（is_new = N）。"""
        df = self.call("ths_member", ts_code=ts_code, fields="ts_code,con_code,con_name,is_new")
        if df is None or df.empty or "con_code" not in df.columns:
            return set()
        if "is_new" in df.columns:
            df = df[df["is_new"].astype(str).str.upper() != "N"]
        return set(df["con_code"].dropna().astype(str))

    def market_flow(self, start, end):
        """大盘资金流（moneyflow_mkt_dc）。net_amount：亿元（原值元，÷1e8）。"""
        df = self._fetch("moneyflow_mkt_dc", ["trade_date", "net_amount"], start_date=start, end_date=end)
        if not df.empty:
            df["net_amount"] = df["net_amount"] / 1e8
        return df

    def margin(self, start, end):
        """两融余额。balance：亿元（rzrqye 原值元，三个交易所按日求和后 ÷1e8）。
        某日交易所数少于结果中出现过的最大数（如最新一天尚未发布完）→ 丢弃该日并记 WARNING。"""
        df = self._fetch("margin", ["trade_date", "rzrqye"], start_date=start, end_date=end)
        if df.empty:
            return _empty(["trade_date", "balance"])
        g = df.groupby("trade_date")["rzrqye"]
        agg = pd.DataFrame({"total": g.sum(min_count=1), "n": g.count()})
        full = agg["n"].max()
        bad = agg[(agg["n"] < full) | agg["total"].isna()]
        if len(bad):
            log.warning("margin 丢弃交易所数不足 %d 的日期: %s", full, list(bad.index))
        agg = agg.drop(bad.index)
        out = pd.DataFrame({"trade_date": agg.index, "balance": agg["total"].values / 1e8})
        return out.sort_values("trade_date").reset_index(drop=True)

    def index_pb(self, code, start, end):
        """指数市净率（index_dailybasic）：trade_date, pb。10 年约 2433 行，一次调用。"""
        return self._fetch("index_dailybasic", ["trade_date", "pb"], ts_code=code, start_date=start,
                           end_date=end, fields="trade_date,pb")

    def _sum_by_day(self, api, df, keys, need, label):
        """按日求和；某日参与求和的行数少于出现过的最大数 → 丢弃该日并记 WARNING。"""
        g = df.groupby("trade_date")
        agg = g[keys].sum(min_count=1)
        agg["n"] = g[keys].count().min(axis=1)
        full = need if need else agg["n"].max()
        bad = agg[(agg["n"] < full) | agg[keys].isna().any(axis=1)]
        if len(bad):
            log.warning("%s 丢弃%s不足 %d 的日期: %s", api, label, full, list(bad.index))
        return agg.drop(bad.index).drop(columns="n")

    def market_stats(self, start, end):
        """沪深两市流通市值与成交额合计（daily_info）。float_mv、amount：亿元（tushare 原值即亿元，不换算）。
        只保留 SH_MARKET、SZ_MARKET 都在的日期，缺一个 → 丢弃该日并记 WARNING。"""
        cols = ["trade_date", "ts_code", "float_mv", "amount"]
        df = self._paged("daily_info", cols, 4000, ts_code="SH_MARKET,SZ_MARKET", start_date=start,
                         end_date=end, fields="trade_date,ts_code,float_mv,amount")
        out_cols = ["trade_date", "float_mv", "amount"]
        df = df[df["ts_code"].isin(["SH_MARKET", "SZ_MARKET"])].copy() if not df.empty else df
        if df.empty:
            return _empty(out_cols)
        for c in ("float_mv", "amount"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.drop_duplicates(["trade_date", "ts_code"], keep="last")
        agg = self._sum_by_day("daily_info", df, ["float_mv", "amount"], 2, "市场数")
        out = agg.reset_index()[out_cols]
        return out.sort_values("trade_date").reset_index(drop=True)

    def margin_detail(self, start, end):
        """沪深两所融资余额 rzye、融资买入额 rzmre 合计：亿元（原值元 ÷1e8）。北交所无对应市值，剔除。
        某日交易所数不足 2 → 丢弃该日并记 WARNING（最新一天常只发布了一个交易所）。"""
        cols = ["trade_date", "exchange_id", "rzye", "rzmre"]
        out_cols = ["trade_date", "rzye", "rzmre"]
        df = self._paged("margin", cols, 4000, start_date=start, end_date=end,
                         fields="trade_date,exchange_id,rzye,rzmre")
        df = df[df["exchange_id"].isin(["SSE", "SZSE"])].copy() if not df.empty else df
        if df.empty:
            return _empty(out_cols)
        for c in ("rzye", "rzmre"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df = df.drop_duplicates(["trade_date", "exchange_id"], keep="last")
        agg = self._sum_by_day("margin", df, ["rzye", "rzmre"], 2, "交易所数")
        agg = agg / 1e8
        out = agg.reset_index()[out_cols]
        return out.sort_values("trade_date").reset_index(drop=True)

    def limit_counts(self, trade_date):
        """涨跌停家数 {up, down}；空表 → 均为 None。"""
        df = self.call("limit_list_d", trade_date=trade_date)
        if df.empty or "limit" not in df.columns:
            return {"up": None, "down": None}
        return {"up": int((df["limit"] == "U").sum()), "down": int((df["limit"] == "D").sum())}

    def inst_net_buy(self, trade_date):
        """龙虎榜机构专用席位净买入合计，亿元。top_inst 的 buy/sell/net_buy 原值单位为元
        （已与 top_list 同股 l_buy/l_sell 对照核实），÷1e8。同一席位在买入榜/卖出榜
        （side 0/1）或多个上榜原因下会重复出现，按 (ts_code, exalter, buy, sell) 去重。
        top_inst 无数据 → None；有数据但无机构席位 → 0.0（确无机构成交）。"""
        df = self.call("top_inst", trade_date=trade_date)
        if df.empty or not {"ts_code", "exalter", "buy", "sell", "net_buy"} <= set(df.columns):
            return None
        df = df.drop_duplicates(["ts_code", "exalter", "buy", "sell"])
        inst = df[df["exalter"] == "机构专用"]
        return float(inst["net_buy"].sum()) / 1e8

    # ------------------------------------------------------------ 宏观与跨市场

    def shibor(self, start, end):
        """Shibor（%）：隔夜 on、1 周 w1、1 年 y1。"""
        return self._fetch("shibor", ["date", "on", "w1", "y1"], rename={"1w": "w1", "1y": "y1"},
                           start_date=start, end_date=end)

    def repo(self, code, start, end):
        """银行间回购定盘利率（repo_daily）：DR001.IB / DR007.IB / R007.IB 等，rate = 加权利率 weight，
        单位 %。每日 18:30–19 点更新。"""
        return self._fetch("repo_daily", ["trade_date", "rate"], rename={"weight": "rate"},
                           ts_code=code, start_date=start, end_date=end)

    def m2(self, start_m, end_m):
        """货币供应同比（cn_m，%，月度）：m1_yoy、m2_yoy。方法名沿用 m2。"""
        return self._fetch("cn_m", ["month", "m1_yoy", "m2_yoy"], start_m=start_m, end_m=end_m,
                           fields="month,m1_yoy,m2_yoy")

    def social_financing(self, start_m, end_m):
        """社会融资规模存量（sf_month，stk_endval，月度）；同比由调用方按 12 个月前自算。"""
        return self._fetch("sf_month", ["month", "stk_endval"], start_m=start_m, end_m=end_m)

    def eco_cal(self, start, end, country):
        """财经日历（eco_cal）：某国家 [start, end] 的事件；按 (date, time) 升序。"""
        cols = ["date", "time", "country", "event", "value", "pre_value", "fore_value"]
        df = self._fetch("eco_cal", cols, country=country, start_date=start, end_date=end)
        return df.sort_values(["date", "time"], kind="stable").reset_index(drop=True)

    def cn_cpi(self, start_m, end_m):
        """全国居民消费价格指数（cn_cpi，月度）：nt_yoy 全国同比 %。"""
        return self._fetch("cn_cpi", ["month", "nt_yoy"], start_m=start_m, end_m=end_m,
                           fields="month,nt_yoy")

    def cn_ppi(self, start_m, end_m):
        """工业生产者出厂价格指数（cn_ppi，月度）：ppi_yoy 同比 %。"""
        return self._fetch("cn_ppi", ["month", "ppi_yoy"], start_m=start_m, end_m=end_m,
                           fields="month,ppi_yoy")

    def bond_fut_10y(self, start, end):
        return self._fetch("fut_daily", ["trade_date", "close"], ts_code="T.CFX",
                           start_date=start, end_date=end)

    def fut_mapping(self, code, start, end):
        """主力连续合约每日对应的具体合约（fut_mapping）：用于识别换月日。"""
        return self._fetch("fut_mapping", ["trade_date", "mapping_ts_code"], ts_code=code,
                           start_date=start, end_date=end)

    def gold_spot(self, start, end):
        """上海黄金交易所 Au99.99 现货日线（sge_daily），close：元/克。每日 18–19 点更新。"""
        return self._fetch("sge_daily", ["trade_date", "close"], ts_code=config.GOLD_CODE,
                           start_date=start, end_date=end)

    def crude_fut(self, start, end):
        """上海国际能源交易中心原油主力（fut_daily），close：元/桶。每个交易日 17–18 点更新。"""
        return self._fetch("fut_daily", ["trade_date", "close"], ts_code=config.OIL_CODE,
                           start_date=start, end_date=end)

    def fx(self, code, start, end):
        """外汇/商品（UKOIL、USDOLLAR、FED30D）。close = bid_close。
        tushare 的最新一根常是刚开盘、尚未收完的残缺日线（实测 UKOIL 20261105 仅 3 笔 tick，
        开高低收几乎相同）。最新一根的 tick_qty 低于其前 3 根中位数的 config.FX_MIN_TICK_RATIO 倍时丢弃并记
        WARNING，取前一根。只看最新一根、只和紧邻的前几根比：USDOLLAR 的 tick_qty 在 10/30 前后整体
        降了一个数量级，拿整个窗口的中位数比会把正常日线误判成残缺。"""
        cols = ["trade_date", "close"]
        df = self.call("fx_daily", ts_code=code, start_date=start, end_date=end)
        if df.empty:
            return _empty(cols)
        df = df.rename(columns={"bid_close": "close"})
        if not all(c in df.columns for c in cols):
            log.warning("fx_daily 返回缺少预期列 %s，按空数据处理", [c for c in cols if c not in df.columns])
            return _empty(cols)
        df = df.copy()
        df["trade_date"] = df["trade_date"].astype(str)
        df = df.sort_values("trade_date", kind="stable")
        if "tick_qty" in df.columns and len(df) >= 2:
            tq = pd.to_numeric(df["tick_qty"], errors="coerce")
            ref = tq.iloc[-4:-1].median()
            if pd.notna(tq.iloc[-1]) and pd.notna(ref) and tq.iloc[-1] < ref * config.FX_MIN_TICK_RATIO:
                log.warning("fx_daily %s 最新日线 %s 不完整（尚未收完，tick_qty=%s，前几根中位数 %.0f），已丢弃，取前一根",
                            code, df["trade_date"].iloc[-1], int(tq.iloc[-1]), ref)
                df = df.iloc[:-1]
        return df[cols].reset_index(drop=True)

    def global_index(self, start, end):
        return self._fetch("index_global", ["ts_code", "trade_date", "close", "pct_chg"],
                           start_date=start, end_date=end)

    def us_yields(self, start, end):
        return self._fetch("us_tycr", ["date", "y2", "y10"], start_date=start, end_date=end)

    # ------------------------------------------------------------ 快讯

    def major_news(self, start_dt, end_dt, max_calls=None):
        """重大新闻（pub_time 倒序、单次最多 800 行，保留的是窗口内最新的 800 行）。
        从 end_dt 起向前翻页：每页取 [start_dt, 当前终点]，满 800 行就把终点挪到该页最早一条的时间继续，
        不足 800 行即窗口取完；按 title 去重、pub_time 升序返回。
        账号限额 major_news 40 次/天、30 次/小时，所以调用数以 max_calls（缺省 config.NEWS_MAX_CALLS）封顶：
        用完预算、撞到配额或某页重试后仍失败（SourceError），就返回已取到的（最新的）部分并记 WARNING，不抛异常。"""
        cols = ["pub_time", "src", "title", "url"]
        max_calls = config.NEWS_MAX_CALLS if max_calls is None else max_calls
        s, e = datetime.strptime(start_dt, _NEWS_FMT), datetime.strptime(end_dt, _NEWS_FMT)
        self._news_cov = {"status": "failed", "since": None}
        frames, calls, cur, complete = [], 0, e, False
        while calls < max_calls:
            try:
                df = self.call("major_news", start_date=s.strftime(_NEWS_FMT), end_date=cur.strftime(_NEWS_FMT),
                               fields="title,pub_time,src,url")
            except RateLimited:
                log.warning("major_news 接口配额用尽（账号 40 次/天、30 次/小时），新闻%s",
                            f"仅覆盖 {cur.strftime(_NEWS_FMT)} 之后" if frames else "留空")
                return self._news_result(frames, cols, cur)
            except SourceError as err:  # 重试后仍失败：保留已取到的页，不让后面的页拖垮前面的
                log.warning("major_news 取数失败（%s），新闻%s", type(err.__cause__ or err).__name__,
                            f"仅覆盖 {cur.strftime(_NEWS_FMT)} 之后" if frames else "留空")
                return self._news_result(frames, cols, cur)
            calls += 1
            if df.empty:
                complete = True
                break
            if not all(c in df.columns for c in cols):
                log.warning("major_news 返回缺少预期列，按空数据处理")
                complete = True
                break
            frames.append(df[cols])
            if len(df) < _NEWS_PAGE_LIMIT:
                complete = True
                break
            oldest = datetime.strptime(str(df["pub_time"].min()), _NEWS_FMT)
            cur = oldest if oldest < cur else cur - timedelta(seconds=1)
            if cur <= s:
                complete = True
                break
        if not complete:
            log.warning("major_news 已用满本次 %d 次调用预算，新闻仅覆盖 %s 之后", max_calls, cur.strftime(_NEWS_FMT))
            return self._news_result(frames, cols, cur)
        self._news_cov = {"status": "ok", "since": None}
        return self._news_result(frames, cols)

    def last_news_coverage(self):
        """最近一次 major_news 的覆盖情况：{status: "ok"|"partial"|"failed", since: "YYYY-MM-DD HH:MM:SS"|None}。
        ok = 窗口取完（含确无新闻）；partial = 只取到 since 之后的部分（配额 / 预算 / 某页失败）；
        failed = 一条都没取到（配额或错误）。"""
        return dict(self._news_cov)

    def _news_result(self, frames, cols, since=None):
        """since 非 None 表示窗口没取完：有数据 → partial，无数据 → failed。"""
        if since is not None:
            self._news_cov = ({"status": "partial", "since": since.strftime(_NEWS_FMT)} if frames
                              else {"status": "failed", "since": None})
        if not frames:
            return _empty(cols)
        out = pd.concat(frames, ignore_index=True).drop_duplicates("title")
        return out.sort_values("pub_time").reset_index(drop=True)
