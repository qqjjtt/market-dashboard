import pytest

import tushare_gate


@pytest.fixture(autouse=True)
def _tushare_gate_without_waiting(monkeypatch, tmp_path):
    """测试里不真的排队等 Tushare 闸门（每分钟 4 次、间隔 3–5 秒），也不写本机共用的闸门状态文件。
    构建测试会走到涨停地图的真实取数路径，这里只去掉等待，不改变调用本身。"""
    monkeypatch.setenv("TUSHARE_GATE_FILE", str(tmp_path / "tushare_gate.json"))
    monkeypatch.setattr(tushare_gate, "_GATE", tushare_gate.TushareGate(path=None, max_per_min=10**6, gap=(0.0, 0.0)))
