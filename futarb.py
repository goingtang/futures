#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""個股期貨 ↔ 現股價差分析:可執行價差、成本、年化、機會分數。

這支只放「不需要連線就能算、也就能測」的純函式。抓行情在 futfeed.py。

為什麼不看成交價價差
--------------------
期貨成交價減現股成交價是「歷史」,不是你能成交的價格。個股期貨常常掛單很薄,
買賣價差本身就比理論價差大 —— 用成交價排序會把一堆「看得到吃不到」的標的
排在最前面。所以這裡一律用可執行的那一邊:
    正價差(期貨貴)→ 賣期貨用期貨委買價、買現股用現股委賣價
    逆價差(期貨便宜)→ 買期貨用期貨委賣價、賣現股用現股委買價

為什麼逆價差對散戶多半不是機會
------------------------------
逆價差要「買期貨 + 賣現股」才賺得到,而賣現股需要先借到券。借券有成本、
常常借不到,而且會被回補。所以逆價差一律標 needs_borrow,不可和正價差
放在同一個排行裡比大小。

成本為什麼會吃掉大部分價差
--------------------------
現股賣出要付 0.3% 證交稅,這一項通常就比合理價差大。個股期貨的合理價差
本來就只有資金成本那麼大(交易所在除息時會調整契約,所以不像台指期要先
扣股利),所以「價差 3%」這種數字幾乎一定是資料有問題或流動性極差,
不是機會。
"""
import datetime as dt
import math
import os

# ---- 契約規格 ----
STD_LOT  = int(os.environ.get("FUT_STD_LOT", "2000"))    # 股票期貨 1 口 = 2,000 股
MINI_LOT = int(os.environ.get("FUT_MINI_LOT", "100"))    # 小型股票期貨 1 口 = 100 股

# ---- 成本參數(可用環境變數覆寫成自己的費率)----
STOCK_FEE_RATE  = float(os.environ.get("STOCK_FEE_RATE", "0.001425"))
STOCK_FEE_DISC  = float(os.environ.get("STOCK_FEE_DISCOUNT", "0.3"))   # 手續費折數
STOCK_FEE_MIN   = float(os.environ.get("STOCK_FEE_MIN", "20"))         # 每筆最低手續費
STOCK_TAX_SELL  = float(os.environ.get("STOCK_TAX_SELL", "0.003"))     # 賣出證交稅
FUT_FEE_PER_LOT = float(os.environ.get("FUT_FEE_PER_LOT", "20"))       # 期貨手續費(單邊/口)
FUT_TAX_RATE    = float(os.environ.get("FUT_TAX_RATE", "0.00002"))     # 期交稅(單邊)
BORROW_RATE     = float(os.environ.get("BORROW_RATE", "0.04"))         # 借券年化成本
CARRY_RATE      = float(os.environ.get("CARRY_RATE", "0.02"))          # 資金成本年化


def days_to_expiry(delivery_date, today=None):
    """到期天數(日曆天)。delivery_date 可為 'YYYY/MM/DD' 或 date。"""
    if delivery_date in (None, ""):
        return None
    if isinstance(delivery_date, str):
        txt = delivery_date.strip().replace("-", "/")
        try:
            y, m, d = (int(x) for x in txt.split("/")[:3])
            delivery_date = dt.date(y, m, d)
        except Exception:
            return None
    today = today or dt.date.today()
    return (delivery_date - today).days


def fair_value(spot, days, carry_rate=None, div_amount=0.0):
    """個股期貨合理價 = 現股 × (1 + 資金成本 × 年化比例) − 預期股利。

    交易所在除息時會調整個股期貨契約,所以預設 div_amount=0(股利已被補償)。
    若某一檔在到期前除息而該調整不適用,就要自己把金額填進 div_amount ——
    這個假設錯了,合理價會整個偏掉,而畫面上看起來完全正常。
    """
    if spot is None or spot <= 0 or days is None or days < 0:
        return None
    r = CARRY_RATE if carry_rate is None else carry_rate
    return spot * (1.0 + r * days / 365.0) - div_amount


def _stock_fee(value):
    """現股單邊手續費(含折數與最低收費)。"""
    return max(value * STOCK_FEE_RATE * STOCK_FEE_DISC, STOCK_FEE_MIN)


def round_trip_cost(spot_px, fut_px, shares, direction, days=None, lot_size=None):
    """一趟完整來回的總成本(元),不是每股。

    direction='sell_fut' → 買現股 + 賣期貨,到期時賣現股 + 期貨結算
    direction='buy_fut'  → 買期貨 + 賣現股(需借券),到期時買回現股 + 期貨結算
    """
    if None in (spot_px, fut_px) or spot_px <= 0 or fut_px <= 0 or shares <= 0:
        return None
    # 口數要用「這口合約自己的規格」算,不是標準口 2,000 股。
    # 小型股期 1 口 = 100 股,用 STD_LOT 會算成 0.05 口,每口 20 元的期貨
    # 手續費被低估 20 倍 —— 在低價股上足以讓淨價差從負的變成正的。
    lots = shares / float(lot_size or STD_LOT)
    stock_value = spot_px * shares
    fut_value = fut_px * shares

    # 期貨:兩邊各一次手續費與期交稅
    fut_cost = 2 * (FUT_FEE_PER_LOT * lots + fut_value * FUT_TAX_RATE)
    # 現股:買一次賣一次手續費,賣出時一次證交稅
    stock_cost = 2 * _stock_fee(stock_value) + stock_value * STOCK_TAX_SELL

    total = fut_cost + stock_cost
    if direction == "buy_fut":
        # 賣現股要先借券,成本按持有天數計
        if days is None:
            return None
        total += stock_value * BORROW_RATE * max(days, 0) / 365.0
    elif direction != "sell_fut":
        raise ValueError(f"direction 只能是 sell_fut 或 buy_fut,收到 {direction!r}")
    return total


def executable(fut_bid, fut_ask, spot_bid, spot_ask):
    """兩個方向各自「現在就能成交」的毛價差(每股,元)。

    回傳 {'sell_fut': 毛價差, 'buy_fut': 毛價差},任一邊報價缺失則該邊為 None。
    刻意不用成交價代替:缺五檔就是算不出可執行價差,補一個近似值只會讓
    畫面上多出一個看起來能做、實際上做不到的機會。
    """
    def ok(*xs):
        return all(x is not None and x > 0 for x in xs)
    return {
        # 期貨貴:用期貨委買價賣出期貨,用現股委賣價買進現股
        "sell_fut": (fut_bid - spot_ask) if ok(fut_bid, spot_ask) else None,
        # 期貨便宜:用期貨委賣價買進期貨,用現股委買價賣出現股
        "buy_fut": (spot_bid - fut_ask) if ok(spot_bid, fut_ask) else None,
    }


def annualised(net, spot_px, days):
    """把一趟的淨報酬換算年化。days<=0 或現股價無效則回 None。"""
    if net is None or spot_px in (None, 0) or days is None or days <= 0:
        return None
    return (net / spot_px) * 365.0 / days


SPOT_OPEN  = dt.time(9, 0)
SPOT_CLOSE = dt.time(13, 30)


def spot_is_live(now=None):
    """現股是否在交易中(台北時間 09:00~13:30 的交易日)。

    為什麼非判斷不可:個股期貨有盤後交易時段(15:00 以後),現股 13:30 就收盤。
    收盤後抓到的「價差」裡有一部分只是 13:30 之後期貨自己走掉的幅度 ——
    那不是你能成交的套利,因為現股那一腿根本沒開。

    實測:2026-12-16 16:18 抓到的快照裡,2330 現股停在 2020、期貨報 2034/2035,
    算出來「淨價差 6.1 元、年化 3.2%」看起來完全合理,但現股已經收盤三小時了。
    """
    now = now or dt.datetime.now()
    if now.weekday() >= 5:
        return False
    return SPOT_OPEN <= now.time() <= SPOT_CLOSE


def analyse(pair, today=None, spot_live=True):
    """把一組 {現股報價, 期貨報價, 合約資訊} 算成完整的價差分析。

    輸入缺什麼就讓對應欄位是 None,絕不用近似值頂替 —— 這張表是拿來決定
    要不要下單的,一個補出來的數字比一個空格危險得多。
    """
    spot, fut, ct = pair.get("spot") or {}, pair.get("fut") or {}, pair.get("contract") or {}
    shares = int(ct.get("lot_size") or STD_LOT)
    days = ct.get("days") if ct.get("days") is not None else \
        days_to_expiry(ct.get("delivery_date"), today)

    s_px, f_px = spot.get("price"), fut.get("price")
    fv = fair_value(s_px, days)
    gross = executable(fut.get("bid"), fut.get("ask"), spot.get("bid"), spot.get("ask"))

    out = {
        "code": ct.get("underlying_code"),
        "name": ct.get("name"),
        "fut_code": ct.get("code"),
        "days": days,
        "lot_size": shares,
        "is_mini": bool(ct.get("is_mini")),
        "is_adjusted": bool(ct.get("is_adjusted")),
        "spot_px": s_px, "fut_px": f_px,
        "spot_bid": spot.get("bid"), "spot_ask": spot.get("ask"),
        "fut_bid": fut.get("bid"), "fut_ask": fut.get("ask"),
        "fut_volume": fut.get("volume"),
        # 前一交易日結算價。snapshots() 不回這個欄位,但合約物件上有
        # (reference)—— 期貨的漲跌停與漲跌幅都是以它為基準,不是以前一日收盤。
        # 驗算:CDFL6 reference=1999、limit_up=2198、limit_down=1800,
        #       1999×1.1=2198.9、1999×0.9=1799.1,對得上。
        "settle_px": ct.get("reference"),
        "limit_up": ct.get("limit_up"),
        "limit_down": ct.get("limit_down"),
        "open_interest": fut.get("open_interest"),
        "fair_value": fv,
        # 參考用的「成交價價差」,只為了和別的網站對得上,排序不會用它
        "quote_basis": (f_px - s_px) if (f_px and s_px) else None,
        "quote_basis_pct": ((f_px - s_px) / s_px) if (f_px and s_px) else None,
        # 相對合理價的偏離 —— 這才是「貴/便宜」該看的
        "mispricing": (f_px - fv) if (f_px and fv) else None,
        "mispricing_pct": ((f_px - fv) / fv) if (f_px and fv) else None,
        # 期貨相對結算價的漲跌幅 —— 這才是期貨自己的漲跌幅定義
        "settle_chg_pct": ((f_px - ct["reference"]) / ct["reference"])
                          if (f_px and ct.get("reference")) else None,
        "legs": {},
        "spot_live": bool(spot_live),
    }

    for d in ("sell_fut", "buy_fut"):
        g = gross[d]
        if g is None or s_px is None or f_px is None:
            out["legs"][d] = {"gross": g, "cost": None, "net": None,
                              "net_pct": None, "annualised": None,
                              "executable": False,
                              "needs_borrow": d == "buy_fut"}
            continue
        cost_total = round_trip_cost(s_px, f_px, shares, d, days,
                                     lot_size=shares)
        cost_ps = (cost_total / shares) if cost_total is not None else None
        net = (g - cost_ps) if cost_ps is not None else None
        out["legs"][d] = {
            "gross": g,
            "cost": cost_ps,
            "net": net,
            "net_pct": (net / s_px) if (net is not None and s_px) else None,
            "annualised": annualised(net, s_px, days),
            # 現股沒開盤就不是「可執行」—— 數字算得出來,但做不到
            "executable": net is not None and net > 0 and spot_live,
            "needs_borrow": d == "buy_fut",
        }
    out["score"] = score(out)
    return out


def score(row):
    """機會分數 0~100。資料不足回 None —— 不給「因為缺資料所以偏低」的分數。

    成分:淨價差年化 40、期貨成交量 25、買賣價差寬度 25、到期天數 10

    為什麼沒有未平倉量
    ------------------
    原本設計把 OI 算進去,但實測 snapshots() 對期貨合約不回 open_interest
    (欄位只有買賣價量、成交量、昨量、開高低、漲跌幅、均價、量比)。
    OI 只有交易所的盤後檔案才有。

    那就不能放進盤中分數:有 OI 的列和沒 OI 的列會落在不同的滿分尺度上,
    排行榜照樣排得出來、看起來也正常,但兩種列根本不可比 —— 這種錯誤最難發現。
    真要用 OI,得另外抓盤後檔案並明確標示它是昨天的數字。
    """
    leg = (row.get("legs") or {}).get("sell_fut") or {}
    ann, days = leg.get("annualised"), row.get("days")
    vol = row.get("fut_volume")
    f_bid, f_ask, s_px = row.get("fut_bid"), row.get("fut_ask"), row.get("spot_px")
    if ann is None or days is None or vol is None or not s_px:
        return None

    pts = 0.0
    pts += 40.0 * min(max(ann, 0) / 0.10, 1.0)              # 年化 10% 給滿
    pts += 25.0 * min(math.log10(max(vol, 1)) / 3.0, 1.0)    # 1,000 口給滿
    if f_bid and f_ask and f_ask > f_bid:
        width = (f_ask - f_bid) / s_px
        pts += 25.0 * min(max(0.0, 1 - width / 0.01), 1.0)   # 價差 >1% 給 0
    pts += 10.0 * min(max(days, 0) / 30.0, 1.0)              # 太近到期扣分
    return round(pts, 1)


# 連續代號:R1=近月、R2=次月,和實際到期月的合約重複。
# 不濾掉的話同一口合約會用兩個代號在排行裡各出現一次。
CONTINUOUS_SUFFIX = ("R1", "R2")


def is_continuous_alias(code):
    return bool(code) and str(code)[-2:] in CONTINUOUS_SUFFIX


def normalise_contract(ct):
    """把 Shioaji 的期貨合約物件轉成這支程式用的 dict。

    實測欄位(2026-12 contracts v2):code / root / underlying_code /
    underlying_kind='S' / spec_kind='stock_fut' / contract_size / multiplier /
    delivery_date(date 物件)/ delivery_month / limit_up / limit_down /
    reference / tick / size_unit='shares'
    """
    g = lambda k, d=None: getattr(ct, k, d)
    size = g("contract_size") or g("multiplier") or STD_LOT
    return {
        "code": g("code"),
        "root": g("root"),
        "name": g("name"),
        "underlying_code": str(g("underlying_code") or ""),
        "delivery_date": g("delivery_date"),
        "delivery_month": g("delivery_month"),
        "lot_size": int(size),
        "is_mini": int(size) < STD_LOT,
        "is_adjusted": is_adjusted_contract(size),
        "reference": g("reference"),
        "limit_up": g("limit_up"),
        "limit_down": g("limit_down"),
    }


def is_stock_future(ct):
    """認個股期貨與 ETF 期貨:看 spec_kind 與標的種類,不看代號或名稱。

    用 spec_kind 而不是「代號開頭」或「名稱含『期貨』」—— 代號規則會變,
    名稱比對會把生技期貨、布蘭特原油期貨之類的也掃進來。

    ETF 期貨(元大台灣50 等)也收:標的一樣是可買賣的現貨,價差邏輯完全相同。
    契約規格一樣是 2,000 股 / 小型 100 股,所以同一套成本模型適用。
    """
    spec = str(getattr(ct, "spec_kind", "") or "").lower()
    kind = str(getattr(ct, "underlying_kind", "") or "").upper()
    uc = str(getattr(ct, "underlying_code", "") or "")
    if not uc or not uc[0].isdigit():
        return False
    if spec:
        return "stock" in spec or "etf" in spec
    return kind in ("S", "E", "STOCK", "ETF")


# 契約股數的合理範圍。不可只認 2,000/100 ——
# 標的除權或減資時交易所會調整契約,實測存在 2,020(台新新光金)、2,050(彰銀)、
# 1,500(瑞儀)、1,880(信昌電)、2,200(神達)、298(小型緯穎)、2,384(智通) 等規格。
# 只認標準規格會把這些「已調整」的契約整批靜默剔除,而它們是真的可以交易的。
# 成本模型本來就用合約自己的 lot_size 算口數,任何股數都適用。
LOT_SIZE_RANGE = (1, 10000)
STANDARD_LOT_SIZES = (STD_LOT, MINI_LOT)


def has_valid_lot_size(ct):
    size = getattr(ct, "contract_size", None) or getattr(ct, "multiplier", None)
    try:
        size = float(size)
    except (TypeError, ValueError):
        return False
    return LOT_SIZE_RANGE[0] <= size <= LOT_SIZE_RANGE[1]


def is_adjusted_contract(lot_size):
    """契約股數不是標準規格 → 交易所因除權/減資調整過。

    這件事要讓使用者看到:調整過的契約無法用整張現股完全對沖
    (2,020 股要 50 口才湊得出整張),而且歷史價格序列在調整點會有跳空。
    """
    try:
        return int(lot_size) not in STANDARD_LOT_SIZES
    except (TypeError, ValueError):
        return False
