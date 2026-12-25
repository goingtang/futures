#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""futfeed 的純函式測試(不連線)。"""
import datetime as dt
import math
import sys

import futfeed as ff

fails = []


def check(name, ok, got=None):
    print(("✅ " if ok else "❌ ") + name + ("" if ok else f"  → {got!r}"))
    if not ok:
        fails.append(name)


T = dt.date(2026, 12, 16)
UNI = {
    "CDFA7": {"code": "CDFA7", "underlying_code": "2330", "name": "台積電期貨 202701",
              "lot_size": 2000, "is_mini": False, "days": 35,
              "delivery_date": "2027-01-20"},
    "QFFA7": {"code": "QFFA7", "underlying_code": "2330", "name": "小型台積電期貨 202701",
              "lot_size": 100, "is_mini": True, "days": 35,
              "delivery_date": "2027-01-20"},
    "CCFA7": {"code": "CCFA7", "underlying_code": "2303", "name": "聯電期貨 202701",
              "lot_size": 2000, "is_mini": False, "days": 35,
              "delivery_date": "2027-01-20"},
}

# ---- 1. 有分數的排前面,資料不足的排後面 ----
fut_q = {
    "CDFA7": {"price": 2030.0, "bid": 2029.0, "ask": 2031.0, "volume": 900},
    "QFFA7": {"price": 2030.0, "bid": 2025.0, "ask": 2035.0, "volume": 5},
    "CCFA7": {"price": 60.0, "bid": None, "ask": None, "volume": 0},
}
spot_q = {
    "2330": {"price": 2020.0, "bid": 2019.0, "ask": 2020.0, "volume": 36145},
    "2303": {"price": 59.9, "bid": 59.8, "ask": 59.9, "volume": 10000},
}
rows = ff.analyse_round(UNI, fut_q, spot_q, today=T)
check("1. 三檔都算出來", len(rows) == 3, len(rows))
scored = [r for r in rows if r["score"] is not None]
check("1b. 沒有五檔的那檔分數為 None", len(scored) == 2, [r["score"] for r in rows])
check("1c. 分數 None 的排在最後",
      rows[-1]["score"] is None and rows[0]["score"] is not None,
      [(r["fut_code"], r["score"]) for r in rows])

# ---- 2. 標準與小型分別列出,口數不同 ----
by = {r["fut_code"]: r for r in rows}
check("2. 小型股期 lot_size=100、標準 2000",
      by["QFFA7"]["lot_size"] == 100 and by["CDFA7"]["lot_size"] == 2000)

# ---- 3. 現股那腿缺報價時不可當成價差 0 ----
rows2 = ff.analyse_round(UNI, fut_q, {}, today=T)
check("3. 現股全缺 → 每一列的淨價差都是 None",
      all((r["legs"]["sell_fut"] or {}).get("net") is None for r in rows2),
      [(r["fut_code"], r["legs"]["sell_fut"]["net"]) for r in rows2])

# ---- 4. 兩腿都沒有報價的合約直接不列 ----
rows3 = ff.analyse_round({"ZZZA7": dict(UNI["CDFA7"], code="ZZZA7",
                                        underlying_code="9999")}, {}, {}, today=T)
check("4. 兩腿皆無報價 → 不列入(不是列一列全空的)", rows3 == [], rows3)

# ---- 5. NaN / inf 不可進 JSON ----
c = ff._clean({"a": float("nan"), "b": float("inf"), "c": 1.5,
               "d": [float("nan"), 2], "e": dt.date(2026, 12, 16)})
check("5. NaN/inf → None,日期 → 字串",
      c["a"] is None and c["b"] is None and c["c"] == 1.5
      and c["d"] == [None, 2] and c["e"] == "2026-12-16", c)

# ---- 6. 報價欄位:0 要當成「沒有」而不是價格 0 ----
class S:
    code = "CDFA7"; close = 2030.0; buy_price = 0.0; sell_price = 2031.0
    buy_volume = 0.0; sell_volume = 10; total_volume = 900
    yesterday_volume = 1165.0; change_rate = 0.5; high = 2040.0; low = 2000.0


q = ff._q(S())
check("6. buy_price=0 → bid 是 None(不是 0 元)",
      q["bid"] is None and q["ask"] == 2031.0, q)

# ---- 7. 合約清單過期必須重建(結算價每日變動)----
import datetime as _dt, json, tempfile, pathlib
tmp = pathlib.Path(tempfile.mkdtemp()) / "u.json"
uni = {"CDFA7": dict(UNI["CDFA7"], reference=2007.0)}
ff.save_universe(uni, tmp)
same = ff.load_universe(tmp, today=_dt.date.today())
check("7. 今天建的 → 讀得回來", same is not None and "CDFA7" in same, same)
check("7b. 讀回來的不含 _built 這個內部欄位",
      same is not None and "_built" not in same, list(same or []))
stale = ff.load_universe(tmp, today=_dt.date.today() + _dt.timedelta(days=1))
check("7c. 不是今天建的 → 回 None 強迫重建(否則結算價是昨天的)",
      stale is None, stale)

# ---- 8. 本機伺服器的帳號密碼(和 web/worker.js 同一套規則)----
import base64 as _b64
mk = lambda u, p: "Basic " + _b64.b64encode(f"{u}:{p}".encode()).decode()

check("8. 帳密正確 → True", ff.check_basic(mk("going", "pw"), "going", "pw"))
check("8b. 密碼錯 → False", not ff.check_basic(mk("going", "x"), "going", "pw"))
check("8c. 帳號錯 → False", not ff.check_basic(mk("x", "pw"), "going", "pw"))
check("8d. 沒有標頭 → False", not ff.check_basic(None, "going", "pw"))
check("8e. 不是 Basic → False", not ff.check_basic("Bearer abc", "going", "pw"))
check("8f. 壞掉的 base64 → False", not ff.check_basic("Basic !!!", "going", "pw"))
check("8g. 沒有冒號 → False",
      not ff.check_basic("Basic " + _b64.b64encode(b"nocolon").decode(), "going", "pw"))
check("8h. 密碼含冒號 → 仍可通過",
      ff.check_basic(mk("going", "a:b:c"), "going", "a:b:c"))
check("8i. UTF-8 帳密 → 可通過", ff.check_basic(mk("使用者", "密碼1"), "使用者", "密碼1"))

# 這一項最重要:設定漏掉時要進不去,不是全部放行
check("8j. 伺服器端沒設帳密 → 一律 False(漏設定要擋住,不是放行)",
      not ff.check_basic(mk("a", "b"), "", "")
      and not ff.check_basic(mk("a", "b"), "going", "")
      and not ff.check_basic(mk("a", "b"), "", "pw"))


# ── 推送請求的標頭 ────────────────────────────────────────────
# Cloudflare 的 Browser Integrity Check 用 403 + error code 1010 擋掉
# User-Agent 是 Python-urllib/* 的請求。它是邊緣擋的,連 Worker 都進不去,
# 所以錯誤看起來像權限問題而不是 UA 問題,查起來很花時間。實際踩過。
import urllib.request as _ur

_captured = []


def _fake_urlopen(req, timeout=None):
    _captured.append(req)

    class R:
        def read(self): return b"ok"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return R()


_real_urlopen, _ur.urlopen = _ur.urlopen, _fake_urlopen
try:
    f = ff.Feed()
    ff.PUSH_URL = "https://example.invalid/api/push"
    ff.WEB_USER, ff.WEB_PASSWORD = "u", "p"
    f._push()
finally:
    _ur.urlopen = _real_urlopen

check("推送請求有帶 User-Agent(不帶會被 Cloudflare 以 403/1010 擋掉)",
      bool(_captured) and _captured[0].get_header("User-agent"),
      _captured[0].headers if _captured else None)
check("User-Agent 不是 Python-urllib",
      bool(_captured) and "Python-urllib" not in
      str(_captured[0].get_header("User-agent")),
      _captured[0].get_header("User-agent") if _captured else None)
check("推送請求有帶 Basic auth",
      bool(_captured) and str(_captured[0].get_header("Authorization",
                                                      "")).startswith("Basic "))


# ── 收盤後那一份一定要標記成「已停止」 ──────────────────────
# 不然 13:35 送出去的收盤值會被頁面掛上綠色的「即時」,晚上十點
# 手機上還顯示「即時・45 秒前」。旗標與推送的先後順序錯過一次。
import json as _json
import threading as _th

_sent = []


def _capture(req, timeout=None):
    _sent.append(_json.loads(req.data.decode()))

    class R:
        def read(self): return b"ok"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return R()


_real2, _ur.urlopen = _ur.urlopen, _capture
_old_stop = ff.STOP_AFTER
try:
    ff.STOP_AFTER = "00:00"          # 一定已過
    ff.PUSH_URL = "https://example.invalid/api/push"
    ff.WEB_USER, ff.WEB_PASSWORD = "u", "p"
    g = ff.Feed()
    g._round = lambda: None          # 不連線
    t = _th.Thread(target=g._loop)
    t.start()
    t.join(5)
finally:
    _ur.urlopen = _real2
    ff.STOP_AFTER = _old_stop

check("收盤停止時最後送出去的那一份 stopped=True",
      bool(_sent) and _sent[-1].get("stopped") is True,
      _sent[-1].get("stopped") if _sent else "(沒推)")


# ── 收盤後不可以啟動 ────────────────────────────────────────
# 遲到的排程在收盤後把引擎叫起來,那一輪會把當天真正的收盤值
# 換成一份盤後的期貨單邊報價(現股沒開,兩腿只有一腿在動)。
# 2026-12-22 實際發生:GitHub cron 延遲 6 小時 24 分,14:59 起來蓋掉了。
import contextlib as _ctx
import io as _io

_logged_in = []
_old = (ff.STOP_AFTER, ff.PUSH_URL, ff.WEB_USER, ff.WEB_PASSWORD)
_real_start = ff._feed.start
try:
    ff.STOP_AFTER = "00:00"          # 一定已過
    ff.PUSH_URL = "https://example.invalid/api/push"
    ff.WEB_USER, ff.WEB_PASSWORD = "u", "p"
    ff._feed.start = lambda: _logged_in.append(1)
    _buf = _io.StringIO()
    with _ctx.redirect_stdout(_buf):
        ff.pushloop()
    _out = _buf.getvalue()
finally:
    ff._feed.start = _real_start
    ff.STOP_AFTER, ff.PUSH_URL, ff.WEB_USER, ff.WEB_PASSWORD = _old

check("已過收盤時間 → pushloop 不登入、不推送", not _logged_in, _logged_in)
check("並且說明原因(會蓋掉當天收盤值)", "不啟動" in _out, _out[:80])


# ── 收盤那一次推送不可以被砍掉 ──────────────────────────────
# stopped 旗標是在最後那次 _push() **之前** 立起來的(故意的:送出去的
# 那一份必須已經標成收盤值)。但輪詢執行緒是 daemon —— 呼叫端一看到
# 旗標就返回的話,主執行緒結束,那次推送會被當場砍掉。
# 2026-12-23 真的掉了:頁面停在 13:35:20 卻標著「已停止:False」,
# 而前一天同樣的程式碼剛好推完,看起來完全正常。
import threading as _th2
import time as _t2

_sent2 = []


def _slow_push(req, timeout=None):
    _t2.sleep(0.5)                       # 慢一點,把競態放大
    _sent2.append(_json.loads(req.data.decode()))

    class R:
        def read(self): return b"ok"
        def __enter__(self): return self
        def __exit__(self, *a): return False
    return R()


_r3, _ur.urlopen = _ur.urlopen, _slow_push
_old3 = (ff.STOP_AFTER, ff.PUSH_URL, ff.WEB_USER, ff.WEB_PASSWORD)
try:
    ff.STOP_AFTER = "00:00"
    ff.PUSH_URL = "https://example.invalid/api/push"
    ff.WEB_USER, ff.WEB_PASSWORD = "u", "p"
    g2 = ff.Feed()
    g2._round = lambda: None
    g2.thread = _th2.Thread(target=g2._loop, daemon=True)
    g2.thread.start()
    while not g2.stopped:                # 呼叫端的觀察迴圈
        _t2.sleep(0.02)
    _at_flag = len(_sent2)               # 旗標翻起來的當下
    _joined = g2.join(timeout=5)
finally:
    _ur.urlopen = _r3
    ff.STOP_AFTER, ff.PUSH_URL, ff.WEB_USER, ff.WEB_PASSWORD = _old3

check("旗標翻起來時收盤那一份還沒送完(競態確實存在)", _at_flag == 0, _at_flag)
check("join() 之後才真的送完", _joined and len(_sent2) == 1, len(_sent2))
check("而且送出去的那一份標記 stopped=True",
      bool(_sent2) and _sent2[-1].get("stopped") is True,
      _sent2[-1].get("stopped") if _sent2 else None)


# ── 休市偵測:看量會不會動,不是看有沒有報價 ──────────────────
# 2026-12-25(行憲紀念日恢復放假)第一版完全沒擋住:休市時 Shioaji 回的
# 是上一個交易日的收盤快照,買賣價都在、310 檔「有報價」,引擎照跑四小時
# 五十五分,網站整個上午掛著綠色的「即時行情」,顯示的是昨天的價。
# 「沒有報價」只是休市的其中一種樣子。真正分得開的是成交量會不會增加。


def _holiday_sim(vols, rounds_needed=None):
    """重現 pushloop 的判定邏輯。回傳 (是否判定休市, 第幾輪判定)。"""
    n = rounds_needed or ff.HOLIDAY_ROUNDS
    trading, vol0, vol0_round = None, None, None
    for rnd, vol in enumerate(vols, 1):
        if trading is not None:
            continue
        if vol0 is None:
            vol0, vol0_round = vol, rnd
        elif vol != vol0:
            trading = True
        elif rnd - vol0_round >= n:
            return True, rnd
    return False, None


check("交易日(總量持續增加)→ 不判休市",
      _holiday_sim([1000 * i for i in range(1, 120)])[0] is False)
check("休市(總量凍結,但報價看起來正常)→ 判休市",
      _holiday_sim([8_452_301] * 120)[0] is True)
check("休市(完全沒報價,總量 0)→ 同一條規則也抓得到",
      _holiday_sim([0] * 120)[0] is True)
check("極冷但量在窗口內動過 → 不誤判",
      _holiday_sim([777] * (ff.HOLIDAY_ROUNDS - 2) + [888] * 60)[0] is False)
check("判定窗口至少 30 分鐘(誤判的代價是關掉一整天)",
      ff.HOLIDAY_ROUNDS * ff.POLL_SEC >= 1800,
      f"{ff.HOLIDAY_ROUNDS} 輪 × {ff.POLL_SEC} 秒")

print()
if fails:
    print(f"❌ {len(fails)} 項失敗:{fails}")
    sys.exit(1)
print("✅ 全部通過")
