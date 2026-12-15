#!/usr/bin/env bash
# 在服务器上安装定时构建（Ubuntu 22.04 / 24.04，用有 sudo 权限的普通用户运行）：
#   git clone https://github.com/qqjjtt/market-dashboard.git ~/market-dashboard
#   cd ~/market-dashboard && bash deploy/setup.sh
# 腾讯云、阿里云等国内服务器：PyPI 慢或连不上时自动换成本厂商的 pip 镜像（也可以自己指定 PIP_INDEX_URL=… bash deploy/setup.sh），
# 选中的镜像写进密钥文件，以后定时构建更新依赖时也走它；访问 GitHub 的操作都带重试（见 deploy/lib.sh）。
# 可以重复运行：已有的密钥文件不会覆盖，依赖和定时器会按最新代码重装。
set -euo pipefail

cd "$(dirname "$0")/.."
DIR=$(pwd)
RUN_USER=$(id -un)
ENV_FILE=/etc/market-dashboard.env
REPO=$(git remote get-url origin | sed -E 's#^(https://github.com/|git@github.com:)##; s#\.git$##')
OWNER=${REPO%%/*}
SITE_URL="https://$OWNER.github.io/${REPO#*/}/"

say() { echo; echo "== $*"; }
. deploy/lib.sh   # retry；git / pip 的超时

# pip 用哪个源：PyPI 3 秒内能连上就直接用，否则按所在云厂商选镜像（不认识的厂商用阿里云镜像）
pick_pip_index() {
    local t
    t=$(curl -fsS -o /dev/null -m 8 -w '%{time_total}' https://pypi.org/simple/pip/ 2>/dev/null) || t=99
    if awk "BEGIN{exit !($t < 3)}"; then return 0; fi
    if curl -fsS -m 2 -o /dev/null http://metadata.tencentyun.com/latest/meta-data/ 2>/dev/null; then
        echo "https://mirrors.cloud.tencent.com/pypi/simple/"
    else
        echo "https://mirrors.aliyun.com/pypi/simple/"
    fi
}

say "系统依赖与时区"
command -v apt-get >/dev/null || { echo "这个脚本只支持 Ubuntu / Debian" >&2; exit 1; }
# Ubuntu 的 needrestart 在 apt 装完软件后会重启「用了旧库」的服务，正在跑的构建会被打断：把它排除掉
if [ -d /etc/needrestart/conf.d ]; then
    echo '$nrconf{override_rc}{qr(^market-dashboard)} = 0;' | sudo tee /etc/needrestart/conf.d/market-dashboard.conf >/dev/null
fi
sudo apt-get -o DPkg::Lock::Timeout=900 update -q
sudo apt-get -o DPkg::Lock::Timeout=900 install -y -q git python3 python3-venv python3-pip
sudo timedatectl set-timezone Asia/Shanghai
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "需要 Python 3.11 以上（建议 Ubuntu 24.04）" >&2; exit 1; }

say "pip 源"
existing=$(sudo grep -s '^PIP_INDEX_URL=' "$ENV_FILE" | cut -d= -f2- || true)
PIP_INDEX_URL=${PIP_INDEX_URL:-${existing:-$(pick_pip_index)}}
if [ -n "$PIP_INDEX_URL" ]; then export PIP_INDEX_URL; echo "用镜像 $PIP_INDEX_URL"; else unset PIP_INDEX_URL; echo "直连 PyPI"; fi

say "密钥（只写进 $ENV_FILE，权限 600，不进仓库）"
if sudo test -f "$ENV_FILE"; then
    echo "$ENV_FILE 已存在，不改动（要换 token 直接 sudo 编辑这个文件）"
else
    read -rsp "TUSHARE_TOKEN（建议给看板单独申请一个）：" tushare; echo
    read -rsp "FRED_API_KEY（没有可直接回车）：" fred; echo
    read -rsp "GH_TOKEN（GitHub fine-grained token，本仓库 Contents 和 Issues 读写）：" gh; echo
    read -rsp "SERVERCHAN_KEY（微信推送，可选，回车跳过）：" sc; echo
    tmp=$(mktemp)
    cat > "$tmp" <<EOF
TUSHARE_TOKEN=$tushare
FRED_API_KEY=$fred
GH_TOKEN=$gh
SERVERCHAN_KEY=$sc
GITHUB_REPOSITORY=$REPO
GITHUB_REPOSITORY_OWNER=$OWNER
SITE_URL=$SITE_URL
ALERT_RUN_URL=https://github.com/$REPO/commits/gh-pages
EOF
    sudo install -m 600 -o "$RUN_USER" "$tmp" "$ENV_FILE"
    rm -f "$tmp"
fi
# 选了镜像就记进密钥文件（定时构建更新依赖时也用）；直连 PyPI 时不写，空值会让 pip 报错
if [ -n "${PIP_INDEX_URL:-}" ] && ! sudo grep -q '^PIP_INDEX_URL=' "$ENV_FILE"; then
    echo "PIP_INDEX_URL=$PIP_INDEX_URL" | sudo tee -a "$ENV_FILE" >/dev/null
fi

say "Python 依赖"
[ -d .venv ] || python3 -m venv .venv
retry .venv/bin/pip install -q --upgrade pip
retry .venv/bin/pip install -q -r requirements.txt
sha256sum requirements.txt | cut -d' ' -f1 > .venv/.req-hash

say "git：数据提交的署名，推送用 GH_TOKEN"
git config user.name "market-dashboard-bot"
git config user.email "market-dashboard-bot@users.noreply.github.com"
set -a; . <(sudo cat "$ENV_FILE"); set +a
export GIT_ASKPASS="$DIR/deploy/git-askpass.sh" GIT_TERMINAL_PROMPT=0
retry git push --dry-run -q origin HEAD:main && echo "GitHub 推送权限正常" \
    || { echo "GH_TOKEN 推送不了 $REPO（检查 token 的仓库和 Contents 写权限；国内服务器也可能是连不上 GitHub）" >&2; exit 1; }

say "Tushare：用这台服务器的 IP 试一次"
.venv/bin/python - <<'EOF'
from datetime import date, timedelta
from sources import TushareSource
end = date.today()
days = TushareSource.from_env().trade_days_between((end - timedelta(days=14)).strftime("%Y%m%d"), end.strftime("%Y%m%d"))
print(f"Tushare 正常（最近两周 {len(days)} 个交易日）")
EOF

say "定时器：工作日 21:30、次日 10:00 构建"
for unit in market-dashboard-build.service market-dashboard-build.timer; do
    sed -e "s#@USER@#$RUN_USER#g" -e "s#@DIR@#$DIR#g" "deploy/systemd/$unit" | sudo tee "/etc/systemd/system/$unit" >/dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable --now market-dashboard-build.timer
systemctl list-timers market-dashboard-build.timer --no-pager

cat <<EOF

装好了。接下来：
  1. 先手动构建一次（约 10 分钟，会推送 gh-pages 分支）：
       sudo systemctl start --no-block market-dashboard-build
       journalctl -fu market-dashboard-build        # 看进度，Ctrl+C 退出查看
  2. gh-pages 分支出现后，在 GitHub 仓库 Settings → Pages 把 Source 改成
     「Deploy from a branch」→ gh-pages / (root)
  3. 以后每个工作日 21:30、10:00 自动构建；状态：systemctl status market-dashboard-build
EOF
