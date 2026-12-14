# deploy 脚本共用的函数（source 进来用）。
# 国内服务器访问 GitHub、PyPI 时快时慢，偶尔会断：网络操作统一加超时和重试，免得一次抖动白跑 80 分钟的构建。

# 传输速度低于 1 KB/s 持续 60 秒就放弃这一次（否则可能一直卡住），交给 retry 重来
export GIT_HTTP_LOW_SPEED_LIMIT=${GIT_HTTP_LOW_SPEED_LIMIT:-1000}
export GIT_HTTP_LOW_SPEED_TIME=${GIT_HTTP_LOW_SPEED_TIME:-60}
export PIP_DEFAULT_TIMEOUT=${PIP_DEFAULT_TIMEOUT:-60}

# retry 命令 [参数…]：失败就按 RETRY_WAITS（秒，默认 15 30 60 120）等一会儿再试，全部用完仍失败返回 1
retry() {
    local waits i=0
    read -r -a waits <<< "${RETRY_WAITS:-15 30 60 120}"
    until "$@"; do
        if [ "$i" -ge "${#waits[@]}" ]; then
            echo "重试 ${#waits[@]} 次仍失败：$*" >&2
            return 1
        fi
        echo "失败，${waits[$i]} 秒后重试（第 $((i + 1)) 次）：$*" >&2
        sleep "${waits[$i]}"
        i=$((i + 1))
    done
}

# 把本地 main 接到远端最新之后；冲突时放弃这次 rebase，保持工作区干净
pull_rebase() {
    git pull -q --rebase origin main || { git rebase --abort 2>/dev/null; return 1; }
}

# 推送前再接一次远端：重试之间别人可能又推了新提交
push_main() {
    pull_rebase && git push -q origin HEAD:main
}
