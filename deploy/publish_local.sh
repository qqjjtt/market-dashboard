#!/usr/bin/env bash
# 把构建好的页面发布到本机的网页目录（nginx 指向 $WEB_DIR/current），国内不翻墙也能打开。
#   WEB_DIR=/var/www/market-dashboard bash deploy/publish_local.sh site
# 每次复制成一个新版本目录，再把 current 链接原子地切过去：切换瞬间不会出现半新半旧的页面；只保留最近 3 个版本。
set -euo pipefail

site=${1:?用法：publish_local.sh 页面目录}
web=${WEB_DIR:?需要 WEB_DIR（网页根目录，如 /var/www/market-dashboard）}
[ -f "$site/index.html" ] || { echo "没有 $site/index.html，不发布" >&2; exit 1; }

stamp=$(TZ=Asia/Shanghai date '+%Y%m%d-%H%M%S')
release="$web/releases/$stamp"
mkdir -p "$web/releases"
cp -a "$site"/. "$release"/
chmod -R a+rX "$release"   # 构建写文件用的是 600 权限，nginx（www-data）读不到
ln -sfn "releases/$stamp" "$web/current.tmp"
mv -T "$web/current.tmp" "$web/current"

# 旧版本只留最近 3 个
ls -1d "$web"/releases/*/ 2>/dev/null | sort | head -n -3 | xargs -r rm -rf
echo "已发布到本机 $web/current → $stamp（$(du -sh "$release" | cut -f1)）"
