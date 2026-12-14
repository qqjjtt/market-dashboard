"""数据健康告警：把构建体检里的问题开成 / 更新 / 关闭一个 GitHub issue（只用标准库）。

CI 里每次构建末尾跑一次（无论成功失败）：
  python alert.py --html site/index.html --job-status success|failure|cancelled [--stage build|verify]
- 有问题：没有打开的告警 issue 就新开一个并 @ 仓库主人；已经有了，问题项变化时追加评论，没变只更新正文（不重复打扰）；
- 全部正常：有打开的告警 issue 就评论「已恢复」并关闭；
- 可选：设置了 SERVERCHAN_KEY（Server酱）时，开新告警和恢复时也推一条到微信。
永远 exit 0，告警本身出错不影响构建。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import healthcheck as hc

LABEL = "data-health"
SITE = os.environ.get("PUBLIC_URL") or "https://qqjjtt.github.io/market-dashboard/"   # 服务器自己提供网页时由 PUBLIC_URL 指定
ICON = {"fail": "❌", "warn": "⚠️", "ok": "✅"}
SIG_RE = re.compile(r"<!-- sig:([0-9a-f]+) -->")


def tushare_problem(path: str | None) -> dict | None:
    """构建中 Tushare 拒绝了本机 IP 时，sources.py 会写下状态文件（环境变量 TUSHARE_STATUS_FILE 指定）。"""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(st, dict) or st.get("reason") != "ip_limit":
        return None
    return hc._res("fail", "Tushare 接口",
                   f"这台构建机的 IP 被拒（{st.get('detail') or 'IP 数超限'}）：这个 token 一段时间内可用的 IP 数已满。"
                   "名额空出来后，下一次定时构建会自动重试；请检查还有哪些地方在用这个 token")


def collect_problems(html_path: str | None, job_status: str, stage: str, live_url: str | None = None,
                     fetch=None, tushare_status: str | None = None) -> list[dict]:
    """本次运行的问题清单（只含 warn / fail）。"""
    problems: list[dict] = []
    payload = None
    if html_path and os.path.isfile(html_path):
        with open(html_path, encoding="utf-8") as f:
            payload = hc.extract_payload(f.read())
    if stage == "verify":
        if job_status == "failure":
            problems.append(hc._res("fail", "上线核对", "线上页面没有更新到本次构建（部署失败或延迟）"))
        return problems
    if (tp := tushare_problem(tushare_status)) is not None:   # 根本原因放最前面
        problems.append(tp)
    if payload is not None:
        problems += [r for r in hc.health_summary(payload)["items"] if r["level"] != "ok"]
    elif job_status == "failure":
        problems.append(hc._res("fail", "页面生成", "这次没有生成页面（测试失败或整体取数失败）"))
    if live_url:   # 线上上一版的生成时间 → 有没有漏跑的定时点
        problems += [r for r in hc.live_check(live_url, fetch=fetch) if r["level"] == "fail"]
    if job_status == "failure" and not any(p["item"] == "页面生成" for p in problems):
        problems.append(hc._res("fail", "构建流程", "构建中有步骤失败，详见运行记录"))
    return problems


def signature(problems: list[dict]) -> str:
    """只看「哪些项、什么级别」，说明里的日期每天会变，不算变化。"""
    key = "\n".join(sorted(f"{p['level']}|{p['item']}" for p in problems))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def _table(problems: list[dict]) -> str:
    rows = ["| 级别 | 项目 | 说明 |", "| --- | --- | --- |"]
    rows += [f"| {ICON.get(p['level'], p['level'])} | {p['item']} | {p['detail']} |" for p in problems]
    return "\n".join(rows)


def issue_title(problems: list[dict]) -> str:
    names = "、".join(dict.fromkeys(p["item"] for p in problems))
    title = f"数据健康告警：{len(problems)} 项（{names}）"
    return title if len(title) <= 90 else title[:88] + "…）"


def issue_body(problems: list[dict], run_url: str, owner: str | None, generated_at: str | None) -> str:
    head = f"@{owner} " if owner else ""
    when = f"（构建 {generated_at}）" if generated_at else ""
    return (f"{head}看板数据体检发现问题{when}：\n\n{_table(problems)}\n\n"
            f"[本次运行]({run_url}) · [线上看板]({SITE})\n\n"
            f"问题全部恢复后，这个 issue 会自动关闭。\n<!-- sig:{signature(problems)} -->\n")


class GitHub:
    WAITS = (5, 15, 30)   # 国内服务器连 GitHub 时快时慢：连接失败、超时、5xx 时按这个间隔重试

    def __init__(self, repo: str, token: str, api: str = "https://api.github.com", urlopen=None, sleep=time.sleep):
        self.repo, self.token, self.api = repo, token, api.rstrip("/")
        self._urlopen, self._sleep = urlopen or urllib.request.urlopen, sleep

    def call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        for attempt in range(len(self.WAITS) + 1):
            req = urllib.request.Request(f"{self.api}/repos/{self.repo}{path}", data=data, method=method, headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "market-dashboard-alert"})
            try:
                with self._urlopen(req, timeout=20) as r:  # noqa: S310
                    raw = r.read()
                return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                if e.code < 500 or attempt == len(self.WAITS):   # 4xx（权限、找不到）重试没用
                    raise
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                if attempt == len(self.WAITS):
                    raise
            self._sleep(self.WAITS[attempt])


def serverchan(key: str, title: str, text: str, post=None) -> None:
    """可选的微信推送（Server酱）。"""
    url = f"https://sctapi.ftqq.com/{urllib.parse.quote(key)}.send"
    data = urllib.parse.urlencode({"title": title[:32], "desp": text}).encode("utf-8")
    if post:
        post(url, data)
        return
    urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=15).read()  # noqa: S310


def sync(gh, problems: list[dict], run_url: str, owner: str | None, generated_at: str | None, notify=None) -> str:
    """按问题清单开 / 更新 / 关 issue，返回做了什么（打日志用）。"""
    open_issues = gh.call("GET", f"/issues?state=open&labels={LABEL}&per_page=10") or []
    open_issues = [i for i in open_issues if "pull_request" not in i]
    current = open_issues[0] if open_issues else None
    if not problems:
        if not current:
            return "全部正常，无告警"
        gh.call("POST", f"/issues/{current['number']}/comments",
                {"body": f"✅ 已恢复：本次构建数据体检全部正常（{generated_at or ''}）。[运行记录]({run_url})"})
        gh.call("PATCH", f"/issues/{current['number']}", {"state": "closed", "state_reason": "completed"})
        if notify:
            notify("看板数据已恢复", f"本次构建数据体检全部正常。{run_url}")
        return f"已恢复，关闭 #{current['number']}"
    body, title = issue_body(problems, run_url, owner, generated_at), issue_title(problems)
    if not current:
        made = gh.call("POST", "/issues", {"title": title, "body": body, "labels": [LABEL]}) or {}
        if notify:
            notify(title, _table(problems) + f"\n\n{run_url}")
        return f"新开告警 #{made.get('number')}"
    m = SIG_RE.search(current.get("body") or "")
    changed = not m or m.group(1) != signature(problems)
    gh.call("PATCH", f"/issues/{current['number']}", {"title": title, "body": body})
    if changed:
        gh.call("POST", f"/issues/{current['number']}/comments",
                {"body": f"{'@' + owner + ' ' if owner else ''}问题有变化：\n\n{_table(problems)}\n\n[运行记录]({run_url})"})
        return f"问题有变化，已评论 #{current['number']}"
    return f"问题未变，只更新 #{current['number']} 正文"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="数据健康告警")
    ap.add_argument("--html", default="site/index.html")
    ap.add_argument("--job-status", default="success")
    ap.add_argument("--stage", default="build", choices=["build", "verify"])
    ap.add_argument("--live-url", help="线上页面地址，用来检查漏跑的定时点")
    ap.add_argument("--tushare-status", default=os.environ.get("TUSHARE_STATUS_FILE"),
                    help="sources.py 写下的 Tushare 状态文件（IP 被拒时才有）")
    a = ap.parse_args(argv)
    try:
        if a.job_status == "cancelled":
            print("运行被取消，不处理告警")
            return 0
        problems = collect_problems(a.html, a.job_status, a.stage, a.live_url, tushare_status=a.tushare_status)
        if a.stage == "verify" and not problems:
            print("上线核对通过，不处理告警（恢复由构建阶段负责）")
            return 0
        repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if not repo or not token:
            print("没有 GITHUB_REPOSITORY / GH_TOKEN，只打印：", json.dumps(problems, ensure_ascii=False))
            return 0
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        # 在自己的服务器上跑时没有 Actions 运行记录，由 ALERT_RUN_URL 指定链接（如 gh-pages 的提交记录）
        run_url = os.environ.get("ALERT_RUN_URL") or f"{server}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"
        generated_at = None
        if a.html and os.path.isfile(a.html):
            with open(a.html, encoding="utf-8") as f:
                generated_at = hc._dict(hc._dict(hc.extract_payload(f.read())).get("meta")).get("generated_at")
        key = os.environ.get("SERVERCHAN_KEY")
        notify = (lambda t, x: serverchan(key, t, x)) if key else None
        print(sync(GitHub(repo, token), problems, run_url, os.environ.get("GITHUB_REPOSITORY_OWNER"),
                   generated_at, notify))
    except Exception as e:  # noqa: BLE001
        print(f"告警处理出错（{type(e).__name__}），不影响构建")
    return 0


if __name__ == "__main__":
    sys.exit(main())
