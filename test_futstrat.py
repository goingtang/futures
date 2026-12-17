#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略建議的測試(不連線)。重點是「該擋的有沒有擋下來」。"""
import datetime as dt
import sys

import futarb as fa
import futstrat as fs

fails = []


def check(name, ok, got=None):
    print(("✅ " if ok else "❌ ") + name + ("" if ok else f"  → {got!r}"))
    if not ok:
        fails.append(name)


T = dt.date(2026, 12, 16)


def row(lot=2000, spot=100.0, fut=101.5, vol=5000, days=35, live=True,
        sbid=None, sask=None, fbid=None, fask=None):
    return fa.analyse({
        "contract": {"underlying_code": "9999", "code": "XXXA7", "days": days,
                     "lot_size": lot, "is_mini": lot != 2000},
        "spot": {"price": spot, "bid": sbid if sbid is not None else spot - 0.5,
                 "ask": sask if sask is not None else spot},
        "fut": {"price": fut, "bid": fbid if fbid is not None else fut - 0.5,
                "ask": fask if fask is not None else fut, "volume": vol},
    }, today=T, spot_live=live)


# ---- 1. 整股對沖的最小口數 ----
check("1. 標準口 2,000 股 → 1 口就是整股", fs.min_units_for_round_lot(2000) == 1)
check("1b. 小型 100 股 → 10 口才等於 1 張",
      fs.min_units_for_round_lot(100) == 10, fs.min_units_for_round_lot(100))

# ---- 2. 小型合約必須警告零股,並給出整股規模 ----
s_mini = fs.suggest(row(lot=100, spot=100.0, fut=102.0))
check("2. 小型合約要提醒零股",
      any("零股" in c for c in s_mini["cautions"]), s_mini["cautions"])
check("2b. 建議規模直接給到整股(10 口 = 1,000 股)",
      s_mini["size"]["fut_lots"] == 10 and s_mini["size"]["spot_shares"] == 1000
      and s_mini["size"]["is_odd_lot"] is False, s_mini["size"])

# ---- 3. 淨價差為負一律不建議 ----
s_neg = fs.suggest(row(spot=100.0, fut=100.1))
check("3. 扣成本後為負 → 不建議,且說得出原因",
      s_neg["verdict"] == "不建議"
      and any("賠的" in b for b in s_neg["blockers"]), s_neg)

# ---- 4. 現股收盤後不可給可執行建議 ----
s_closed = fs.suggest(row(spot=100.0, fut=103.0, live=False))
check("4. 現股收盤 → 不建議",
      s_closed["verdict"] == "不建議"
      and any("收盤" in b for b in s_closed["blockers"]), s_closed["blockers"])

# ---- 5. 流動性與到期天數的門檻 ----
check("5. 期貨成交量不足 → 擋下",
      any("成交量" in b for b in fs.suggest(row(fut=103.0, vol=3))["blockers"]))
check("5b. 快到期 → 擋下",
      any("到期" in b for b in fs.suggest(row(fut=103.0, days=2))["blockers"]))

# ---- 6. 逆價差永遠要講借券 ----
s_rev = fs.suggest(row(spot=100.0, fut=97.0), direction="buy_fut")
check("6. 逆價差 → 一定提到借券,且不是只當成本",
      any("借券" in b for b in s_rev["blockers"]), s_rev["blockers"])

# ---- 7. 可執行時要給得出下單內容與資金需求 ----
s_ok = fs.suggest(row(spot=100.0, fut=104.0, vol=8000))
check("7. 可執行 → 兩腿下單都列出來",
      len(s_ok["orders"]) == 2
      and {o["leg"] for o in s_ok["orders"]} == {"期貨", "現股"}, s_ok["orders"])
check("7b. 資金需求 = 現股價金 + 期貨保證金",
      abs(s_ok["economics"]["capital"]
          - s_ok["economics"]["spot_cash"]
          - s_ok["economics"]["fut_margin"]) < 1e-6, s_ok["economics"])
check("7c. 保證金率必須標示成假設值",
      s_ok["economics"]["margin_rate_assumed"] == fs.MARGIN_RATE
      and any("期交所" in r for r in s_ok["risks"]), s_ok["risks"])
check("7d. 風險第一條就是保證金追繳",
      "保證金追繳" in s_ok["risks"][0], s_ok["risks"][0])

# ---- 8. 資金上限 ----
small = fs.suggest(row(spot=100.0, fut=104.0, vol=8000), max_capital=1000)
check("8. 資金不足最小規模 → 擋下並說出需要多少",
      any("超過你設定" in b for b in small["blockers"]), small["blockers"])
big = fs.suggest(row(spot=100.0, fut=104.0, vol=8000), max_capital=10_000_000)
check("8b. 資金充足 → 口數放大",
      big["size"]["fut_lots"] > 1, big["size"])

# ---- 9. 資料不足不可給建議 ----
r_nil = fa.analyse({"contract": {"underlying_code": "1", "code": "A", "days": 30,
                                 "lot_size": 2000},
                    "spot": {"price": 50.0, "bid": None, "ask": None},
                    "fut": {"price": 51.0, "bid": None, "ask": None, "volume": 10}},
                   today=T)
check("9. 缺五檔 → verdict 是「資料不足」,不是「不建議」",
      fs.suggest(r_nil)["verdict"] == "資料不足", fs.suggest(r_nil)["verdict"])

# ---- 10. 替代現股:期貨比合理價貴時不可建議買期貨 ----
rep_rich = fs.suggest_replacement(row(spot=100.0, fut=108.0, vol=5000))
check("10. 期貨偏貴 → 不建議用期貨替代,並指出反向做法",
      rep_rich["verdict"] == "不建議"
      and any("已經持有" in b for b in rep_rich["blockers"]), rep_rich["blockers"])

rep_cheap = fs.suggest_replacement(row(spot=100.0, fut=99.0, vol=5000))
check("10b. 期貨偏便宜 → 可以替代,並算得出省多少",
      rep_cheap["verdict"] in ("可執行", "觀察")
      and rep_cheap["economics"]["total_per_share"] > 0, rep_cheap["economics"])
check("10c. 替代要把證交稅與資金成本的節省分開列",
      all(k in rep_cheap["economics"] for k in
          ("price_saving_per_share", "carry_saved_per_share", "tax_saved_per_share")))
check("10d. 必須警告不要把省下的保證金拿去加碼",
      any("加碼" in x for x in rep_cheap["notes"]), rep_cheap["notes"])
check("10e. 必須提到轉倉成本",
      any("轉倉" in x for x in rep_cheap["notes"]))

# ---- 11. 成本要照實際規模重算(最低手續費在小部位會綁定)----
# 低價小型合約:1 口 100 股 × 23 元 = 2,300 元,現股每筆最低 20 元手續費會綁定。
# 拿 1 口的每股成本去乘 10 倍股數,會把那段最低收費也放大 10 倍。
cheap = row(lot=100, spot=23.0, fut=24.5, vol=5000)
sg = fs.suggest(cheap)
import futarb as _fa
exact = _fa.round_trip_cost(23.0, 24.5, sg["size"]["spot_shares"], "sell_fut",
                            cheap["days"], lot_size=100)
check("11. 成本用實際股數重算,不是 1 口成本 × 倍數",
      abs(sg["economics"]["cost_total"] - exact) < 1e-6,
      (sg["economics"]["cost_total"], exact))
naive = cheap["legs"]["sell_fut"]["cost"] * sg["size"]["spot_shares"]
check("11b. 這個案例裡兩種算法確實不同(最低手續費有綁定)",
      abs(naive - exact) > 1.0, (naive, exact))
check("11c. 淨利 = 毛 − 成本,內部一致",
      abs(sg["economics"]["net_total"]
          - (sg["economics"]["gross_total"] - sg["economics"]["cost_total"])) < 1e-6,
      sg["economics"])

# ---- 12. 調整過的契約:不可把建議規模推到 50 口,要講殘差 ----
adj = fa.analyse({
    "contract": {"underlying_code": "2887", "code": "CM1A7", "days": 35,
                 "lot_size": 2020, "is_mini": False, "is_adjusted": True},
    "spot": {"price": 30.0, "bid": 29.9, "ask": 30.0},
    "fut": {"price": 30.6, "bid": 30.5, "ask": 30.7, "volume": 3000},
}, today=T, spot_live=True)
sa = fs.suggest(adj)
check("12. 調整過的契約維持 1 口(整除要 50 口,那不是合理建議)",
      sa["size"]["fut_lots"] == 1 and sa["size"]["spot_shares"] == 2020, sa["size"])
check("12b. 要說明殘差無法對沖、是裸部位",
      any("殘差" in c and "裸部位" in c for c in sa["cautions"]), sa["cautions"])
check("12c. 要指出契約被交易所調整過的原因",
      any("除權" in c or "減資" in c for c in sa["cautions"]), sa["cautions"])

print()
if fails:
    print(f"❌ {len(fails)} 項失敗:{fails}")
    sys.exit(1)
print("✅ 全部通過")
