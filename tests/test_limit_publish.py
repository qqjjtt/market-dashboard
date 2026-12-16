import json
from pathlib import Path

import limit_publish as lp
import limit_tracker as lt


def _payload(day="20261127", provisional=False, available=True):
    stock = {k: None for k in lp.STOCK_KEYS}
    stock.update(ts_code="600000.SH", name="浦发银行", limit="U", limit_times=2, primary_concept="银行",
                 sw_l2="银行Ⅱ", concepts=["银行"], extra_field="不该出现")
    rec = {"v": lt.ROTATION_VERSION, "date": day}
    if provisional:
        rec["provisional"] = True
    return {
        "meta": {"trade_date": day, "trade_date_fmt": "2026-11-27", "elapsed_sec": 1.2, "available_dates": ["x"] * 50},
        "overview": {"available": available, "up_count": 1},
        "promotion": {"overall_promo_rate": 50.0, "promoted_count": 1, "prev_count": 2, "by_height": [1] * 100},
        "history": {"daily": [{"available": True, "big": [1] * 50}]},
        "stocks": {"up": [stock], "zha": [], "down": []},
        "sw_matrix": {"L1": [1] * 1000}, "ladder": [1] * 100,
        "rotation_log": [rec], "board_stats": {"dates": [day]},
    }


def test_day_record_trims_and_packs_stocks_by_column():
    rec = lp.day_record(_payload())
    assert set(rec) == {"meta", "overview", "promotion", "history", "stocks"}
    assert "elapsed_sec" not in rec["meta"] and "by_height" not in rec["promotion"]
    up = rec["stocks"]["up"]
    assert up["cols"] == list(lp.STOCK_KEYS) and "extra_field" not in up["cols"]
    row = dict(zip(up["cols"], up["rows"][0]))
    assert row["name"] == "浦发银行" and row["limit_times"] == 2
    page = lp.page_payload(_payload())
    assert page["rotation_log"][0]["date"] == "20261127" and page["board_stats"]["dates"] == ["20261127"] and "trend" not in page


def test_archive_day_skips_provisional_and_unavailable(tmp_path):
    assert lp.archive_day(_payload(provisional=True), tmp_path) is None
    assert lp.archive_day(_payload(available=False), tmp_path) is None
    path = lp.archive_day(_payload(), tmp_path)
    assert path == tmp_path / "limit" / "days" / "2026-11-27.json"
    assert json.loads(path.read_text(encoding="utf-8"))["meta"]["trade_date"] == "20261127"


def test_seed_and_persist_round_trip_keeps_cache_records(tmp_path):
    archive, cache = tmp_path / "history", tmp_path / "cache"
    (archive / "limit" / "stocks").mkdir(parents=True)
    (archive / "limit" / "stocks" / "20261126.csv").write_text("a\n1\n", encoding="utf-8")
    old = {"v": lt.ROTATION_VERSION, "date": "20261126", "up_count": 1}
    (archive / "limit" / lt.ROTATION_LOG).write_text(json.dumps({"days": [old]}), encoding="utf-8")
    (cache / lt.SNAPSHOT_DIR).mkdir(parents=True)
    mine = {"v": lt.ROTATION_VERSION, "date": "20261127", "up_count": 9}
    (cache / lt.ROTATION_LOG).write_text(json.dumps({"days": [mine]}), encoding="utf-8")
    (cache / lt.SNAPSHOT_DIR / "20261127.csv").write_text("a\n2\n", encoding="utf-8")

    lp.seed_cache(archive, cache)
    assert (cache / lt.SNAPSHOT_DIR / "20261126.csv").exists()
    days = json.loads((cache / lt.ROTATION_LOG).read_text(encoding="utf-8"))["days"]
    assert [d["date"] for d in days] == ["20261126", "20261127"]

    lp.persist_cache(cache, archive)
    saved = json.loads((archive / "limit" / lt.ROTATION_LOG).read_text(encoding="utf-8"))["days"]
    assert [d["up_count"] for d in saved] == [1, 9]
    assert (archive / "limit" / "stocks" / "20261127.csv").read_text(encoding="utf-8") == "a\n2\n"


def test_publish_writes_snapshot_page_and_manifest(tmp_path):
    archive, out = tmp_path / "history", tmp_path / "site"
    lp.archive_day(_payload(), archive)
    page = lp.publish(archive, out, _payload())
    html = page.read_text(encoding="utf-8")
    assert lp.PLACEHOLDER not in html and lp.SNAPSHOT_FLAG not in html
    assert '"cols":' in html and "浦发银行" in html and "sw_matrix" not in html
    assert (out / "limit" / "days" / "2026-11-27.json").exists()
    assert json.loads((out / "limit" / "days" / "manifest.json").read_text(encoding="utf-8")) == {"dates": ["2026-11-27"]}


def test_build_limit_page_is_skipped_for_demo_and_degrades_on_error(monkeypatch, tmp_path):
    import build

    class Args:
        demo, archive = True, None
    assert build._build_limit_page("20261127", str(tmp_path), Args) is False

    def boom(*a, **k):
        raise RuntimeError("tushare down")
    monkeypatch.setattr(lp, "build", boom)
    Args.demo = False
    assert build._build_limit_page("20261127", str(tmp_path), Args) is False


def test_main_dashboard_has_limit_tab():
    tpl = (Path(__file__).resolve().parent.parent / "template.html").read_text(encoding="utf-8")
    assert '{ key: "limit", name: "涨停地图", render: renderLimit }' in tpl
    assert 'id="p-limit"' in tpl and '"limit.html"' in tpl
