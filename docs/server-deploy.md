# 在自己的服务器上跑定时构建

GitHub Actions 每次构建都换一台机器、换一个 IP，Tushare 的「每个 token 最多 10 个 IP」很快就被占满；GitHub 的定时也常晚几个小时或整条丢掉。所以定时构建改在一台固定的服务器上跑，页面仍发布到 GitHub Pages（地址不变）。

## 整体流程

```
服务器（systemd 定时器，工作日 11:35、20:00）
  └─ deploy/run_build.sh
       同步 main → 测试 → 保存已收盘行情 → 生成页面（约 80 分钟）→ 体检
       → 数据存档提交到 main → 页面推到 gh-pages 分支 → 上线核对 → 告警 issue
GitHub Pages：来源 = gh-pages 分支根目录
GitHub Actions：build.yml 只留手动触发，服务器出问题时应急用（同样推 gh-pages）
```

## 准备

1. **服务器**：香港或国内的轻量服务器，Ubuntu 24.04，2 核 2G 够用。
   - 香港：访问 GitHub 稳定，东财、同花顺一般也能取到，推荐。
   - 国内：东财、同花顺最稳，但访问 GitHub 时快时慢；装依赖时加 `PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/`。
   - 只跑构建、不对外提供网页，国内服务器也不用备案。
2. **Tushare token**：建议给看板单独申请一个，别和 claude.ai 连接器、MCP、其他程序共用，免得名额被占满。
3. **GitHub token**：在 GitHub → Settings → Developer settings → Fine-grained tokens 新建一个：
   - Repository access：只选 `market-dashboard`
   - Permissions：Contents = Read and write，Issues = Read and write
   - 有效期按需要设，到期前换掉（编辑服务器上的 `/etc/market-dashboard.env`）

## 安装（在服务器上）

```bash
git clone https://github.com/qqjjtt/market-dashboard.git ~/market-dashboard
cd ~/market-dashboard && bash deploy/setup.sh
```

脚本会装依赖、把时区设为北京时间、提示输入上面几个 token（不回显，只写进 `/etc/market-dashboard.env`，权限 600）、检查 GitHub 推送权限、用这台服务器的 IP 调一次 Tushare，最后装好定时器。可以重复运行。

## 第一次上线

1. 手动构建一次（约 80 分钟）：

   ```bash
   sudo systemctl start --no-block market-dashboard-build
   journalctl -fu market-dashboard-build
   ```

2. 跑完后仓库里会出现 `gh-pages` 分支。到 GitHub 仓库 **Settings → Pages → Build and deployment**，Source 选 **Deploy from a branch**，分支选 **gh-pages / (root)**，保存。一两分钟后线上页面就是服务器构建的版本。

## 日常

| 想做什么 | 命令 |
| --- | --- |
| 看下次什么时候跑 | `systemctl list-timers market-dashboard-build.timer` |
| 看最近一次的日志 | `journalctl -u market-dashboard-build -n 200 --no-pager` |
| 立刻重跑一次 | `sudo systemctl start --no-block market-dashboard-build` |
| 暂停定时 | `sudo systemctl disable --now market-dashboard-build.timer` |
| 换 token | `sudo nano /etc/market-dashboard.env` |

- 同一时刻只跑一个构建；上一次没跑完时，新的一次直接跳过。
- 服务器关机错过了时间，开机后会补跑一次。
- 有问题时照旧在 GitHub 开告警 issue（Tushare 拒绝 IP 会写明原因），告警里的链接指向 gh-pages 的发布记录。
- 代码更新只需推到 main，服务器每次构建前会先同步。

## 演练（不调 Tushare）

把仓库克隆到别处、`origin` 指向一个测试仓库后：

```bash
DRY_RUN=1 SKIP_TESTS=1 bash deploy/run_build.sh
```

用演示数据生成页面并推到测试仓库的 gh-pages，不做上线核对。
