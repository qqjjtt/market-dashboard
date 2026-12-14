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


def test_workflow_schedule():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    assert 'cron: "7,37 * * * 1-5"' in text   # 每半小时触发，由闸门看线上是否落后决定构建
    # Tushare 拒绝 IP 后冷却：定时触发 3 小时内不再换机器重试
    assert "tushare-ip-limit" in text and "3 hours ago" in text and 'steps.cool.outputs.cooling' in text
    assert "timeout-minutes: 120" in text   # Tushare 限速后一次构建约 1 小时
    assert "push:" in text and "paths-ignore:" in text
    assert '"history/**"' in text and '"data/eco_cal.json"' in text
    assert "healthcheck.py site/index.html" in text and "--verify-live" in text
    assert "\n  verify:" in text
    assert "\n  gate:" in text and "--gate" in text and "needs.gate.outputs.run == 'true'" in text
    assert "!cancelled() && needs.build.result == 'success'" in text
    assert 'test "$STATUS" = ok || test "$STATUS" = warn' in text
    assert text.index('test "$STATUS"') < text.index("git add history") < text.index("actions/upload-pages-artifact")
    add_lines = [l for l in text.splitlines() if "git add" in l]
    assert any(l.strip() == "git add history" for l in add_lines)
    assert 'for p in data/eco_cal.json db; do' in text    # 日历存档与历史库只在文件存在时才加入
    assert '- "db/**"' in text                            # 只提交 db 的存档不重建
    # 数据健康告警：构建末尾无论成败都跑；上线失败另报；两处都要 issues 写权限
    assert "python alert.py --html site/index.html --job-status" in text and "if: always()" in text
    assert "python alert.py --stage verify" in text and text.count("issues: write") == 2
    assert text.index("python alert.py --html") < text.index("actions/upload-pages-artifact")
    assert "TUSHARE_STATUS_FILE: /tmp/tushare-status.json" in text   # IP 被拒时告警能写明原因


def test_sector_db_config():
    assert config.SECTOR_DB == dict(days=250, chunk=30, recheck=20)


def test_retry_workflow_reruns_failed_build_once():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "retry.yml").read_text(encoding="utf-8")
    assert "workflows: [build]" in text and "types: [completed]" in text
    assert "run_attempt == 1" in text and "conclusion == 'failure'" in text   # 只重跑一次
    assert 'select(.name == "build")' in text and "gh run rerun" in text and "--failed" in text
    assert "actions: write" in text
