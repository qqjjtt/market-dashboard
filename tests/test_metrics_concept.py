import pandas as pd
import pytest

import config
import metrics_concept as mc

CFG = dict(config.HOT_CONCEPTS, recent_days=3, min_members=5, max_members=100)


@pytest.mark.parametrize("name", ["融资融券", "深股通", "沪股通", "2026中报预增", "科创次新股", "上海国企改革",
                                  "参股券商", "福建自贸区", "同花顺漂亮100", "ST板块", "粤港澳大湾区", ""])
def test_non_theme_boards_are_excluded(name):
    assert not mc.is_theme(name)


@pytest.mark.parametrize("name", ["存储芯片", "商业航天", "光伏建筑一体化", "一体化压铸", "华为概念", "固态电池"])
def test_theme_boards_are_kept(name):
    assert mc.is_theme(name)


def _flow(rows):
    return pd.DataFrame(rows, columns=["trade_date", "ts_code", "name", "net_amount", "pct_change", "company_num"])


def test_theme_flow_filters_and_renames():
    df = _flow([("20261127", "1.TI", "存储芯片", 10, 2.0, 40), ("20261127", "2.TI", "融资融券", 900, 1.0, 3800),
                ("20261127", "1.TI", "存储芯片", 12, 2.5, 40)])
    out = mc.theme_flow(df)
    assert list(out.columns) == ["trade_date", "ts_code", "industry", "net_amount", "pct_change", "company_num"]
    assert out["industry"].tolist() == ["存储芯片"] and out["net_amount"].tolist() == [12]   # 同日重复取最后一行
    assert mc.theme_flow(None).empty and list(mc.theme_flow(None).columns) == list(out.columns)


def _days(name, code, members, pcts, nets, days=("20261125", "20261126", "20261127")):
    return [(d, code, name, n, p, members) for d, p, n in zip(days, pcts, nets)]


def test_hot_concepts_scores_momentum_and_flow_per_member():
    rows = (_days("强势小概念", "1.TI", 20, [5, 5, 5], [2, 2, 2])
            + _days("大概念", "2.TI", 90, [1, 1, 1], [10, 10, 10])          # 净流入多但摊到每只不多
            + _days("弱概念", "3.TI", 30, [-2, -1, -1], [-3, -1, -1])
            + _days("太大", "4.TI", 500, [9, 9, 9], [99, 99, 99])           # 成分超过上限：不参与
            + _days("缺一天", "5.TI", 20, [9, 9], [9, 9], days=("20261126", "20261127")))
    ranked = mc.hot_concepts(mc.theme_flow(_flow(rows)), "20261127", CFG)
    assert [r["name"] for r in ranked] == ["强势小概念", "大概念", "弱概念"]
    top = ranked[0]
    assert top["rank"] == 1 and top["members"] == 20 and top["net_n"] == 6
    assert abs(top["pct_n"] - (1.05 ** 3 - 1) * 100) < 1e-9 and abs(top["flow"] - 0.3) < 1e-9


def test_hot_concepts_needs_end_day():
    rows = _days("存储芯片", "1.TI", 20, [5, 5, 5], [2, 2, 2])
    assert mc.hot_concepts(mc.theme_flow(_flow(rows)), "20261128", CFG) == []
    assert mc.hot_concepts(None, "20261127", CFG) == []


def test_pick_concepts_skips_overlap_taken_and_empty():
    ranked = [{"code": c, "name": n} for c, n in [("1", "存储芯片"), ("2", "先进封装"), ("3", "半导体·消费电子"),
                                                   ("4", "商业航天"), ("5", "空的"), ("6", "固态电池")]]
    members = {"1": set("abcdefghij"), "2": set("abcdefgxyz"),      # 与 1 重合 7/10 → 跳过
               "3": set("klmn"), "4": set("opqr"), "5": set(), "6": set("abst")}
    picked = mc.pick_concepts(ranked, members, n=3, max_overlap=0.6, taken={"半导体·消费电子"})
    assert [p["name"] for p in picked] == ["存储芯片", "商业航天", "固态电池"]
    assert mc.overlap(set("ab"), set()) == 0
