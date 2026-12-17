#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一列價差分析變成「具體要下什麼單」的策略建議。

這不是投資建議,是把算式攤開:給定報價與成本,這筆交易要怎麼配對、需要多少
資金、賺賠多少、什麼情況下做不成。每一條建議都附它的理由與擋下來的原因。

三個這支程式堅持要講清楚的事
----------------------------
1. 小型股期 1 口 = 100 股 = 0.1 張,對沖那一腿是**零股**。
   盤中零股是獨立的簿子、每分鐘集合競價,流動性和價差都和整股不同 ——
   畫面上那個現股委買委賣是整股的,你用 100 股根本拿不到。
   所以小型一律建議「10 口起跳」:10 口 = 1,000 股 = 1 張,整股報價才適用。

2. 真正會讓這筆交易出事的不是價差,是**保證金追繳**。
   賣期貨那一腿在價差放大時會產生浮虧,要拿現金補;現股那一腿的浮盈
   不能即時變現拿來補。所以「價差穩賺」的前提是你撐得過中間的追繳。

3. 現股買進必須是整股(1,000 股/張)才能完全對沖。標準口 2,000 股 = 2 張,
   剛好;小型 100 股就不是。
"""
import math
import os

import futarb as fa

ROUND_LOT        = 1000                                     # 一張 = 1,000 股
MIN_FUT_VOLUME   = int(os.environ.get("STRAT_MIN_VOLUME", "200"))
MAX_QUOTE_WIDTH  = float(os.environ.get("STRAT_MAX_WIDTH", "0.005"))
MIN_DAYS         = int(os.environ.get("STRAT_MIN_DAYS", "5"))
MIN_NET_PCT      = float(os.environ.get("STRAT_MIN_NET_PCT", "0.001"))
# 原始保證金率:**預設假設值**,各股分級不同,請查期交所公告後覆寫。
MARGIN_RATE      = float(os.environ.get("FUT_MARGIN_RATE", "0.135"))


def min_units_for_round_lot(lot_size):
    """要幾口才能讓現股那一腿剛好是整股(避免零股)。"""
    if lot_size <= 0:
        return None
    if lot_size % ROUND_LOT == 0:
        return 1
    g = math.gcd(int(lot_size), ROUND_LOT)
    return ROUND_LOT // g


def suggest(row, direction="sell_fut", max_capital=None):
    """產生一筆可下單的策略建議。回傳 dict;資料不足時 verdict='資料不足'。"""
    leg = (row.get("legs") or {}).get(direction) or {}
    lot = int(row.get("lot_size") or fa.STD_LOT)
    spot_px, days = row.get("spot_px"), row.get("days")
    net_ps, ann = leg.get("net"), leg.get("annualised")

    out = {
        "direction": direction,
        "action": ("賣出期貨 + 買進現股" if direction == "sell_fut"
                   else "買進期貨 + 賣出現股（需先借到券）"),
        "verdict": "不建議",
        "blockers": [], "cautions": [], "exit": [], "risks": [],
        "size": None, "orders": [], "economics": None,
    }

    if net_ps is None or spot_px is None or days is None:
        out["verdict"] = "資料不足"
        out["blockers"].append(
            "缺五檔或缺到期日,算不出可執行價差。這裡不補近似值 —— "
            "一個補出來的數字比一個空格危險。")
        return out

    # ---- 擋下來的理由 ----
    if not row.get("spot_live", True):
        out["blockers"].append(
            "現股已收盤。個股期貨有盤後交易時段,現在這個價差含 13:30 之後"
            "期貨單邊走掉的幅度,現股那一腿根本沒開,做不成。")
    if net_ps <= 0:
        out["blockers"].append(
            f"扣掉來回成本後淨價差為 {net_ps:+.3f} 元/股,是賠的。")
    elif (net_ps / spot_px) < MIN_NET_PCT:
        out["blockers"].append(
            f"淨價差只有 {net_ps/spot_px:.3%},低於門檻 {MIN_NET_PCT:.2%};"
            f"一次滑價就吃光了。")
    if (row.get("fut_volume") or 0) < MIN_FUT_VOLUME:
        out["blockers"].append(
            f"期貨當日成交量只有 {row.get('fut_volume')} 口,低於 "
            f"{MIN_FUT_VOLUME} 口。進得去不一定出得來。")
    if days is not None and days < MIN_DAYS:
        out["blockers"].append(
            f"距到期只剩 {days} 天(門檻 {MIN_DAYS} 天),時間不夠讓價差收斂,"
            f"而且最後交易日的流動性會變差。")
    f_bid, f_ask = row.get("fut_bid"), row.get("fut_ask")
    if f_bid and f_ask and spot_px:
        w = (f_ask - f_bid) / spot_px
        if w > MAX_QUOTE_WIDTH:
            out["blockers"].append(
                f"期貨買賣價差 {w:.2%} 超過 {MAX_QUOTE_WIDTH:.2%},"
                f"掛單一動價差就沒了。")
    if direction == "buy_fut":
        out["blockers"].append(
            "這個方向要賣出現股,必須先借到券。借券有成本、經常借不到、"
            "而且可能被強制回補 —— 借不到就完全做不成,不是成本問題。")

    # ---- 規模:先解決零股 ----
    min_u = min_units_for_round_lot(lot)
    unit_shares = lot
    # 調整過的契約(如 2,020 股)要 50 口才湊得出整張,那不是合理建議。
    # 這種情況維持 1 口,改用殘差警告說明對沖不完全。
    units = 1 if row.get("is_adjusted") else (min_u or 1)
    shares = units * unit_shares

    if row.get("is_adjusted"):
        near = round(shares / ROUND_LOT) * ROUND_LOT
        out["cautions"].append(
            f"這口契約是 {lot} 股,不是標準的 2,000 或 100 股 —— 標的除權或減資後"
            f"由交易所調整過。{units} 口 = {shares:,} 股,最接近的整股是 {near:,} 股,"
            f"差 {abs(shares-near):,} 股無法對沖(要完全整除得 {min_u} 口)。"
            f"這段殘差是裸部位,不是價差交易的一部分。")
    elif lot % ROUND_LOT:
        out["cautions"].append(
            f"小型股期 1 口 = {lot} 股 = {lot/ROUND_LOT:.1f} 張,單口對沖要用"
            f"**零股**。盤中零股是獨立的簿子、每分鐘集合競價,"
            f"表上的現股委買委賣是整股的,100 股拿不到那個價。"
            f"所以建議 {min_u} 口起跳:{min_u} 口 = {min_u*lot:,} 股 = "
            f"{min_u*lot/ROUND_LOT:.0f} 張,整股報價才適用。")

    spot_cash = spot_px * shares
    fut_margin = (row.get("fut_px") or spot_px) * shares * MARGIN_RATE
    capital = spot_cash + fut_margin

    if max_capital:
        scale = int(max_capital // capital) if capital else 0
        if scale < 1:
            out["blockers"].append(
                f"最小可行規模需要約 {capital:,.0f} 元"
                f"(現股 {spot_cash:,.0f} + 期貨保證金約 {fut_margin:,.0f}),"
                f"超過你設定的 {max_capital:,.0f} 元。")
        else:
            units *= scale
            shares = units * unit_shares
            spot_cash, fut_margin = spot_px * shares, \
                (row.get("fut_px") or spot_px) * shares * MARGIN_RATE
            capital = spot_cash + fut_margin

    # 成本要照「實際要下的規模」重算,不能拿 1 口的每股成本去乘放大後的股數:
    # 現股每筆最低 20 元手續費在小部位會綁定,攤在 100 股和 1,000 股上並不相同。
    cost_total = fa.round_trip_cost(spot_px, row.get("fut_px") or spot_px,
                                    shares, direction, days, lot_size=lot)
    gross_total = (leg.get("gross") or 0) * shares
    net_total = (gross_total - cost_total) if cost_total is not None else net_ps * shares
    net_ps_at_size = net_total / shares if shares else net_ps
    out["size"] = {
        "fut_lots": units,
        "spot_shares": shares,
        "spot_round_lots": shares / ROUND_LOT,
        "is_odd_lot": bool(shares % ROUND_LOT),
        "min_units_for_round_lot": min_u,
    }
    out["economics"] = {
        "net_per_share": net_ps_at_size,
        "net_total": net_total,
        "gross_total": gross_total,
        "cost_total": cost_total,
        "annualised": ann,
        "spot_cash": spot_cash,
        "fut_margin": fut_margin,
        "capital": capital,
        "return_on_capital": (net_total / capital) if capital else None,
        "annualised_at_size": (fa.annualised(net_ps_at_size, spot_px, days)),
        "margin_rate_assumed": MARGIN_RATE,
    }

    # ---- 下單 ----
    if direction == "sell_fut":
        out["orders"] = [
            {"leg": "期貨", "side": "賣出", "qty": f"{units} 口",
             "price": row.get("fut_bid"),
             "note": "限價掛在委買價,吃掉買方;追價會把價差吃掉"},
            {"leg": "現股", "side": "買進", "qty": f"{shares:,} 股",
             "price": row.get("spot_ask"),
             "note": "限價掛在委賣價。兩腿要同時成交,只成交一腿就是裸部位"},
        ]
    else:
        out["orders"] = [
            {"leg": "期貨", "side": "買進", "qty": f"{units} 口",
             "price": row.get("fut_ask"), "note": "限價掛在委賣價"},
            {"leg": "現股", "side": "賣出(借券)", "qty": f"{shares:,} 股",
             "price": row.get("spot_bid"), "note": "需先借到券,否則做不成"},
        ]

    # ---- 出場與風險 ----
    out["exit"] = [
        f"持有到期({days} 天後現金結算):價差必然收斂,這是這筆交易的設計報酬。",
        "提前平倉:價差收斂到剩不到一半時就兩腿同時平掉,"
        "把剩下的時間與資金拿去做下一筆 —— 年化會比抱到期高。",
        "價差反向放大超過進場時的兩倍:檢查是不是標的有事"
        "(併購、處置股、借券異動),不是所有擴大都會收斂回來。",
    ]
    out["risks"] = [
        "**保證金追繳**:價差放大時期貨那腿產生浮虧要拿現金補,"
        "而現股那腿的浮盈不能即時變現。這筆交易真正會出事的地方是這裡,"
        "不是價差本身。預留的現金要夠撐過中間的波動。",
        f"保證金率用的是預設假設 {MARGIN_RATE:.1%},各股分級不同,"
        f"請以期交所公告為準 —— 這個數字錯了,資金需求與報酬率都會錯。",
        "兩腿不同時成交就變成裸部位:只成交期貨那腿等於放空個股,"
        "只成交現股那腿等於作多。",
        "除息:個股期貨由交易所調整契約,但若某檔的調整方式與假設不同,"
        "合理價會整個偏掉。",
        "滑價與部分成交都沒有計入。",
    ]
    if direction == "buy_fut":
        out["risks"].insert(1, "借券可能被強制回補,回補時機由出借方決定。")

    out["verdict"] = ("不建議" if out["blockers"]
                      else ("觀察" if out["cautions"] else "可執行"))
    return out


def suggest_replacement(row, want_shares=None):
    """以期貨替代現股:本來就想持有這檔股票時,買期貨是不是更划算。

    這和套利是完全不同的東西,而且對大多數人更實際:
      套利要兩腿都做、要價差收斂、要借券(逆價差),還要撐過保證金追繳。
      替代只做一腿 —— 你本來就要買這檔,只是改用期貨取得同樣的曝險。
      價差不必收斂你也不吃虧,因為到期時期貨必然結算在現貨價。

    什麼時候划算:期貨比合理價便宜(mispricing < 0)。你少付的就是那段偏離,
    外加省下現股賣出時的 0.3% 證交稅(期交稅只有 0.002%)。

    代價:
      - 要繳保證金,而且價格跌的時候要補(現股不會被追繳)
      - 到期要轉倉,每次轉倉都付一次買賣價差與手續費
      - 槓桿:同樣的錢可以買更多口,但那會把風險放大,不是「更划算」
    """
    lot = int(row.get("lot_size") or fa.STD_LOT)
    spot_px, fut_px, days = row.get("spot_px"), row.get("fut_px"), row.get("days")
    fv, mis = row.get("fair_value"), row.get("mispricing")

    out = {"kind": "以期貨替代現股", "verdict": "不建議",
           "blockers": [], "cautions": [], "notes": [], "economics": None, "size": None}

    if None in (spot_px, fut_px, days) or fv is None or mis is None:
        out["verdict"] = "資料不足"
        out["blockers"].append("缺報價或到期日,算不出相對合理價的偏離。")
        return out
    if not row.get("spot_live", True):
        out["blockers"].append("現股已收盤,現在的比較含期貨盤後單邊變動。")

    ask = row.get("fut_ask") or fut_px
    # 實際要付的:用期貨委賣價買進,對上現股委賣價買進
    spot_ask = row.get("spot_ask") or spot_px
    saving_ps = spot_ask - ask           # 直接少付的價差(未計資金成本)
    # 扣掉持有期間的資金成本差:買現股要付全額,買期貨只要保證金
    carry_saved = spot_ask * fa.CARRY_RATE * days / 365.0 * (1 - MARGIN_RATE)
    tax_saved = spot_ask * fa.STOCK_TAX_SELL   # 將來賣出時省下的證交稅
    total_ps = saving_ps + carry_saved + tax_saved - ask * fa.FUT_TAX_RATE * 2

    if mis >= 0:
        out["blockers"].append(
            f"期貨比合理價貴 {mis:+.2f} 元,現在用期貨替代等於多付錢。"
            f"反過來說,如果你**已經持有**這檔現股,這種時候賣現股、"
            f"用期貨維持曝險才是划算的方向。")
    if (row.get("fut_volume") or 0) < MIN_FUT_VOLUME:
        out["blockers"].append(
            f"期貨成交量只有 {row.get('fut_volume')} 口,替代的意義在於長期持有,"
            f"流動性不足的合約到期轉倉時會很痛。")

    units = min_units_for_round_lot(lot) if want_shares is None else \
        max(1, round(want_shares / lot))
    shares = units * lot
    if lot % ROUND_LOT:
        out["cautions"].append(
            f"小型股期 1 口 = {lot} 股。若要和現股逐股對應,"
            f"{min_units_for_round_lot(lot)} 口才等於 1 張。")

    out["size"] = {"fut_lots": units, "equiv_shares": shares,
                   "equiv_round_lots": shares / ROUND_LOT}
    out["economics"] = {
        "spot_cost": spot_ask * shares,
        "fut_margin": ask * shares * MARGIN_RATE,
        "price_saving_per_share": saving_ps,
        "carry_saved_per_share": carry_saved,
        "tax_saved_per_share": tax_saved,
        "total_per_share": total_ps,
        "total": total_ps * shares,
        "margin_rate_assumed": MARGIN_RATE,
    }
    out["notes"] = [
        f"買 {units} 口期貨 ≈ 持有 {shares:,} 股現股的曝險,"
        f"但只需準備約 {ask*shares*MARGIN_RATE:,.0f} 元保證金"
        f"(現股要 {spot_ask*shares:,.0f} 元)。",
        f"省下的錢:價差 {saving_ps:+.2f}/股、資金成本 {carry_saved:+.2f}/股、"
        f"未來賣出的證交稅 {tax_saved:+.2f}/股,合計約 {total_ps:+.2f}/股"
        f"({total_ps*shares:+,.0f} 元)。",
        "**保證金省下來的錢不要再拿去加碼。** 用 13.5% 的保證金取得 100% 的"
        "曝險已經是 7 倍槓桿;把剩下的錢再買更多口,是在放大風險不是提高效率。",
        f"到期({days} 天後)必須轉倉,每次轉倉付一次買賣價差與手續費。"
        f"長期持有要把轉倉成本算進去。",
        "期貨沒有股利,但交易所在除息時調整契約 —— 這是替代成立的前提。",
    ]
    out["verdict"] = ("不建議" if out["blockers"]
                      else ("觀察" if out["cautions"] else "可執行"))
    return out
