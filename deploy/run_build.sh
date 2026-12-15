#!/usr/bin/env bash
# 服务器上的定时构建（由 systemd 定时器 market-dashboard-build.timer 调用，也可以手动跑）：
#   同步代码 → 测试 → 保存已收盘行情 → 生成页面 → 体检 → 存档提交到 main → 发布到 gh-pages → 上线核对 → 告警
# 和原来 GitHub Actions 的 build.yml 逐步对应；区别是始终在这台服务器上跑，Tushare 只占一个固定 IP。
#
# 需要的环境变量（/etc/market-dashboard.env，见 deploy/setup.sh）：
#   TUSHARE_TOKEN、FRED_API_KEY、GH_TOKEN（推送数据和 gh-pages、开告警 issue）、GITHUB_REPOSITORY、GITHUB_REPOSITORY_OWNER
#   可选：SERVERCHAN_KEY、SITE_URL、ALERT_RUN_URL、PUBLIC_URL
#   WEB_DIR：设了就发布到本机网页目录（nginx，见 deploy/setup_web.sh），这时 GitHub 推送失败不影响页面更新
#   PUBLISH_GH_PAGES=0：不再推 gh-pages
# 演练：DRY_RUN=1 用演示数据构建，不调 Tushare、不做上线核对（推送照常，请把 origin 指到测试仓库）
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1
REPO_DIR=$(pwd)
PY="$REPO_DIR/.venv/bin/python"
SITE_URL=${SITE_URL:-https://qqjjtt.github.io/market-dashboard/}
DRY_RUN=${DRY_RUN:-0}
export TZ=Asia/Shanghai
export GIT_ASKPASS="$REPO_DIR/deploy/git-askpass.sh"
export GIT_TERMINAL_PROMPT=0
. "$REPO_DIR/deploy/lib.sh"   # retry、pull_rebase、push_main；git / pip 的超时

# 同一时刻只跑一个构建（上一次没跑完，这次直接跳过）
exec 9>"$REPO_DIR/.venv/.build.lock"
if ! flock -n 9; then
    echo "上一次构建还没结束，这次跳过"
    exit 0
fi

WORK=$(mktemp -d)
export TUSHARE_STATUS_FILE="$WORK/tushare-status.json"   # Tushare 拒绝 IP 时 sources.py 写这里，告警据此写明原因
export GITHUB_OUTPUT="$WORK/output.txt"                    # healthcheck.py 把 status / generated_at 写到这里
: > "$GITHUB_OUTPUT"

job_status=failure
build_status=""
generated_at=""

step() { echo; echo "== $(date '+%F %T') $*"; }
out_value() { grep "^$1=" "$GITHUB_OUTPUT" | tail -1 | cut -d= -f2-; }

finish() {
    step "数据健康告警（job-status=$job_status）"
    "$PY" alert.py --html site/index.html --job-status "$job_status" --live-url "$SITE_URL" || true
    rm -rf "$WORK"
    echo "== $(date '+%F %T') 结束：$job_status"
}
trap finish EXIT

# 有本机网页时，GitHub 连不上不算失败：提交留在本地，下一次构建会一起推上去
push_failed() {
    if [ -n "${WEB_DIR:-}" ]; then echo "推送 GitHub 失败，存档已提交在本机，下次构建再推"; return 0; fi
    exit 1
}

# 数据存档提交到 main：先 rebase 上远端（本机外也可能有人推代码），再推送；网络失败时重试
commit_push() {
    local msg=$1
    if git diff --cached --quiet; then echo "存档无变化"; return 0; fi
    git commit -q -m "$msg" || return 1
    retry push_main
}

step "同步代码"
git checkout -q main || exit 1
# 上一次失败时可能留下没提交的数据改动，不清掉的话 pull 会一直失败。和 Actions 每次从干净目录开始一样丢掉它们；
# 已提交但没推送成功的保留，下面存档时一起推。其他没进仓库的缓存（如涨停地图的 data/limit_cache）留着，少调 Tushare
git reset -q --hard HEAD
git clean -fdq -- history db
retry pull_rebase || { echo "同步代码失败"; exit 1; }
git log --oneline -1

step "安装依赖（requirements.txt 变了才装）"
req_hash=$(sha256sum requirements.txt | cut -d' ' -f1)
if [ "$(cat .venv/.req-hash 2>/dev/null)" != "$req_hash" ]; then
    retry .venv/bin/pip install -q -r requirements.txt || exit 1   # 国内服务器由 PIP_INDEX_URL 走镜像
    echo "$req_hash" > .venv/.req-hash
fi

if [ "${SKIP_TESTS:-0}" != 1 ]; then
    step "测试"
    "$PY" -m pytest -q -p no:cacheprovider || exit 1
fi

if [ "$DRY_RUN" != 1 ]; then
    step "持久保存已收盘的行情"
    "$PY" market_archive.py --snapshot-dir history || exit 1
    git add db/bars/tushare
    commit_push "data: 补齐已收盘的行情存档" || push_failed
fi

step "生成页面（Tushare 限速见 TUSHARE_MAX_PER_MIN）"
rm -rf site
if [ "$DRY_RUN" = 1 ]; then
    "$PY" build.py --demo --out site/index.html || exit 1
else
    "$PY" build.py --out site/index.html --archive history --strict-archive || exit 1
fi

step "校验本次构建"
"$PY" healthcheck.py site/index.html
build_status=$(out_value status)
generated_at=$(out_value generated_at)
echo "体检结论：${build_status:-无} · 生成时间：${generated_at:-无}"
if [ "$build_status" != ok ] && [ "$build_status" != warn ]; then
    echo "核心数据不全，不发布"
    exit 1
fi

if [ "$DRY_RUN" != 1 ]; then
    step "核对行情和页面日期"
    "$PY" market_archive.py --snapshot-dir history --check-page site/index.html || exit 1
fi

step "检查线上更新时段"
: > "$GITHUB_OUTPUT"
"$PY" healthcheck.py site/index.html --live-url "$SITE_URL"
live_status=$(out_value status)

if [ "$DRY_RUN" != 1 ]; then
    step "存档并核对写入成功"
    git add history
    for p in data/eco_cal.json db; do if [ -e "$p" ]; then git add "$p"; fi; done
    names=$(git diff --cached --name-only | xargs -n1 basename 2>/dev/null | sed 's/\.json$//' | paste -sd ' ' -)
    commit_push "data: 存档 $names" || push_failed
fi

if [ -n "${WEB_DIR:-}" ]; then
    step "发布到本机网页"
    bash deploy/publish_local.sh site || exit 1
fi
if [ "${PUBLISH_GH_PAGES:-1}" != 0 ]; then
    step "发布到 gh-pages"
    bash deploy/publish_pages.sh site || push_failed
fi
job_status=success

if [ "$DRY_RUN" != 1 ]; then
    step "上线核对"
    if ! "$PY" healthcheck.py --verify-live "$SITE_URL" --expect-generated "$generated_at" --status "$live_status"; then
        if [ "$live_status" != fail ]; then   # 体检本身 fail 时上面的告警已经报过
            "$PY" alert.py --stage verify --job-status failure --html none || true
        fi
        exit 1
    fi
fi
exit 0
