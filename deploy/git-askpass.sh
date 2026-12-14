#!/bin/sh
# git 推送到 GitHub 时用 GH_TOKEN 登录（token 只放在环境变量里，不写进 .git/config）
case "$1" in
    Username*) echo "x-access-token" ;;
    *) echo "${GH_TOKEN:-}" ;;
esac
