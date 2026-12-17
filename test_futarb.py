#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""個股期貨價差計算的測試(不需連線)。

重點不在「算得出數字」,而在「算不出來的時候不要生一個數字」,
以及「成本真的被扣掉」—— 這兩件事錯了,排行榜會長得很漂亮而且全是假的。
"""
import datetime as dt
import sys

import futarb as fa

fails = []


def check(name, ok, got=None):
    print(("✅ " if ok else "❌ ") + name + ("" if ok else f"  → {got!r}"))
    if not ok:
        fails.append(name)


T = dt.date(2026, 12, 16)

# ---- 1. 到期天數 ----
check("1. 到期天數:'2027/01/20' → 35 天",
      fa.days_to_expiry("2027/01/20", T) == 35, fa.days_to_expiry("2027/01/20", T))
check("1b. 日期格式壞掉 → None(不猜)",
      fa.days_to_expiry("not-a-date", T) is None)
check("1c. 空值 → None", fa.days_to_expiry("", T) is None)

# ---- 2. 合理價:只有資金成本,不扣股利 ----
fv = fa.fair_value(1000.0, 365, carry_rate=0.02)
check("2. 合理價 = 現股×(1+2%×1年) = 1020", abs(fv - 1020.0) < 1e-9, fv)
check("2b. 到期日當天 → 等於現股", abs(fa.fair_value(100.0, 0, 0.02) - 100.0) < 1e-9)
check("2c. 現股價無效 → None", fa.fair_value(0, 30) is None)

# ---- 3. 可執行價差的方向 ----
# 期貨 102/103,現股 100/101
g = fa.executable(fut_bid=102, fut_ask=103, spot_bid=100, spot_ask=101)
check("3. 賣期貨腿 = 期貨委買 102 − 現股委賣 101 = 1",
      abs(g["sell_fut"] - 1) < 1e-9, g["sell_fut"])
check("3b. 買期貨腿 = 現股委買 100 − 期貨委賣 103 = −3",
      abs(g["buy_fut"] - (-3)) < 1e-9, g["buy_fut"])

# ---- 4. 缺報價不可用成交價頂替 ----
g2 = fa.executable(fut_bid=None, fut_ask=103, spot_bid=100, spot_ask=101)
check("4. 期貨無委買 → 賣期貨腿 None(不用成交價近似)",
      g2["sell_fut"] is None and g2["buy_fut"] is not None, g2)
g3 = fa.executable(fut_bid=0, fut_ask=0, spot_bid=0, spot_ask=0)
check("4b. 全部 0(無報價)→ 兩腿都 None",
      g3["sell_fut"] is None and g3["buy_fut"] is None, g3)

# ---- 5. 成本:證交稅必須在裡面 ----
c = fa.round_trip_cost(100.0, 101.0, 2000, "sell_fut")
tax = 100.0 * 2000 * fa.STOCK_TAX_SELL
check("5. 來回成本 > 現股賣出證交稅", c > tax, (c, tax))
c_buy = fa.round_trip_cost(100.0, 101.0, 2000, "buy_fut", days=30)
check("5b. 買期貨腿(需借券)成本更高", c_buy > c, (c_buy, c))
check("5c. 買期貨腿沒給天數 → None(借券成本算不出來)",
      fa.round_trip_cost(100.0, 101.0, 2000, "buy_fut") is None)

# ---- 6. 真實數量級:1500 元的股票、5 元正價差,扣完成本是負的 ----
row = fa.analyse({
    "contract": {"underlying_code": "2330", "name": "台積電期",
                 "code": "CDFA7", "delivery_date": "2027/01/20",
                 "lot_size": 2000},
    "spot": {"price": 1500.0, "bid": 1499.0, "ask": 1500.0,
             "volume": 25000},
    "fut":  {"price": 1505.0, "bid": 1504.0, "ask": 1506.0,
             "volume": 800, "open_interest": 12000},
}, today=T)
sf = row["legs"]["sell_fut"]
check("6. 毛價差 = 1504 − 1500 = 4", abs(sf["gross"] - 4.0) < 1e-9, sf["gross"])
check("6b. 成本 > 毛價差 → 淨值為負(0.3% 證交稅就 4.5 元)",
      sf["net"] < 0 and not sf["executable"], sf)
check("6c. 相對合理價仍算得出偏離",
      row["mispricing"] is not None and row["mispricing_pct"] is not None, row["mispricing"])

# ---- 7. 年化 ----
check("7. 天數 0 → 年化 None(不可除以零)",
      fa.annualised(1.0, 100.0, 0) is None)
a = fa.annualised(1.0, 100.0, 365)
check("7b. 1/100 持有一年 → 年化 1%", abs(a - 0.01) < 1e-9, a)

# ---- 8. 缺五檔時整列的行為 ----
row2 = fa.analyse({
    "contract": {"underlying_code": "9999", "code": "XXX", "days": 30,
                 "lot_size": 2000},
    "spot": {"price": 50.0, "bid": None, "ask": None},
    "fut":  {"price": 51.0, "bid": None, "ask": None, "volume": 3},
}, today=T)
check("8. 沒有五檔 → 兩腿 net 皆 None 且 executable=False",
      all(row2["legs"][d]["net"] is None and not row2["legs"][d]["executable"]
          for d in ("sell_fut", "buy_fut")), row2["legs"])
check("8b. 沒有可執行價差 → 分數 None(不是 0 分)",
      row2["score"] is None, row2["score"])

# ---- 9. 逆價差一律標示需要借券 ----
check("9. buy_fut 腿永遠標 needs_borrow",
      row["legs"]["buy_fut"]["needs_borrow"] is True
      and row2["legs"]["buy_fut"]["needs_borrow"] is True)

# ---- 10. 分數上下限 ----
big = fa.score({"legs": {"sell_fut": {"annualised": 5.0}}, "days": 60,
                "fut_volume": 10 ** 6, "open_interest": 10 ** 6,
                "fut_bid": 100.0, "fut_ask": 100.1, "spot_px": 100.0})
check("10. 年化再高也不超過 100 分", big is not None and big <= 100.0, big)
check("10b. 缺成交量 → 分數 None",
      fa.score({"legs": {"sell_fut": {"annualised": 0.1}}, "days": 30,
                "fut_volume": None, "spot_px": 100.0}) is None)

# ---- 11. 分數不可因為有沒有未平倉量而改變(盤中根本拿不到 OI)----
base = {"legs": {"sell_fut": {"annualised": 0.05}}, "days": 30,
        "fut_volume": 500, "fut_bid": 99.9, "fut_ask": 100.0, "spot_px": 100.0}
with_oi = dict(base, open_interest=50000)
check("11. 有無 open_interest 的分數必須相同(否則兩種列不可比)",
      fa.score(base) == fa.score(with_oi), (fa.score(base), fa.score(with_oi)))

# ---- 12. 連續代號要被認出來 ----
check("12. CDFR1 / CDFR2 是連續代號",
      fa.is_continuous_alias("CDFR1") and fa.is_continuous_alias("CDFR2"))
check("12b. CDFL6 / CDFA7 是實際月份合約",
      not fa.is_continuous_alias("CDFL6") and not fa.is_continuous_alias("CDFA7"))


# ---- 13. 合約正規化(欄位名稱照實測的 contracts v2)----
class FakeCt:
    code = "CDFL6"; root = "CDF"; name = "台積電期貨 202612"
    underlying_code = "2330"; underlying_kind = "S"; spec_kind = "stock_fut"
    contract_size = 2000.0; multiplier = 2000.0
    delivery_date = dt.date(2026, 12, 16); delivery_month = "202612"
    reference = 1999.0; limit_up = 2198.0; limit_down = 1800.0


n = fa.normalise_contract(FakeCt())
check("13. 正規化取得標的、口數與到期日",
      n["underlying_code"] == "2330" and n["lot_size"] == 2000
      and n["delivery_date"] == dt.date(2026, 12, 16) and n["is_mini"] is False, n)


class MiniCt(FakeCt):
    code = "QFFL6"; root = "QFF"; name = "小型台積電期貨 202612"
    contract_size = 100.0; multiplier = 100.0


check("13b. 小型股期要被標成 is_mini",
      fa.normalise_contract(MiniCt())["is_mini"] is True)

# ---- 14. 只認個股期貨 ----
check("14. stock_fut + 數字標的 → 是個股期貨", fa.is_stock_future(FakeCt()))


class OilCt(FakeCt):
    code = "BRFL6"; name = "布蘭特原油期貨 202612"
    spec_kind = "commodity_fut"; underlying_code = ""


check("14b. 布蘭特原油期貨 → 不是個股期貨(靠 spec_kind,不是名稱比對)",
      not fa.is_stock_future(OilCt()))

# ---- 15. 到期日是 date 物件也要能算天數 ----
check("15. delivery_date 為 date 物件 → 天數算得出來",
      fa.days_to_expiry(dt.date(2027, 1, 20), T) == 35,
      fa.days_to_expiry(dt.date(2027, 1, 20), T))

# ---- 16. 現股收盤後不可把價差標成「可執行」 ----
# 個股期貨有盤後交易時段,現股 13:30 收盤。實測 2026-12-16 16:18 的快照裡
# 2330 現股停在 2020、期貨報 2034/2035,淨價差 6.1 元、年化 3.2% ——
# 數字沒錯,但現股已經收盤三小時,那不是能成交的套利。
pair = {
    "contract": {"underlying_code": "2330", "name": "台積電期貨 202701",
                 "code": "CDFA7", "delivery_date": dt.date(2027, 1, 20),
                 "lot_size": 2000},
    "spot": {"price": 2020.0, "bid": 2015.0, "ask": 2020.0},
    "fut":  {"price": 2035.0, "bid": 2034.0, "ask": 2035.0, "volume": 43454},
}
live = fa.analyse(pair, today=T, spot_live=True)
closed = fa.analyse(pair, today=T, spot_live=False)
check("16. 盤中:淨價差為正 → executable=True",
      live["legs"]["sell_fut"]["net"] > 0
      and live["legs"]["sell_fut"]["executable"] is True,
      live["legs"]["sell_fut"])
check("16b. 收盤後:同樣的數字,但 executable 必須是 False",
      closed["legs"]["sell_fut"]["net"] == live["legs"]["sell_fut"]["net"]
      and closed["legs"]["sell_fut"]["executable"] is False,
      closed["legs"]["sell_fut"])
check("16c. 列上要標 spot_live,畫面才能說清楚",
      live["spot_live"] is True and closed["spot_live"] is False)

# ---- 17. 交易時段判斷 ----
check("17. 週三 10:30 → 現股在交易",
      fa.spot_is_live(dt.datetime(2026, 12, 16, 10, 30)))
check("17b. 週三 16:18(期貨盤後)→ 現股不在交易",
      not fa.spot_is_live(dt.datetime(2026, 12, 16, 16, 18)))
check("17c. 週六 10:30 → 不在交易",
      not fa.spot_is_live(dt.datetime(2026, 12, 19, 10, 30)))

# ---- 18. 口數要用合約自己的規格,不是標準口 2,000 股 ----
# 小型股期 1 口 = 100 股。用 STD_LOT 數會算成 0.05 口,每口 20 元的期貨
# 手續費被低估 20 倍。實測真實快照:2360 小型(現股 930)的淨價差會從
# +0.357 變成 -0.023 —— 一個「機會」其實是賠的。
c_mini = fa.round_trip_cost(23.0, 23.35, 100, "sell_fut", lot_size=100)
c_bug  = fa.round_trip_cost(23.0, 23.35, 100, "sell_fut")   # 沒給 lot_size → 退回 STD_LOT
check("18. 小型合約 100 股 = 1 口,期貨手續費不可被攤成 0.05 口",
      c_mini - c_bug > 1.9 * fa.FUT_FEE_PER_LOT * 0.9, (c_mini, c_bug))

mini_row = fa.analyse({
    "contract": {"underlying_code": "1101", "code": "QAAA7", "days": 35,
                 "lot_size": 100, "is_mini": True},
    "spot": {"price": 23.0, "bid": 22.95, "ask": 23.0},
    "fut":  {"price": 23.35, "bid": 23.3, "ask": 23.4, "volume": 600},
}, today=T, spot_live=True)
std_row = fa.analyse({
    "contract": {"underlying_code": "1101", "code": "CAAA7", "days": 35,
                 "lot_size": 2000, "is_mini": False},
    "spot": {"price": 23.0, "bid": 22.95, "ask": 23.0},
    "fut":  {"price": 23.35, "bid": 23.3, "ask": 23.4, "volume": 600},
}, today=T, spot_live=True)
check("18b. 同一檔同樣報價,小型每股成本必須高於標準(固定費用攤得少)",
      mini_row["legs"]["sell_fut"]["cost"] > std_row["legs"]["sell_fut"]["cost"],
      (mini_row["legs"]["sell_fut"]["cost"], std_row["legs"]["sell_fut"]["cost"]))

# ---- 19. ETF 期貨也要收,規格不對的要擋 ----
class EtfCt(FakeCt):
    code = "NYFA7"; name = "元大台灣50期貨 202701"
    underlying_code = "0050"; underlying_kind = "E"; spec_kind = "etf_fut"


check("19. ETF 期貨(0050)要收 —— 標的一樣是可買賣的現貨",
      fa.is_stock_future(EtfCt()))


# 除權/減資後交易所會調整契約股數。實測存在 2,020(台新新光金)、2,050(彰銀)、
# 1,500(瑞儀)、1,880(信昌電)、2,200(神達)、298(小型緯穎)、2,384(智通)。
# 只認 2,000/100 會把這些可以交易的契約整批靜默剔除。
class AdjustedCt(FakeCt):
    code = "CM1A7"; name = "台新新光金期貨 202701"
    underlying_code = "2887"; contract_size = 2020.0; multiplier = 2020.0


check("19b. 除權調整過的契約(2,020 股)要收,不可因為規格非標準就剔除",
      fa.has_valid_lot_size(AdjustedCt())
      and fa.has_valid_lot_size(FakeCt()) and fa.has_valid_lot_size(MiniCt()))
check("19c. 但要標示它被調整過",
      fa.is_adjusted_contract(2020) and fa.is_adjusted_contract(298)
      and not fa.is_adjusted_contract(2000) and not fa.is_adjusted_contract(100))
check("19d. 正規化要帶出 is_adjusted,且 2,020 股不算小型",
      fa.normalise_contract(AdjustedCt())["is_adjusted"] is True
      and fa.normalise_contract(AdjustedCt())["is_mini"] is False,
      fa.normalise_contract(AdjustedCt()))


class HugeSize(FakeCt):
    contract_size = 999999.0; multiplier = 999999.0


check("19e. 離譜的股數仍要擋(資料有問題)", not fa.has_valid_lot_size(HugeSize()))

# ---- 20. 結算價:snapshots 不回,要從合約的 reference 來 ----
# 實測 CDFL6:reference=1999、limit_up=2198、limit_down=1800
#   1999×1.1=2198.9 → 2198;1999×0.9=1799.1 → 1800。對得上。
# 期貨的漲跌幅是相對結算價,不是相對前一日收盤。
r_set = fa.analyse({
    "contract": {"underlying_code": "2330", "code": "CDFL6", "days": 35,
                 "lot_size": 2000, "reference": 1999.0,
                 "limit_up": 2198.0, "limit_down": 1800.0},
    "spot": {"price": 2020.0, "bid": 2015.0, "ask": 2020.0},
    "fut": {"price": 2035.0, "bid": 2034.0, "ask": 2035.0, "volume": 1000},
}, today=T, spot_live=True)
check("20. 結算價來自合約 reference",
      r_set["settle_px"] == 1999.0, r_set["settle_px"])
check("20b. 漲跌停一併帶出(距漲跌停才算得出來)",
      r_set["limit_up"] == 2198.0 and r_set["limit_down"] == 1800.0)
check("20c. 期貨漲跌幅以結算價為基準,不是前一日收盤",
      abs(r_set["settle_chg_pct"] - (2035.0 - 1999.0) / 1999.0) < 1e-12,
      r_set["settle_chg_pct"])

r_nos = fa.analyse({
    "contract": {"underlying_code": "9999", "code": "X", "days": 30,
                 "lot_size": 2000},
    "spot": {"price": 50.0, "bid": 49.9, "ask": 50.0},
    "fut": {"price": 51.0, "bid": 50.9, "ask": 51.0, "volume": 100},
}, today=T, spot_live=True)
check("20d. 合約沒有 reference → 結算價與漲跌幅都是 None,不可用收盤價頂替",
      r_nos["settle_px"] is None and r_nos["settle_chg_pct"] is None, r_nos["settle_px"])

print()
if fails:
    print(f"❌ {len(fails)} 項失敗:{fails}")
    sys.exit(1)
print("✅ 全部通過")
