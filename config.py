"""集中配置（值来自 PROMPT §3 与 SPEC §4.1d）。"""
import os as _os

CORE5 = ["510300.SH", "510310.SH", "510330.SH", "159919.SZ", "510050.SH"]  # 核心五通道
BROAD10 = CORE5 + ["510500.SH", "512100.SH", "588000.SH", "159915.SZ", "510180.SH"]  # 宽基十只
INDUSTRY6 = ["512880.SH", "512800.SH", "512480.SH", "515790.SH", "159755.SZ", "515070.SH"]  # 证券/银行/半导体/光伏/电池/AI
# 国家队口径：汇金两家主体 2025 年末直接持有最多的宽基 ETF（单位亿份：510300 735.13、510310 558.94、
# 510330 420.28、159919 354.98、510050 487.59、510500 142.17、512100 221.69）。159919 为深市，份额晚一天披露，
# 最新一日在 DISCLOSURE_MIN 下先按沪市 6 只合计，次日重算补齐。
HUIJIN_ETF = ["510300.SH", "510310.SH", "510330.SH", "159919.SZ", "510050.SH", "510500.SH", "512100.SH"]
TEAM_NAME = "汇金重仓 7 只"
# 汇金两家主体 2025 年末直接持有份额（亿份，来自各 ETF 2025 年年报「期末上市基金前十名持有人」）。
# 新年报披露后更新这里和 HUIJIN_BASE_DATE。
HUIJIN_BASE_DATE = "20251231"
# 之后定期报告给出的持有上限（亿份），估算到该日时压到不超过上限。半年报只披露「机构投资者合计（不含联接基金）」，
# 季报只披露「单一投资者持有 ≥20%」：表中没有汇金 → 汇金两家主体各 < 20%，合计上限取期末总份额 × 40%。
# 来源：各 ETF 2026 年中期报告 §8.1、2026 年第 2 / 3 季度报告 §8.1（上交所 / 东方财富披露）。新报告披露后在此追加。
# 最近一次按定期报告更新上面数据的日期与依据：页面显示「最近更新」，更新后 14 天内总览「近期提醒」里提示一次。
HUIJIN_UPDATED = {"date": "20261107", "source": "2026 年第 3 季度报告"}
HUIJIN_CAPS = {
    "510330.SH": {"20260630": 45.30, "20260930": 34.03},  # 中报机构 45.30；Q3 总份额 85.07
    "510050.SH": {"20260630": 20.32},                      # 中报机构 20.32（Q2 无单一 ≥20%）
    "510500.SH": {"20260630": 18.24, "20260930": 22.45},  # 中报机构 18.24；Q3 总份额 56.11
    "510300.SH": {"20260930": 96.48},                      # Q3 总份额 241.20，无单一 ≥20%
    "510310.SH": {"20260930": 48.13},                      # Q3 总份额 120.32，≥20% 的只有联接基金
    "512100.SH": {"20260630": 12.31, "20260930": 27.80},  # Q2 总份额 30.77、Q3 69.51，均无单一 ≥20%（中报机构 17.63）
}
HUIJIN_HOLDINGS = {"510300.SH": 735.13, "510310.SH": 558.94, "510330.SH": 420.28,
                   "159919.SZ": 354.98, "510050.SH": 487.59, "510500.SH": 142.17,
                   "512100.SH": 221.69}  # 512100：汇金资产 132.12 + 汇金投资 89.57
# 观察池：其余规模较大的宽基 ETF（原固定 29 只去掉上面 7 只）+ 社保基金组合持有的两只可转债 ETF。
# 不参与「仍在 / 放缓 / 疑似撤出」判断，只在出现天量（成交额或净申赎突增）时单独提示。
WATCH_ETF = ["588000.SH", "510180.SH", "588080.SH", "512500.SH", "510210.SH",
             "510360.SH", "515330.SH", "588050.SH", "512510.SH", "560010.SH", "510100.SH", "512050.SH",
             "159915.SZ", "159922.SZ", "159901.SZ", "159845.SZ", "159949.SZ",
             "159952.SZ", "159977.SZ", "159781.SZ", "159629.SZ", "159633.SZ",
             "511380.SH", "511180.SH"]
# 天量：成交额 ≥ 近 20 日均值 3 倍；或 |净申赎| ≥ 近 60 个已披露日均值 5 倍且 ≥ 10 亿元
SPIKE = {"amount_mult": 3.0, "amount_window": 20, "flow_mult": 5.0, "flow_window": 60, "flow_min": 10.0}
DIVERGENCE_INDEX = "000300.SH"
ROUND_START = None  # None = 交易日往前 38 个自然日；可被 --round-start 覆盖
ATTRIBUTION = (0.70, 0.90)  # 国家队归因比例（假设值）
FLOW_MONTHS = 4  # 资金流向面板回看月数
MONTHLY_MONTHS = 6  # 月度柱显示月数
RETAIL_LEVELS = ("sm", "md")  # 韭菜浓度的“散户档”
RECENT_LIMIT_UP_DAYS = 5
TEMP_WINDOW = 30
AMOUNT_MA = 20
TAIL_START = "14:30"
TAIL_CODE = "510300.SH"  # 东财与同花顺均不可用、退回 tushare stk_mins（限额 1 次/小时）时的单只代表 ETF

# 资金跷跷板：A 股场内 ETF 仅用于估算净申赎，收益使用其跟踪的价格指数。
# ETF 不重复入篮；同一子主题内指数去重后等权，篮子内各子主题等权。
# 基金对应指数见发行人/上交所的基金合同及招募说明书；后缀为 Tushare index_daily 口径。
def _seesaw_etf(code, name, index_code, index_name):
    return dict(code=code, name=name, index_code=index_code, index_name=index_name)


SEESAW_BASKETS = {
    "cash": [
        {"key": "free_cash_flow", "name": "自由现金流", "etfs": [
            _seesaw_etf("563760.SH", "中银现金流ETF", "932365.CSI", "中证全指自由现金流指数"),
        ]},
        {"key": "dividend", "name": "红利（含低波）", "etfs": [
            _seesaw_etf("510880.SH", "红利ETF", "000015.SH", "上证红利指数"),
            _seesaw_etf("512890.SH", "红利低波ETF", "H30269.CSI", "中证红利低波动指数"),
        ]},
    ],
    "tech": [
        {"key": "semiconductor", "name": "半导体", "etfs": [
            _seesaw_etf("512480.SH", "半导体ETF国联安", "H30184.CSI", "中证全指半导体产品与设备指数"),
        ]},
        {"key": "ai", "name": "人工智能", "etfs": [
            _seesaw_etf("515070.SH", "人工智能ETF华夏", "930713.CSI", "中证人工智能主题指数"),
        ]},
        {"key": "robotics", "name": "机器人", "etfs": [
            _seesaw_etf("562500.SH", "机器人ETF华夏", "H30590.CSI", "中证机器人指数"),
        ]},
    ],
}
SEESAW_HISTORY_MONTHS = 6
SEESAW_THRESHOLDS = {"return_pct": 0.5, "flow_pct": 0.2}  # 科技−现金差的中性区阈值（百分点）


def _s(name, icon, sw, basic, dynamic=False):
    return {"name": name, "icon": icon, "sw": sw, "basic": basic, "dynamic": dynamic}


# 板块定义：sw = 申万 L2/L3 名称（与 L2 或 L3 名称完全相等，先去掉「Ⅱ」「Ⅲ」；不做子串匹配）；basic = 降级时匹配 stock_basic.industry
SECTORS = [
    _s("油气航运·地缘防御", "🛢️",
       ["油气开采", "炼化及贸易", "油服工程", "航运港口", "航空装备", "军工电子", "地面兵装", "航天装备"],
       ["石油开采", "石油加工", "石油贸易", "水运", "港口", "船舶", "航空"]),
    _s("地产·内需政策", "🏠",
       ["房地产开发", "房地产服务", "装修建材", "水泥"],
       ["全国地产", "区域地产", "房产服务", "园区开发", "水泥", "装修装饰"]),
    _s("高位连板·情绪核心", "🔥", [], [], dynamic=True),  # 动态：近 RECENT_LIMIT_UP_DAYS 个交易日内有过涨停的个股
    _s("AI软件·游戏·传媒", "🎮",
       ["软件开发", "IT服务", "游戏", "数字媒体", "出版", "影视院线", "广告营销"],
       ["软件服务", "互联网", "影视音像", "出版业"]),
    _s("红利权重·银行", "🏦",
       ["国有大型银行", "股份制银行", "城商行", "农商行", "煤炭开采", "电信运营商", "电力", "高速公路"],
       ["银行", "煤炭开采", "电信运营", "火力发电", "水力发电", "路桥"]),
    _s("光伏设备·组件", "☀️", ["光伏设备"], ["电气设备"]),
    _s("CPO·PCB", "🔌",
       ["通信网络设备及器件", "通信线缆及配套", "印制电路板", "通信终端及配件"],
       ["通信设备"]),
    _s("券商·金融科技", "📈", ["证券", "多元金融"], ["证券", "多元金融"]),
    _s("消费白酒·零售", "🍶",
       ["白酒", "一般零售", "专业连锁", "互联网电商"],
       ["白酒", "百货", "超市连锁", "商贸代理"]),
    _s("医药·创新药", "💊",
       ["化学制药", "生物制品", "医疗服务"],
       ["化学制药", "生物制药", "医疗保健"]),
    _s("有色金属·资源", "⛏️",
       ["工业金属", "贵金属", "小金属", "能源金属", "金属新材料"],
       ["铜", "铝", "铅锌", "黄金", "小金属"]),
    _s("农业·种业", "🌾",
       ["种植业", "种子", "粮食种植", "农业综合"],
       ["种植业", "农业综合"]),
    _s("机器人·汽车零部件", "🤖",
       ["汽车零部件", "自动化设备", "通用设备"],
       ["汽车配件", "专用机械", "机械基件"]),
    _s("锂电·新能源", "⚡",
       ["电池", "电网设备", "风电设备"],
       ["电气设备"]),
    _s("半导体·消费电子", "💻",
       ["半导体", "消费电子", "元件", "光学光电子"],
       ["半导体", "元器件", "IT设备"]),
]

GOLD_CODE = "Au99.99"  # 上金所现货，元/克
OIL_CODE = "SC.INE"  # 上期能源原油主力，元/桶（同 T.CFX 写法）
# 政策利率锚：(生效日, 利率 %, 名称)。2026-11-02 起央行以隔夜逆回购为短端锚（公告 2026-10-30），
# 7 天逆回购改为利率招标、不再固定利率。央行调整时在末尾追加一行（手工更新）。
POLICY_RATES = [
    ("20240722", 1.70, "7天逆回购"),
    ("20240927", 1.50, "7天逆回购"),
    ("20250508", 1.40, "7天逆回购"),
    ("20261102", 1.25, "隔夜逆回购"),
]

# ---------- 流动性指数（0=极度紧张，100=极度宽松；规则见 README「流动性指数」）----------
GAUGE_ZONES = [(0, 25, "极度紧张"), (25, 45, "偏紧"), (45, 55, "中性"), (55, 75, "偏松"), (75, 100, "极度宽松")]
GAUGE = dict(n=5, window=250, min_obs=120, floor_bp=2.0, floor_log=0.001, stale_days=7, z_cond=1.0,
             combo_need=2, lookback_days=800)


def _gc(key, name, group, kind, dir_, unit, hint=""):
    return {"key": key, "name": name, "hint": hint, "group": group, "kind": kind, "dir": dir_, "unit": unit}


GAUGE_COMPONENTS = [
    _gc("dr001_spread", "DR001−政策利率", "domestic", "bp_level", -1, "bp"),
    _gc("r007_dr007", "R007−DR007", "domestic", "bp_level", -1, "bp"),
    _gc("bond_fut", "10年国债期货", "domestic", "price", +1, "元", "价格涨 = 收益率降"),
    _gc("us10y", "美债10年收益率", "external", "pct_level", -1, "%"),
    _gc("usd", "美元指数", "external", "price", -1, "点", "FXCM"),
    _gc("cnh", "离岸人民币", "external", "price", -1, "元/美元", "数值涨 = 人民币贬"),
    _gc("hy_oas", "高收益债利差", "external", "pct_level", -1, "%"),
    _gc("sofr_iorb", "SOFR−IORB", "external", "bp_level", -1, "bp", "美元回购压力"),
    _gc("brent", "布伦特原油", "external", "price", -1, "美元/桶"),
    _gc("gold", "黄金", "ref", "price", 0, "元/克", "上金所 Au99.99"),
    _gc("sc_oil", "上海原油", "ref", "price", 0, "元/桶", "上海原油主力"),
]

GAUGE_COMBOS = [
    {"key": "domestic_tight", "name": "国内资金收紧",
     "conds": [("dr001_spread", +1, "DR001−政策利率走阔"), ("r007_dr007", +1, "R007−DR007 走阔"),
               ("bond_fut", -1, "国债期货下跌")]},
    {"key": "external_tight", "name": "外部收紧",
     "conds": [("us10y", +1, "美债收益率上行"), ("usd", +1, "美元走强"), ("cnh", +1, "人民币走弱")]},
    {"key": "risk_off", "name": "避险",
     "conds": [("bond_fut", +1, "国债期货上涨"), ("gold", +1, "黄金上涨"), ("hy_oas", +1, "高收益债利差走阔")]},
]
A_INDICES = [("000001.SH", "上证指数"), ("399001.SZ", "深证成指"), ("399006.SZ", "创业板指"),
             ("000688.SH", "科创50"), ("000300.SH", "沪深300")]
US_INDICES = [("SPX", "标普500"), ("IXIC", "纳指"), ("DJI", "道指")]

VOTE = dict(turnover_hi=1.10, turnover_lo=0.90, margin_pct=0.5, shibor_bp=5, loose=2, tight=-2)
RATE_BAND_BP = 10

# 浓度墙热门板块（申万 L2/L3，热度在全市场排）：成交放大为主、涨幅为辅；n = 动态行数；top_k = 进前几名即标「热」
# min_float_mv 单位万元（= 300 亿），过滤太小的行业
HOT_SECTORS = dict(n=5, top_k=10, recent_days=5, base_days=20, min_float_mv=3_000_000, w_amount=0.7, w_pct=0.3,
                   icon="🔥")

# ---------- 同花顺概念（板块流向「概念」口径 + 热力墙自动补入的热门概念）----------
# 概念清单以同花顺为准，每次构建现取，新出的概念自动进来。只剔除不算「题材」的板块：
# 融资融券 / 沪深股通等资金通道、参股 / 持股类、业绩预告、次新、地域、同花顺自编指数等
CONCEPT_EXCLUDE = {
    "融资融券", "转融券标的", "专精特新", "创投", "人民币贬值受益", "人民币升值受益", "股权转让(并购重组)",
    "高股息精选", "证金持股", "汇金持股", "举牌", "国家大基金持股", "中字头股票", "独角兽概念",
    "一带一路", "西部大开发", "粤港澳大湾区", "京津冀一体化", "长三角一体化", "海峡两岸", "雄安新区", "横琴新区",
    "共同富裕示范区", "新疆振兴", "乡村振兴", "统一大市场", "新型城镇化", "特色小镇", "PPP概念",
}
CONCEPT_EXCLUDE_RE = (r"国企改革|^参股|股通$|预增|预减|预亏|预盈|扭亏|次新|自贸区|自由贸易港|^同花顺|^ST|摘帽|"
                      r"^昨日|破净|MSCI|富时罗素|标普道琼斯")
# days = 概念资金流取最近多少个交易日（每次构建现取，不进历史库；要够轮动热力图的 90 日档）；
# chunk = 每次请求的交易日数（moneyflow_cnt_ths 单次最多 4000 行，概念约 400 个/天）
CONCEPT_FLOW = dict(days=120, chunk=8)
# 热门概念：近 recent_days 日涨幅（复利）与「净流入 ÷ 成分股数」各占一半，按名次打分；
# 成分股数在 [min_members, max_members] 之间才参与（太宽的大概念、太小的冷门概念不进）；
# 先取前 candidates 个查成分股，与已选概念成分重合超过 max_overlap 的跳过，最多选 n 个补进热力墙
HOT_CONCEPTS = dict(n=5, recent_days=5, candidates=12, min_members=8, max_members=600, max_overlap=0.6,
                    w_pct=0.5, w_flow=0.5, icon="🔥")

NEWS_ENABLED = False  # 新闻时间线暂时下线（2026-11-07）：不调用 major_news、页面不显示；改回 True 即恢复
NEWS_DAYS = 7
NEWS_MAX_CALLS = 8  # 单次构建最多调用 major_news 次数；账号限额 40 次/天、30 次/小时，每天 3 次构建需留余量
# 新闻只留影响资金流动性的标题（metrics_liquidity.filter_news）：先按地区分边，再看关键词。
NEWS_KW_DOMESTIC = ["互换便利", "SFISF", "再贷款", "汇金", "平准", "国家队", "降准", "准备金", "降息",
                    "LPR", "MLF", "逆回购", "公开市场", "净投放", "净回笼", "货币政策", "流动性",
                    "特别国债", "专项债", "印花税", "中长期资金"]
NEWS_KW_EXTERNAL = ["美联储", "鲍威尔", "FOMC", "议息", "加息", "降息", "缩表", "扩表", "非农", "CPI",
                    "PCE", "美债", "美元指数", "RRP", "逆回购"]
NEWS_EXCLUDE = ["立案", "处罚", "罚款", "罚单", "刑拘", "黄金", "国资委", "骗取", "金价"]  # 监管处罚、黄金等杂讯
NEWS_US_MARKERS = ["美国", "美联储", "美债", "美元", "美财政部", "鲍威尔", "FOMC", "非农", "华尔街", "RRP"]
NEWS_FOREIGN_MARKERS = ["英国", "英镑", "日本", "日元", "欧洲", "欧元", "欧央行", "捷克",
                        "菲律宾", "韩国", "澳洲", "澳大利亚", "加拿大", "瑞士", "印度"]  # 非美外围：外围只看美国

FRED_SERIES = ["WALCL", "WTREGEN", "RRPONTSYD", "WRESBAL", "DFF", "SOFR", "IORB", "BAMLH0A0HYM2", "NFCI", "DFII10"]
FRED_MACRO_SERIES = ["CPIAUCSL", "PPIFIS", "PAYEMS", "UNRATE"]   # 美国宏观月度序列（迷你走势）
FRED_RELEASES = {"us_cpi": 10, "us_ppi": 46, "us_nfp": 50, "us_unrate": 50}   # FRED release_id：CPI / PPI / Employment Situation
MACRO_SPARK_MONTHS = 24
MAX_CALLS_PER_MIN = 200
# Tushare 全局闸门（tushare_gate.py）：本机所有进程的调用串行；上一个返回后随机等 3–5 秒再发下一个；
# 任意 60 秒内最多 4 次，第 5 次等到下一分钟。降低同一分钟内同一 token 从多个 IP 发出请求的概率（Tushare 限 10 个 IP）
# 固定 IP 的服务器上不怕多 IP，可在环境变量里放开：TUSHARE_MAX_PER_MIN=200、TUSHARE_GAP_SECONDS=0（或 "1,2"）。
# 调用仍然串行；账号本身每分钟 MAX_CALLS_PER_MIN 次的上限由 TushareSource 另外把关
TUSHARE_MAX_PER_MIN = int(_os.environ.get("TUSHARE_MAX_PER_MIN") or 4)
TUSHARE_GAP_SECONDS = tuple(float(x) for x in ((_os.environ.get("TUSHARE_GAP_SECONDS") or "3,5").split(",") * 2)[:2])
DISCLOSURE_MIN = 0.8
SPARK_DAYS = 30
API_MIN_INTERVAL = {"stk_mins": 61}  # 单接口两次调用的最小间隔（秒）；stk_mins 账号限额 1 次/分钟
FX_MIN_TICK_RATIO = 0.25  # fx_daily 最新一根 tick_qty 低于其前 3 根中位数的该比例 → 视为未收完的残缺日线并丢弃

# ---------- 估值·筹码页（只展示，不进流动性打分）----------
# 估值分位（PB）：index_dailybasic 实测这 8 个都有 pb（科创50 自 2020-07-23 起）
VALUE_INDICES = [("000001.SH", "上证指数"), ("399001.SZ", "深证成指"), ("000016.SH", "上证50"),
                 ("000300.SH", "沪深300"), ("000905.SH", "中证500"), ("000852.SH", "中证1000"),
                 ("399006.SZ", "创业板指"), ("000688.SH", "科创50")]
VALUE = dict(pb_years=10, low=30, high=70,                 # 平均分位 <30 偏低，>70 偏高，其余中等
             chips_days=60, chips_step=5, deep=10,         # 套牢盘走势：近 60 个开市日每 5 日取一点；获利盘 <10% 为深度套牢
             trapped_hi=70, trapped_lo=30,                 # 套牢盘 ≥70 偏重，≤30 偏轻
             margin_years=3, buy_ma=5, dd_window=250,      # 融资分位窗口 3 年；买入占比取 5 日均；回落相对近 250 个观测高点
             margin_clean=40, margin_crowd=70)             # 两项分位都 <40 干净，都 >70 拥挤

# ---------- 财经日历（只摆事实；地区由白名单决定，不用 eco_cal 的 country 字段）----------
def _eco(key, region, label, pattern, major, kind="data"):
    return dict(key=key, region=region, label=label, pattern=pattern, major=major, kind=kind)


ECO_CAL_ITEMS = [
    _eco("cn_cpi_yoy", "cn", "CPI 年率", r"^中国CPI年率", True),
    _eco("cn_cpi_mom", "cn", "CPI 月率", r"^中国CPI月率", False),
    _eco("cn_ppi_yoy", "cn", "PPI 年率", r"^中国PPI年率", True),
    _eco("cn_m2", "cn", "M2 年率", r"^中国M2货币供应年率", True),
    _eco("cn_loans", "cn", "新增人民币贷款", r"^中国新增人民币贷款", True),
    _eco("cn_tsf", "cn", "社会融资规模", r"^中国社会融资规模", True),
    _eco("cn_pmi_mfg", "cn", "官方制造业 PMI", r"^中国官方制造业PMI", False),
    _eco("cn_pmi_non", "cn", "官方非制造业 PMI", r"^中国官方非制造业PMI", False),
    _eco("cn_gdp", "cn", "GDP 年率", r"^中国季度GDP年率", True),
    _eco("cn_lpr", "cn", "LPR", r"^中国央行贷款市场报价利率", True),
    _eco("cn_ip", "cn", "工业增加值年率", r"^中国规模以上工业增加值年率", False),
    _eco("cn_retail", "cn", "社零年率", r"^中国社会消费品零售总额年率", False),
    _eco("us_cpi_yoy", "us", "CPI 年率", r"^美国未季调CPI年率", True),
    _eco("us_cpi_mom", "us", "CPI 月率", r"^美国CPI月率", False),
    _eco("us_core_cpi_yoy", "us", "核心 CPI 年率", r"^美国未季调核心CPI年率", False),
    _eco("us_core_cpi_mom", "us", "核心 CPI 月率", r"^美国核心CPI月率", False),
    _eco("us_ppi_yoy", "us", "PPI 年率", r"^美国PPI年率", True),
    _eco("us_ppi_mom", "us", "PPI 月率", r"^美国PPI月率", False),
    _eco("us_nfp", "us", "非农就业人数", r"^美国季调后非农就业人口变动", True),
    _eco("us_unrate", "us", "失业率", r"^美国失业率", False),
    _eco("us_claims", "us", "初请失业金人数", r"^美国初请失业金人数$", False),
    _eco("us_pce_yoy", "us", "PCE 年率", r"^美国PCE物价指数年率", False),
    _eco("us_core_pce_mom", "us", "核心 PCE 月率", r"^美国核心PCE物价指数月率", False),
    _eco("us_gdp", "us", "实际 GDP 年化季率", r"^美国实际GDP年化季率", False),
    _eco("us_fomc_rate", "us", "FOMC 利率决议", r"^美联储利率决议", True, "event"),
    _eco("us_fomc_stmt", "us", "FOMC 货币政策声明", r"^美联储FOMC货币政策声明", False, "event"),
    _eco("us_fomc_presser", "us", "FOMC 新闻发布会", r"^美国联邦公开市场委员会新闻发布会", False, "event"),
    _eco("us_fomc_minutes", "us", "FOMC 会议纪要", r"(FOMC|联邦公开市场委员会).*会议纪要", True, "event"),
    _eco("us_fed_chair", "us", "美联储主席讲话", r"^美联储主席", False, "event"),   # 现任主席，不写人名
    _eco("us_powell", "us", "鲍威尔讲话", r"鲍威尔", False, "event"),
]
del _eco

ECO_CAL_PAST_DAYS = 14        # 每次构建刷新：今天往前
ECO_CAL_FUTURE_DAYS = 60      # 每次构建刷新：今天往后
ECO_CAL_KEEP_DAYS = 182       # 回填目标 + payload 保留：今天往前约 6 个月
ECO_CAL_MAX_CALLS = 30        # 单次构建 eco_cal 调用上限
ECO_CAL_CHUNK_DAYS = {"中国": 31, "美国": 5}   # 按 eco_cal 的 country 参数分段取数（美国 7 天一段实测会碰 100 行上限）
ECO_CAL_ROW_LIMIT = 100       # 接口单次上限；返回正好 100 条视为可能被截断

# 历史数据库（db/sector_flow.csv）：days = 库里保留并发布的交易日数；chunk = 回补时每次请求的交易日数；
# recheck = 只重查最近多少个交易日里的缺口（更早的缺口视为永久缺失，不反复重取）
SECTOR_DB = dict(days=250, chunk=30, recheck=20)


# ---------- 盘中板块 ETF 与强势股分时看板（intraday_tracker.py / 盘中强弱 Tab）----------
def _iet(code, name, bk, stocks):
    return {"code": code, "name": name, "bk": bk, "stocks": stocks}


INTRADAY_ETFS = [
    _iet("512480.SH", "半导体ETF", "BK1036", ["688981.SH", "002371.SZ", "688012.SH", "603501.SH", "688008.SH", "688396.SH"]),
    _iet("588200.SH", "科创芯片", "BK1036", ["688256.SH", "688041.SH", "688981.SH", "688012.SH", "688521.SH", "688008.SH"]),
    _iet("515880.SH", "通信CPO", "BK0448", ["300308.SZ", "300502.SZ", "000063.SZ", "600522.SH", "300394.SZ", "002463.SZ"]),
    _iet("515070.SH", "人工智能", "BK0800", ["002230.SZ", "603019.SH", "300474.SZ", "688111.SH", "000977.SZ", "300418.SZ"]),
    _iet("159998.SZ", "计算机ETF", "BK0735", ["688111.SH", "600588.SH", "300033.SZ", "002410.SZ", "600570.SH", "300496.SZ"]),
    _iet("516010.SH", "游戏传媒", "BK1046", ["300418.SZ", "002555.SZ", "002602.SZ", "300058.SZ", "603444.SH", "002517.SZ"]),
    _iet("562500.SH", "机器人ETF", "BK1090", ["002747.SZ", "300124.SZ", "688017.SH", "002050.SZ", "601689.SH", "300024.SZ"]),
    _iet("515790.SH", "光伏ETF", "BK1031", ["601012.SH", "300274.SZ", "688599.SH", "600438.SH", "002459.SZ", "688223.SH"]),
    _iet("159755.SZ", "电池锂电", "BK1033", ["300750.SZ", "002594.SZ", "300014.SZ", "002460.SZ", "002466.SZ", "603799.SH"]),
    _iet("516160.SH", "新能源", "BK0493", ["300750.SZ", "601012.SH", "300274.SZ", "600900.SH", "601985.SH", "002594.SZ"]),
    _iet("512660.SH", "军工ETF", "BK0480", ["600760.SH", "600893.SH", "000768.SZ", "600150.SH", "002179.SZ", "600372.SH"]),
    _iet("512880.SH", "证券金融", "BK0473", ["300059.SZ", "600030.SH", "601688.SH", "300033.SZ", "601211.SH", "601995.SH"]),
    _iet("512800.SH", "银行ETF", "BK0475", ["600036.SH", "601166.SH", "601398.SH", "601288.SH", "000001.SZ", "600919.SH"]),
    _iet("512690.SH", "酒ETF", "BK0477", ["600519.SH", "000858.SZ", "000568.SZ", "600809.SH", "002304.SZ", "000596.SZ"]),
    _iet("159928.SZ", "消费ETF", "BK0438", ["000858.SZ", "600519.SH", "600887.SH", "002714.SZ", "300498.SZ", "603288.SH"]),
    _iet("512010.SH", "医药ETF", "BK0465", ["600276.SH", "300760.SZ", "603259.SH", "300015.SZ", "000661.SZ", "300122.SZ"]),
    _iet("159992.SZ", "创新药", "BK1106", ["600276.SH", "603259.SH", "688235.SH", "300347.SZ", "002422.SZ", "688331.SH"]),
    _iet("512400.SH", "有色金属", "BK0478", ["601899.SH", "603993.SH", "601600.SH", "000807.SZ", "600362.SH", "002460.SZ"]),
    _iet("518880.SH", "黄金ETF", "BK0732", ["600547.SH", "600489.SH", "601899.SH", "000975.SZ", "002155.SZ", "600988.SH"]),
    _iet("515220.SH", "煤炭ETF", "BK0437", ["601088.SH", "601225.SH", "601898.SH", "600188.SH", "601699.SH", "601001.SH"]),
    _iet("515080.SH", "红利高股息", "BK0428", ["600900.SH", "601088.SH", "601857.SH", "600028.SH", "601006.SH", "600019.SH"]),
    _iet("512200.SH", "房地产", "BK0451", ["001979.SZ", "600048.SH", "000002.SZ", "600383.SH", "600606.SH", "000069.SZ"]),
    _iet("516110.SH", "汽车整车", "BK0481", ["002594.SZ", "601127.SH", "601633.SH", "000625.SZ", "601238.SH", "600104.SH"]),
    _iet("516970.SH", "基建工程", "BK0425", ["601668.SH", "601390.SH", "601186.SH", "601800.SH", "601669.SH", "601618.SH"]),
]
del _iet
