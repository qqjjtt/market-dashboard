import config
def test_lists():
    assert len(config.BROAD10) == 10 and config.BROAD10[:5] == config.CORE5
    assert config.HUIJIN_ETF == ["510300.SH", "510310.SH", "510330.SH", "159919.SZ", "510050.SH", "510500.SH", "512100.SH"]
    assert config.TEAM_NAME == "汇金重仓 7 只"
def test_sectors():
    assert len(config.SECTORS) == 15
    assert "农业·种业" in [s["name"] for s in config.SECTORS]
    assert [s["name"] for s in config.SECTORS if s["dynamic"]] == ["高位连板·情绪核心"]
    assert not any("恒生" in s["name"] for s in config.SECTORS)


def test_workflow_manual_backup_publishes_to_gh_pages():
    """定时构建搬到了服务器；GitHub 上只留手动触发作应急，发布方式和服务器一样推 gh-pages。"""
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    on = text[text.index("\non:"):text.index("\npermissions:")]
    assert "workflow_dispatch:" in on and "schedule:" not in on and "push:" not in on
    assert "timeout-minutes: 120" in text   # Tushare 限速后一次构建约 80 分钟
    assert "healthcheck.py site/index.html" in text and "--verify-live" in text
    assert "\n  verify:" in text and "needs: [build]" in text
    assert "deploy-pages" not in text and "upload-pages-artifact" not in text
    assert 'test "$STATUS" = ok || test "$STATUS" = warn' in text
    assert text.index('test "$STATUS"') < text.index("git add history") < text.index("deploy/publish_pages.sh site")
    assert any(l.strip() == "git add history" for l in text.splitlines() if "git add" in l)
    assert 'for p in data/eco_cal.json db; do' in text
    assert "python alert.py --html site/index.html --job-status" in text and "if: always()" in text
    assert "python alert.py --stage verify" in text and text.count("issues: write") == 2
    assert text.index("python alert.py --html") < text.index("deploy/publish_pages.sh site")
    assert "TUSHARE_STATUS_FILE: /tmp/tushare-status.json" in text


def test_server_deploy_files():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent / "deploy"
    timer = (root / "systemd" / "market-dashboard-build.timer").read_text(encoding="utf-8")
    assert "OnCalendar=Mon..Fri *-*-* 10:00:00 Asia/Shanghai" in timer
    assert "OnCalendar=Mon..Fri *-*-* 21:30:00 Asia/Shanghai" in timer and "Persistent=true" in timer
    assert timer.count("OnCalendar=") == 2
    service = (root / "systemd" / "market-dashboard-build.service").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/market-dashboard.env" in service and "TimeoutStartSec=150min" in service
    run = (root / "run_build.sh").read_text(encoding="utf-8")
    # 和原来的 build.yml 同样的步骤和顺序：行情存档 → 生成页面 → 体检 → 存档提交 → 发布 → 上线核对
    order = ["market_archive.py --snapshot-dir history", "build.py --out site/index.html --archive history --strict-archive",
             "healthcheck.py site/index.html", "--check-page site/index.html", "git add history",
             "deploy/publish_pages.sh site", "--verify-live"]
    assert [run.index(x) for x in order] == sorted(run.index(x) for x in order)
    assert "flock -n 9" in run and "trap finish EXIT" in run and "alert.py --html site/index.html" in run
    assert run.index("git reset -q --hard HEAD") < run.index('echo "同步代码失败"')   # 失败留下的改动不能卡住下一次
    pub = (root / "publish_pages.sh").read_text(encoding="utf-8")
    assert ".nojekyll" in pub and "retry git push -q -f" in pub
    # 国内服务器：访问 GitHub、PyPI 的操作都带超时和重试
    lib = (root / "lib.sh").read_text(encoding="utf-8")
    assert "GIT_HTTP_LOW_SPEED_TIME" in lib and "retry()" in lib
    assert "retry pull_rebase" in run and "retry push_main" in run and "retry .venv/bin/pip install" in run
    # 服务器自己提供网页：先发布到本机，GitHub 推送失败不影响页面
    assert run.index("deploy/publish_local.sh site") < run.index("deploy/publish_pages.sh site") < run.index("--verify-live")
    assert "|| push_failed" in run
    conf = (root / "nginx" / "market-dashboard.conf").read_text(encoding="utf-8")
    assert "auth_basic_user_file" in conf and "allow 127.0.0.1;" in conf and "satisfy any;" in conf
    assert "needrestart" in (root / "setup.sh").read_text(encoding="utf-8")   # apt 装软件时别打断正在跑的构建
    local = (root / "publish_local.sh").read_text(encoding="utf-8")
    assert 'mv -T "$web/current.tmp" "$web/current"' in local
    setup = (root / "setup.sh").read_text(encoding="utf-8")
    assert "mirrors.cloud.tencent.com" in setup and "mirrors.aliyun.com" in setup and "PIP_INDEX_URL=$PIP_INDEX_URL" in setup


def test_sector_db_config():
    assert config.SECTOR_DB == dict(days=250, chunk=30, recheck=20)


def test_retry_workflow_reruns_failed_build_once():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "retry.yml").read_text(encoding="utf-8")
    assert "workflows: [build]" in text and "types: [completed]" in text
    assert "run_attempt == 1" in text and "conclusion == 'failure'" in text   # 只重跑一次
    assert 'select(.name == "build")' in text and "gh run rerun" in text and "--failed" in text
    assert "actions: write" in text


def test_tushare_gate_env_override(monkeypatch):
    import importlib
    import config
    monkeypatch.setenv("TUSHARE_MAX_PER_MIN", "200")
    monkeypatch.setenv("TUSHARE_GAP_SECONDS", "0")
    try:
        c = importlib.reload(config)
        assert c.TUSHARE_MAX_PER_MIN == 200 and c.TUSHARE_GAP_SECONDS == (0.0, 0.0)
        monkeypatch.setenv("TUSHARE_GAP_SECONDS", "1,2")
        assert importlib.reload(config).TUSHARE_GAP_SECONDS == (1.0, 2.0)
    finally:
        monkeypatch.delenv("TUSHARE_MAX_PER_MIN")
        monkeypatch.delenv("TUSHARE_GAP_SECONDS")
        c = importlib.reload(config)
    assert c.TUSHARE_MAX_PER_MIN == 4 and c.TUSHARE_GAP_SECONDS == (3.0, 5.0)
