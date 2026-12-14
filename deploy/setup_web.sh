#!/usr/bin/env bash
# 让这台服务器自己提供看板网页（国内不翻墙也能打开）：装 nginx、设访问密码、构建后发布到本机。
#   cd ~/market-dashboard && bash deploy/setup_web.sh          # 默认端口 8080
#   WEB_PORT=8443 bash deploy/setup_web.sh                      # 换端口
# 之后还要在云厂商控制台的安全组里放行这个端口（TCP，来源 0.0.0.0/0 或只填你自己的 IP）。
# 可以重复运行；已设过的密码保留，要改密码：sudo htpasswd /etc/nginx/market-dashboard.htpasswd 用户名
set -euo pipefail

cd "$(dirname "$0")/.."
RUN_USER=$(id -un)
ENV_FILE=/etc/market-dashboard.env
PORT=${WEB_PORT:-8080}
WEB_DIR=${WEB_DIR:-/var/www/market-dashboard}
PASSWD=/etc/nginx/market-dashboard.htpasswd

say() { echo; echo "== $*"; }

sudo test -f "$ENV_FILE" || { echo "先运行 deploy/setup.sh" >&2; exit 1; }

say "nginx"
sudo apt-get -o DPkg::Lock::Timeout=900 install -y -q nginx apache2-utils >/dev/null   # 新机器开机后自动更新常占着 apt 锁，等它
sudo mkdir -p "$WEB_DIR/releases"
sudo chown -R "$RUN_USER": "$WEB_DIR"
[ -e "$WEB_DIR/current" ] || { mkdir -p "$WEB_DIR/releases/empty"; echo "<p>还没有构建过</p>" > "$WEB_DIR/releases/empty/index.html"; ln -sfn releases/empty "$WEB_DIR/current"; }
sed -e "s#@PORT@#$PORT#g" -e "s#@WEB_DIR@#$WEB_DIR#g" deploy/nginx/market-dashboard.conf | sudo tee /etc/nginx/sites-available/market-dashboard >/dev/null
sudo ln -sfn /etc/nginx/sites-available/market-dashboard /etc/nginx/sites-enabled/market-dashboard
sudo rm -f /etc/nginx/sites-enabled/default   # 不对外开 80 端口

say "访问密码"
if sudo test -s "$PASSWD"; then
    echo "已设置过，保留（要改：sudo htpasswd $PASSWD 用户名）"
else
    read -rp "登录用户名（例如 me）：" user
    sudo htpasswd -c "$PASSWD" "$user"   # 会提示输入两次密码，不回显
fi
sudo chown root:www-data "$PASSWD"
sudo chmod 640 "$PASSWD"

sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx

say "构建改为发布到本机（GitHub Pages 继续作为备份，推送失败不影响本机页面）"
PUBLIC_IP=$(curl -s -m 10 ifconfig.me || echo 服务器IP)
set_env() {   # set_env 名字 值：已有就改，没有就加
    if sudo grep -q "^$1=" "$ENV_FILE"; then
        sudo sed -i "s#^$1=.*#$1=$2#" "$ENV_FILE"
    else
        echo "$1=$2" | sudo tee -a "$ENV_FILE" >/dev/null
    fi
}
set_env WEB_DIR "$WEB_DIR"
set_env SITE_URL "http://127.0.0.1:$PORT/"          # 体检、上线核对读本机页面（免密码）
set_env PUBLIC_URL "http://$PUBLIC_IP:$PORT/"       # 告警里给的看板链接

code=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/")
echo "本机访问：$code（200 为正常）"

cat <<EOF

网页服务装好了。还差一步：在云厂商控制台的安全组里放行 TCP $PORT 端口。
之后用浏览器打开 http://$PUBLIC_IP:$PORT/ ，输入刚设的用户名和密码。
下一次构建完成后页面会自动更新；想马上更新：sudo systemctl start --no-block market-dashboard-build
EOF
