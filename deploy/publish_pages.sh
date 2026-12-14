#!/usr/bin/env bash
# 把构建好的页面目录发布到 gh-pages 分支（GitHub Pages 的来源设为 gh-pages 分支根目录）。
# 每次都是只有一个提交的孤立分支、强制推送：页面整页重建，不需要保留历史，仓库也不会越来越大。
#   bash deploy/publish_pages.sh site
# 可选环境变量：PAGES_BRANCH（默认 gh-pages）、PAGES_REMOTE（默认 origin）
set -euo pipefail
. "$(dirname "$0")/lib.sh"   # retry；git 的超时

site=${1:?用法：publish_pages.sh 页面目录}
[ -f "$site/index.html" ] || { echo "没有 $site/index.html，不发布" >&2; exit 1; }
site=$(cd "$site" && pwd)
branch=${PAGES_BRANCH:-gh-pages}
remote=${PAGES_REMOTE:-origin}

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp -a "$site"/. "$tmp"/
touch "$tmp/.nojekyll"   # 不让 Pages 用 Jekyll 处理（下划线开头的文件会被丢掉）

git -C "$tmp" init -q
git -C "$tmp" checkout -q -b "$branch"
git -C "$tmp" add -A
git -C "$tmp" -c user.name="${DEPLOY_GIT_NAME:-market-dashboard-bot}" \
    -c user.email="${DEPLOY_GIT_EMAIL:-market-dashboard-bot@users.noreply.github.com}" \
    commit -q -m "deploy: $(TZ=Asia/Shanghai date '+%F %T')"
# 从当前仓库推送：沿用它的登录方式（服务器上的 GIT_ASKPASS、Actions 里 checkout 留下的 token）
git fetch -q "$tmp" "$branch"
retry git push -q -f "$remote" "FETCH_HEAD:refs/heads/$branch"
echo "已发布到 $branch（$(du -sh "$site" | cut -f1)）"
