#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""個股期貨 ↔ 現股價差:盤中抓行情、算價差、起一個本機網站。

用法
----
    python futfeed.py universe        # 建立/更新合約清單(存成 fut_universe.json)
    python futfeed.py capture         # 抓一輪,寫 futarb_snapshot.json
    python futfeed.py serve           # 起網站(http://127.0.0.1:8091),盤中持續更新
    python futfeed.py pushtest        # 測一次「抓→推→讀回來」整條鏈路(不必等開盤)
    python futfeed.py pushloop        # 只輪詢並推送,不起伺服器(給 GitHub Actions)

為什麼只能跑在自己的電腦上
--------------------------
shioaji 只發編譯好的 wheel(cp37-abi3-manylinux / macosx / win_amd64),
沒有 py3-none-any,所以 Cloudflare Workers(V8 isolate)與 Python Workers
(Pyodide/WASM)都裝不起來。GitHub Actions 的排程實測延遲 1.6~20.8 小時,
盤中即時沒有意義。要即時就是本機跑。

配額
----
實測 Shioaji 每日 500 MB。這支一輪要抓「期貨 + 現股」兩腿,預設只取近月,
約 700 檔 ≈ 0.15 MB/輪。30 秒輪詢、4.5 小時約 79 MB。
仍然替 collect 留一塊動不得的保留區(QUOTA_RESERVE_MB):盤中把額度吃光,
當天的歷史資料就靜靜地沒了,而且補不回來。
"""
import base64
import datetime as dt
import hmac
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import futarb as fa
import futstrat as fs
import sjapi


def load_env(path=Path(".env")):
    """讀同目錄的 .env。用 setdefault:已經在環境裡的值優先,不被檔案蓋掉。

    金鑰放 .env 就不會出現在 shell 歷史裡,但 .env 本身絕對不可 commit
    —— 已經列進 .gitignore。
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


load_env()

try:
    import shioaji as sj
except Exception:
    sj = None

PORT = int(os.environ.get("FUTARB_PORT", "8091"))
HOST = os.environ.get("FUTARB_HOST", "127.0.0.1")
POLL_SEC = int(os.environ.get("FUTARB_POLL_SEC", "30"))
SNAPSHOT_BATCH = 400
QUOTA_RESERVE_MB = float(os.environ.get("FUTARB_QUOTA_RESERVE_MB", "120"))
QUOTA_CHECK_EVERY = int(os.environ.get("FUTARB_QUOTA_CHECK_EVERY", "20"))
MAX_EMPTY_STREAK = int(os.environ.get("FUTARB_MAX_EMPTY", "5"))
MIN_DAYS = int(os.environ.get("FUTARB_MIN_DAYS", "1"))   # 到期當天不列(無法建倉)
HISTORY_KEEP = int(os.environ.get("FUTARB_HISTORY_KEEP", "240"))  # 每檔價差走勢點數

UNIVERSE_FILE = Path("fut_universe.json")
SNAPSHOT_FILE = Path("futarb_snapshot.json")
HTML = Path("static/futarb.html")

# 帳號密碼。和研究網站用同一組,值放在 .env(已列入 .gitignore)。
WEB_USER = os.environ.get("WEB_USER", "")
WEB_PASSWORD = os.environ.get("WEB_PASSWORD", "")
# 走 cloudflared tunnel 對外時,請求是從本機連進來的 —— 「綁在 127.0.0.1」
# 不再代表安全。所以提供這個開關:設成 required 時,沒有帳密就拒絕啟動,
# 不是「先跑起來再說」。run-futarb.bat 會設定它。
AUTH_MODE = os.environ.get("FUTARB_AUTH", "").strip().lower()

# 把算好的價差推到網站。設了網址才會推。
PUSH_URL = os.environ.get("FUTARB_PUSH_URL", "").strip()
# 每幾輪推一次。Cloudflare KV 免費方案每天 1,000 次寫入,
# 30 秒一輪 × 4.5 小時 = 540 輪。每輪都推 = 540 次 KV 寫入/日,
# Cloudflare 免費額度 1,000 次/日 —— 夠,但不要在同一天再跑第二份引擎。
# 想省額度就設 2(=60 秒)。
PUSH_EVERY = int(os.environ.get("FUTARB_PUSH_EVERY", "1"))

# Cloudflare 的 Browser Integrity Check 會用 403 + error code 1010 擋掉
# User-Agent 是 Python-urllib/* 的請求 —— 那是邊緣擋的,連 Worker 都進不去,
# 所以看起來不像帳密錯(401),而是一個難以對應到原因的 403。
# 實測:Python-urllib/3.11 → 403/1010;curl/8.5.0 與下面這個 → 401(有進到 Worker)。
# 用一般性的名稱,不要放任何個人或專案識別資訊。
USER_AGENT = os.environ.get("FUTARB_USER_AGENT", "futarb-engine/1.0")

# 收盤後自動停止。預設 13:35(13:30 收盤 + 5 分鐘緩衝)。
# 為什麼要停:不停的話收盤後每 30 秒照樣輪詢、照樣推送,於是晚上十點
# 手機上還是顯示綠色的「即時,45 秒前」—— 那是收盤值,不是即時。
# 順便省下整晚的 Shioaji 配額。設成空字串可停用。
STOP_AFTER = os.environ.get("FUTARB_STOP_AFTER", "13:35").strip()
# 開盤後總成交量連續這麼多輪一動也不動就判定休市(30 秒一輪 → 60 輪 = 30 分鐘)。
#
# 為什麼要 30 分鐘而不是 10:兩種錯的代價差很多。誤判成休市會把一整天
# 的即時資料關掉;漏判只是多跑二十分鐘、多燒一點配額。所以寧可慢一點。
# 全市場三百多檔的總量在開盤後三十分鐘內完全不動,實務上不可能發生。
HOLIDAY_ROUNDS = int(os.environ.get("FUTARB_HOLIDAY_ROUNDS", "60"))


def past_stop_time(now=None):
    if not STOP_AFTER:
        return False
    try:
        hh, mm = (int(x) for x in STOP_AFTER.split(":")[:2])
    except ValueError:
        return False
    now = now or dt.datetime.now()
    return now.time() >= dt.time(hh, mm)


def check_basic(header, user, password):
    """驗證 Authorization 標頭。帳密未設定一律回 False —— 漏設定要進不去。

    和 web/worker.js 同一套規則:固定時間比較,而且帳號錯也要把密碼比完
    (用 & 不是 and 的短路),否則回應時間會洩漏帳號是否正確。
    """
    if not user or not password:
        return False
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True)
        decoded = raw.decode("utf-8")
    except Exception:
        return False
    if ":" not in decoded:
        return False
    u, _, pw = decoded.partition(":")
    # ⚠ 必須比 bytes 不能比 str:hmac.compare_digest 對含非 ASCII 的字串會丟
    # TypeError(「comparing strings with non-ASCII characters is not supported」),
    # 中文密碼會變成整個伺服器 500,而不是「密碼錯」。測試擋下來的。
    ok_u = hmac.compare_digest(u.encode("utf-8"), user.encode("utf-8"))
    ok_p = hmac.compare_digest(pw.encode("utf-8"), password.encode("utf-8"))
    return bool(ok_u & ok_p)


# --------------------------------------------------------------- 合約清單
def build_universe(api, min_days=MIN_DAYS, today=None):
    """掃出所有個股/ETF 期貨的「可交易近月」合約,標準與小型分別列出。

    用 api.contracts.list(SecurityType.Futures) 一次列完所有期貨 base,
    而不是逐 root 呼叫 futures(root) —— 後者要跑 383 次、實測三到四分鐘。

    只取近月:全部月份都抓會讓每輪檔數翻七倍,而遠月成交量通常個位數,
    排行榜上只會是噪音。
    """
    today = today or dt.date.today()
    C = api.contracts
    infos = []
    try:
        for it in C.list(sj.constant.SecurityType.Futures):
            infos.append(it if hasattr(it, "underlying_code") else C.info(it))
    except Exception as e:
        print(f"⚠️ contracts.list 失敗({type(e).__name__}: {e}),改用逐 root 列舉",
              flush=True)
        try:
            roots = list(C.futures_roots())
        except Exception:
            roots = []
        for r in roots:
            rc = r[0] if isinstance(r, (tuple, list)) else r
            try:
                infos.extend(C.futures(rc))
            except Exception:
                continue

    best, skipped = {}, {"alias": 0, "not_stock": 0, "bad_size": 0, "expired": 0}
    for ct in infos:
        code = str(getattr(ct, "code", "") or "")
        if fa.is_continuous_alias(code):
            skipped["alias"] += 1
            continue
        if not fa.is_stock_future(ct):
            skipped["not_stock"] += 1
            continue
        if not fa.has_valid_lot_size(ct):
            skipped["bad_size"] += 1
            continue
        n = fa.normalise_contract(ct)
        d = fa.days_to_expiry(n["delivery_date"], today)
        if d is None or d < min_days:
            skipped["expired"] += 1
            continue
        n["days"] = d
        # 同一個(標的, 契約規格)只留最近的可交易月
        key = (n["underlying_code"], n["lot_size"])
        if key not in best or d < best[key]["days"]:
            best[key] = n
    return {v["code"]: v for v in best.values()}, skipped


def save_universe(uni, path=UNIVERSE_FILE):
    ser = {k: {**v, "delivery_date": str(v["delivery_date"])} for k, v in uni.items()}
    ser["_built"] = {"date": str(dt.date.today())}
    path.write_text(json.dumps(ser, ensure_ascii=False, indent=1), encoding="utf-8")


def load_universe(path=UNIVERSE_FILE, today=None):
    """讀合約清單。不是今天建的就回 None,強迫重建。

    為什麼不能沿用舊的:
      1. **結算價每個交易日都會變**。畫面上的「結算價」欄若用昨天的值,
         看起來完全正常,但漲跌幅與距漲跌停全都錯。
      2. 到期換月後,存檔裡的近月合約已經下市,整輪會抓不到報價。
    重建成本很低(contracts.list 一次列完),沒有理由省這一下。
    """
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    built = (data.pop("_built", None) or {}).get("date")
    if built != str(today or dt.date.today()):
        print(f"合約清單是 {built or '未知日期'} 建的,今天重建"
              f"(結算價每日變動,沿用舊的會讓漲跌幅算錯)", flush=True)
        return None
    return data


# --------------------------------------------------------------- 報價
def _q(s):
    """Shioaji snapshot → 這支用的報價 dict。缺的欄位留 None,不補近似值。"""
    def num(k):
        v = getattr(s, k, None)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v > 0 else None
    return {
        "price": num("close"),
        "bid": num("buy_price"),
        "ask": num("sell_price"),
        "bid_vol": num("buy_volume"),
        "ask_vol": num("sell_volume"),
        "volume": int(getattr(s, "total_volume", 0) or 0),
        "prev_vol": num("yesterday_volume"),
        "change": float(getattr(s, "change_rate", 0) or 0),
        "high": num("high"), "low": num("low"),
    }


def _snap_map(api, contracts):
    """分批抓 snapshots,回 {code: 報價}。整批皆空會被上層當成配額耗盡。"""
    got = {}
    for i in range(0, len(contracts), SNAPSHOT_BATCH):
        chunk = contracts[i:i + SNAPSHOT_BATCH]
        try:
            snaps = api.snapshots(chunk)
        except Exception as e:
            print(f"  ⚠️ snapshots 失敗({i}~{i+len(chunk)}):{type(e).__name__}: {e}",
                  flush=True)
            continue
        for s in snaps or []:
            got[str(s.code)] = _q(s)
    return got


def analyse_round(uni, fut_q, spot_q, today=None, spot_live=None):
    """把一輪報價算成價差分析列表(純函式,好測)。

    spot_live=False(現股已收盤但期貨盤後still在跳)時,每一列仍然算得出數字,
    但 executable 一律 False —— 不可把「期貨盤後自己走掉的幅度」當成套利機會。
    """
    if spot_live is None:
        spot_live = fa.spot_is_live()
    rows = []
    for code, ct in uni.items():
        f, s = fut_q.get(code), spot_q.get(ct["underlying_code"])
        if not f and not s:
            continue
        rows.append(fa.analyse({"contract": ct, "fut": f or {}, "spot": s or {}},
                               today=today, spot_live=spot_live))
    # 有分數的排前面(分數 None 代表資料不足,不是 0 分,所以不可混在一起排)
    rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0)))
    return rows


# --------------------------------------------------------------- 主迴圈
class Feed:
    def __init__(self):
        self.api = None
        self.uni = {}
        self.rows = []
        self.hist = {}            # code → deque[(ts, 淨價差)]
        self.ts = None
        self.ts_full = None
        self.rounds = 0
        self.push_ok = 0
        self.push_fail = 0
        self.remain_mb = None
        self.error = None
        self.empty_streak = 0
        self.stopped = False
        self.thread = None
        self.lock = threading.Lock()

    # ---- 配額 ----
    def _quota_ok(self):
        if self.api is None:
            return True
        if self.rounds % QUOTA_CHECK_EVERY and self.remain_mb is not None:
            return self.remain_mb > QUOTA_RESERVE_MB
        try:
            u = self.api.usage()
            remain = getattr(u, "remaining_bytes", None)
            if remain is None:
                lim = getattr(u, "limit_bytes", 0) or 0
                remain = lim - (getattr(u, "bytes", 0) or 0)
            self.remain_mb = float(remain) / 1e6
        except Exception as e:
            print(f"⚠️ 查配額失敗:{type(e).__name__}: {e}", flush=True)
            return True
        return self.remain_mb > QUOTA_RESERVE_MB

    def start(self):
        if sj is None:
            self.error = "未安裝 shioaji"
            return
        if not os.environ.get("SHIOAJI_API_KEY"):
            self.error = ("沒有 SHIOAJI_API_KEY —— 這個站只顯示真實行情,"
                          "不會產生模擬數據。請設好金鑰再啟動。")
            return
        self.api = sjapi.login()
        self.uni = load_universe() or {}
        if not self.uni:
            print("建立合約清單中(第一次會花幾分鐘)…", flush=True)
            self.uni, sk = build_universe(self.api)
            save_universe(self.uni)
            print(f"  {len(self.uni)} 檔個股期貨近月({sk})", flush=True)
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def join(self, timeout=60):
        """等輪詢執行緒真的做完。

        stopped 旗標是在最後那次 _push() **之前** 立起來的(故意的:
        送出去的那一份必須已經標記成收盤值)。所以旗標翻了不代表收完了
        —— 輪詢執行緒是 daemon,主執行緒一返回,程序就結束,那次推送會
        被當場砍掉。2026-12-23 就這樣掉了收盤那一份:頁面停在 13:35:20
        但標著「已停止:False」,而前一天同樣的程式碼剛好推完,看起來正常。
        一個會看時間臉色的 bug,只能靠明確等待來關掉。
        """
        if self.thread is not None:
            self.thread.join(timeout)
            if self.thread.is_alive():
                print(f"⚠️ 輪詢執行緒 {timeout} 秒內沒有結束,不再等了。"
                      "收盤那一份可能沒有送出去。", flush=True)
                return False
        return True

    def _loop(self):
        while not self.stopped:
            t0 = time.time()
            try:
                self._round()
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                print(f"❌ 這一輪失敗:{self.error}", flush=True)
            if past_stop_time():
                # 先立旗標再推 —— 順序反過來的話,最後送上去的那一份
                # stopped 還是 False,頁面會把收盤值掛上綠色的「即時」。
                # 這整段的用意就是不要讓它說謊,順序錯了就白做。
                self.stopped = True
                self.error = (f"已過 {STOP_AFTER},收盤後停止輪詢。"
                              f"畫面上是收盤值,不是即時。")
                # 最後再推一次,讓頁面停在收盤的那一份,而不是停在
                # 最後一次推送(可能是幾十秒前)的那一份。
                self._push()
                print(f"\n🔚 {self.error}", flush=True)
                print(f"   這一節共 {self.rounds} 輪"
                      + (f",推送成功 {self.push_ok} 次" if PUSH_URL else "")
                      + (f",失敗 {self.push_fail} 次" if self.push_fail else "")
                      + "。", flush=True)
                break
            time.sleep(max(0.0, POLL_SEC - (time.time() - t0)))

    def _round(self):
        if not self._quota_ok():
            self.error = (f"配額剩 {self.remain_mb:.0f} MB,低於保留給 collect 的 "
                          f"{QUOTA_RESERVE_MB:.0f} MB,已停止輪詢")
            self.stopped = True
            return
        fut_cts, spot_cts, seen = [], [], set()
        for code, ct in self.uni.items():
            fc = sjapi.futures_contract(self.api, code)
            if fc is not None:
                fut_cts.append(fc)
            uc = ct["underlying_code"]
            if uc not in seen:
                sc = sjapi.stock_contract(self.api, uc)
                if sc is not None:
                    spot_cts.append(sc)
                    seen.add(uc)
        fut_q = _snap_map(self.api, fut_cts)
        spot_q = _snap_map(self.api, spot_cts)

        # 配額用完時 Shioaji 是回空、不報錯 —— 和「收盤後沒報價」長得一樣。
        if not fut_q and not spot_q:
            self.empty_streak += 1
            if self.empty_streak >= MAX_EMPTY_STREAK:
                self.error = (f"連續 {self.empty_streak} 輪兩腿都抓不到任何報價。"
                              f"配額耗盡時 Shioaji 是回空值不報錯,無法和"
                              f"「非交易時段」區分 —— 已停止輪詢,請查 quota 模式。")
                self.stopped = True
            return
        self.empty_streak = 0

        rows = analyse_round(self.uni, fut_q, spot_q)
        now = dt.datetime.now().strftime("%H:%M:%S")
        with self.lock:
            self.rows = rows
            self.ts = now
            self.ts_full = dt.datetime.now().isoformat(timespec="seconds")
            self.rounds += 1
            for r in rows:
                net = (r["legs"]["sell_fut"] or {}).get("net")
                if net is None:
                    continue
                self.hist.setdefault(r["fut_code"],
                                     deque(maxlen=HISTORY_KEEP)).append([now, round(net, 3)])
        if PUSH_URL and self.rounds % max(PUSH_EVERY, 1) == 0:
            self._push()

    def _push(self):
        """把這一輪的結果推到網站。失敗只記錄,不中斷輪詢。

        推送失敗的原因通常是網路斷線或網站暫時不通 —— 那不該讓本機的
        價差引擎停下來,本機的頁面還是要能看。
        """
        if not PUSH_URL:
            return
        if not (WEB_USER and WEB_PASSWORD):
            if self.push_fail == 0:
                print("⚠️ 設了 FUTARB_PUSH_URL 但沒有 WEB_USER / WEB_PASSWORD,"
                      "推送端點會回 401,不推。", flush=True)
            self.push_fail += 1
            return
        body = json.dumps(_clean(self.snapshot()), ensure_ascii=False).encode()
        token = base64.b64encode(
            f"{WEB_USER}:{WEB_PASSWORD}".encode("utf-8")).decode()
        req = urllib.request.Request(
            PUSH_URL, data=body, method="POST",
            headers={"Content-Type": "application/json; charset=utf-8",
                     "Authorization": f"Basic {token}",
                     "User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                r.read()
            self.push_ok += 1
            if self.push_ok == 1 or self.push_ok % 20 == 0:
                print(f"↑ 已推送 {self.push_ok} 次 ({len(body)/1024:.0f} KB/次)",
                      flush=True)
        except urllib.error.HTTPError as e:
            self.push_fail += 1
            detail = ""
            try:
                detail = e.read().decode()[:160]
            except Exception:
                pass
            print(f"⚠️ 推送失敗 HTTP {e.code} {detail}", flush=True)
        except Exception as e:
            self.push_fail += 1
            print(f"⚠️ 推送失敗:{type(e).__name__}: {e}", flush=True)

    def snapshot(self):
        with self.lock:
            return {
                "ts": self.ts,
                "ts_full": self.ts_full,
                "rounds": self.rounds,
                "universe": len(self.uni),
                "remain_mb": self.remain_mb,
                "reserve_mb": QUOTA_RESERVE_MB,
                "poll_sec": POLL_SEC,
                "spot_live": fa.spot_is_live(),
                "stopped": self.stopped,
                "error": self.error,
                "cost": {
                    "stock_fee_rate": fa.STOCK_FEE_RATE,
                    "stock_fee_discount": fa.STOCK_FEE_DISC,
                    "stock_tax_sell": fa.STOCK_TAX_SELL,
                    "fut_fee_per_lot": fa.FUT_FEE_PER_LOT,
                    "fut_tax_rate": fa.FUT_TAX_RATE,
                    "carry_rate": fa.CARRY_RATE,
                    "borrow_rate": fa.BORROW_RATE,
                },
                "rows": self.rows,
                "hist": {k: list(v) for k, v in self.hist.items()},
            }


_feed = Feed()


def _clean(o):
    """NaN / inf 不是合法 JSON,一律轉 None —— 讓前端看到空格而不是 'NaN'。"""
    if isinstance(o, float):
        return o if o == o and abs(o) != float("inf") else None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (dt.date, dt.datetime)):
        return str(o)
    return o


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype="application/json; charset=utf-8", code=200):
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        if not WEB_USER and not WEB_PASSWORD:
            return True          # 沒設帳密 → 純本機使用(啟動時已警告)
        if check_basic(self.headers.get("Authorization"), WEB_USER, WEB_PASSWORD):
            return True
        body = "需要帳號密碼".encode()
        self.send_response(401)
        # ⚠ realm 只能用 ASCII:HTTP 標頭值是 latin-1,中文會被拒絕或弄亂。
        self.send_header("WWW-Authenticate",
                         'Basic realm="TW Futures Live", charset="UTF-8"')
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)
        return False

    def do_GET(self):
        if not self._authed():
            return
        path = self.path.split("?")[0]
        # 只有送頁面時才需要版面模組;pushloop 不走這條路。
        import webui
        if path in ("/", "/index.html", "/futarb"):
            if HTML.exists():
                page = webui.render(HTML.read_text(encoding="utf-8"),
                                    "/futarb", webui.FUTARB_PILL)
                self._send(page.encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._send("static/futarb.html 不存在", "text/plain; charset=utf-8", 404)
        elif path in [h for h, _ in webui.NAV if h not in ("/", "/futarb")]:
            # 頂欄的其他分頁只存在於 Cloudflare 上(研究報告是建置時產生的靜態檔)。
            # 本機沒有就導過去,而不是回 404 讓人以為壞了。
            self.send_response(302)
            self.send_header("Location", webui.SITE + path)
            self.end_headers()
        elif path == "/api/strategy":
            q = parse_qs(self.path.split("?")[1] if "?" in self.path else "")
            fut = (q.get("fut") or [""])[0]
            direction = (q.get("dir") or ["sell_fut"])[0]
            try:
                cap = float((q.get("capital") or [0])[0]) or None
            except ValueError:
                cap = None
            snap = _feed.snapshot()
            row = next((r for r in snap["rows"] if r["fut_code"] == fut), None)
            if row is None:
                self._send(json.dumps({"error": f"找不到合約 {fut}"}), code=404)
                return
            self._send(json.dumps(_clean({
                "arb": fs.suggest(row, direction=direction, max_capital=cap),
                "replace": fs.suggest_replacement(row),
            }), ensure_ascii=False))
        elif path == "/api/futarb":
            self._send(json.dumps(_clean(_feed.snapshot()), ensure_ascii=False))
        else:
            self._send(json.dumps({"error": "not found"}), code=404)


def capture(path=SNAPSHOT_FILE):
    """抓一輪就寫檔退出(給盤後留存、或在 Actions 上取樣用)。"""
    _feed.start()
    if _feed.error:
        print(f"❌ {_feed.error}")
        sys.exit(1)
    _feed._round()
    snap = _clean(_feed.snapshot())
    Path(path).write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    n = len(snap["rows"])
    ex = sum(1 for r in snap["rows"] if (r["legs"]["sell_fut"] or {}).get("executable"))
    print(f"✅ {n} 檔寫入 {path};扣完成本仍為正的正價差機會:{ex} 檔")
    if _feed.error:
        print(f"⚠️ {_feed.error}")


def pushtest():
    """抓一輪、推一次、再把它讀回來 —— 不用等開盤就能驗證整條鏈路。

    會依序檢查:Shioaji 登入 → 取報價 → POST /api/push → GET 回來比對時間戳。
    任何一段斷掉都會指名是哪一段,而不是讓你在盤中才發現手機上沒東西。
    """
    if not PUSH_URL:
        print("❌ 沒有設 FUTARB_PUSH_URL,沒有東西可以測。")
        sys.exit(1)
    if not (WEB_USER and WEB_PASSWORD):
        print("❌ 沒有設 WEB_USER / WEB_PASSWORD,推送一定會被擋成 401。")
        sys.exit(1)

    print("1/4 登入 Shioaji 並載入個股期貨清單…", flush=True)
    _feed.start()
    if _feed.error:
        print(f"❌ {_feed.error}")
        sys.exit(1)
    print(f"    ✅ {len(_feed.uni)} 檔")

    print("2/4 抓一輪報價…", flush=True)
    _feed._round()
    snap = _clean(_feed.snapshot())
    quoted = sum(1 for r in snap["rows"] if r.get("fut_bid") or r.get("fut_ask"))
    print(f"    ✅ {len(snap['rows'])} 檔,其中 {quoted} 檔有報價"
          + ("(收盤時段報價少是正常的)" if not snap.get("spot_live") else ""))
    if quoted == 0:
        print("    ⚠️ 一檔報價都沒有。可能是非交易時段,也可能是 Shioaji 配額用完。")

    print(f"3/4 推送到 {PUSH_URL} …", flush=True)
    before = _feed.push_ok
    _feed._push()
    if _feed.push_ok == before:
        print("    ❌ 推送失敗(原因見上一行)。手機上不會有資料。")
        sys.exit(1)
    print("    ✅ 推送成功")

    base = PUSH_URL.rsplit("/api/push", 1)[0]
    url = base + "/futarb_live.json"
    print(f"4/4 從 {url} 讀回來…", flush=True)
    token = base64.b64encode(
        f"{WEB_USER}:{WEB_PASSWORD}".encode("utf-8")).decode()
    try:
        req = urllib.request.Request(
            url, headers={"Authorization": f"Basic {token}",
                          "User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as r:
            got = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        print(f"    ❌ 讀不回來:{type(e).__name__}: {e}")
        print("       推送有進去但讀不到,通常是 KV 綁定(wrangler.toml)沒對上。")
        sys.exit(1)
    if got.get("ts_full") != snap.get("ts_full"):
        print(f"    ⚠️ 讀回來的是另一份(ts={got.get('ts')},"
              f"剛推的是 {snap.get('ts')})。KV 有寫入延遲,再跑一次看看。")
        sys.exit(1)
    print(f"    ✅ 時間戳一致:{got.get('ts')},{len(got.get('rows') or [])} 檔")
    print("\n整條鏈路通了。盤中 08:45 排程啟動後,手機上就是即時的。")


def keep_awake(on=True):
    """盤中阻止 Windows 進入睡眠。回傳是否成功。

    為什麼需要:引擎在家裡的電腦跑、人在公司看網頁,中間沒人動鍵盤。
    Windows 的閒置睡眠會在 09:15 左右把整台機器關掉,手機上就停在那一刻
    的價差 —— 而且因為時間戳是新的,畫面還會標成「即時」。
    只擋睡眠,不擋關螢幕(ES_DISPLAY_REQUIRED 沒帶)。
    """
    if sys.platform != "win32":
        return False
    ES_CONTINUOUS = 0x80000000
    ES_SYSTEM_REQUIRED = 0x00000001
    try:
        import ctypes
        state = ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0)
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(state))
    except Exception:
        return False


def pushloop():
    """只輪詢並推送,不起網頁伺服器 —— 給 GitHub Actions 用。

    serve 的 HTTP 伺服器在 Actions 上沒有人連得到,只會讓 job 永遠不結束。
    這個模式跑完(過 FUTARB_STOP_AFTER)就乾淨退出,job 才會正常收尾。

    和本機版唯一的差別是沒有 /api/strategy —— 策略建議要依使用者當下
    輸入的可用資金即時算,那是互動式的,不適合放在推送的快照裡。
    """
    if not PUSH_URL:
        print("❌ 沒有設 FUTARB_PUSH_URL,推了也沒地方去。")
        sys.exit(1)
    if not (WEB_USER and WEB_PASSWORD):
        print("❌ 沒有 WEB_USER / WEB_PASSWORD,推送端點會回 401。\n"
              "   請在 repo 的 Settings → Secrets and variables → Actions 設定,"
              "用和網站同一組帳密。")
        sys.exit(1)

    # 已經過了收盤時間就完全不要開始。
    #
    # _loop 本身過了 STOP_AFTER 會「跑一輪再停」,那對盤中啟動是對的
    # (收盤那一刻要留下最後一份)。但如果是遲到的排程在收盤後才把
    # 引擎叫起來,那一輪會把 13:35 的真正收盤值,換成一份盤後的期貨
    # 單邊報價 —— 現股根本沒開,兩腿只有一腿在動。
    # 實際發生過:2026-12-22,GitHub cron 延遲 6 小時 24 分,
    # 14:59 起來推了一份蓋掉當天的收盤快照。
    if past_stop_time():
        print(f"⏰ 現在已過 {STOP_AFTER},不啟動。\n"
              "   這一輪只會抓到盤後的期貨單邊報價,還會蓋掉今天真正的"
              "收盤值。遲到的排程就讓它過去,明天再來。")
        return

    _feed.start()
    if _feed.error:
        print(f"❌ {_feed.error}")
        sys.exit(1)
    print(f"✅ 已登入,{len(_feed.uni)} 檔個股期貨近月", flush=True)
    print(f"↑ 每 {PUSH_EVERY} 輪({PUSH_EVERY*POLL_SEC} 秒)推送到 {PUSH_URL}", flush=True)
    print(f"⏰ {STOP_AFTER or '不自動'}停止", flush=True)

    # _loop 跑在背景執行緒(和 serve 共用同一套邏輯,包含收盤自動停止)。
    # 這裡只負責等它結束,順便定期回報,讓 Actions 的 log 看得出還活著。
    last, holiday, trading = -1, False, None
    vol0, vol0_round = None, None
    while not _feed.stopped:
        time.sleep(15)
        if _feed.rounds == last:
            continue
        last = _feed.rounds
        rows = _feed.snapshot().get("rows") or []
        quoted = sum(1 for r in rows if r.get("fut_bid") or r.get("fut_ask"))
        vol = sum(r.get("fut_volume") or 0 for r in rows)
        q = f",配額剩 {_feed.remain_mb:.0f} MB" if _feed.remain_mb else ""
        print(f"  第 {_feed.rounds} 輪 {_feed.ts or '—'} 有報價 {quoted} 檔"
              f"、總成交量 {vol:,}(推送成功 {_feed.push_ok} / 失敗 {_feed.push_fail}){q}",
              flush=True)

        # 休市偵測。
        #
        # 第一版只看「有沒有報價」,結果 2026-12-25(行憲紀念日恢復放假)
        # 整天沒擋住:休市時 Shioaji 回的是上一個交易日的收盤快照,
        # 買賣價都在,quoted 是 310 檔,看起來完全正常 —— 引擎照跑四小時
        # 五十五分,頁面整個上午掛著綠色的「即時行情」,顯示的是昨天的價。
        # 「沒有報價」是休市的其中一種樣子,不是唯一一種。
        #
        # 改看成交量會不會動。真的在交易的話,三百多檔的總量每一輪都在
        # 往上跳;休市時那是一張凍結的快照,連一股都不會增加。
        # 只在開盤初期判一次,確認有在交易之後就不再檢查。
        # 盤中偶爾停頓十分鐘不該把整天的引擎關掉 —— 那是另一回事,
        # 而且關掉的代價比留著大。
        if trading is None and dt.datetime.now().time() >= dt.time(9, 10):
            if vol0 is None:
                vol0, vol0_round = vol, _feed.rounds
            elif vol != vol0:
                trading = True       # 量在動 = 真的在交易,之後不用再比
            elif _feed.rounds - vol0_round >= HOLIDAY_ROUNDS:
                # 只有一條規則:量不動。沒有報價的那種休市,量自然也是 0,
                # 同一條就抓得到 —— 不必為它多寫一個會提早誤觸的分支。
                trading = False
                why = (f"總成交量 {vol:,} 從第 {vol0_round} 輪到現在"
                       f"({_feed.rounds - vol0_round} 輪)一動也沒動"
                       + ("、而且連一個買賣報價都沒有" if quoted == 0 else ""))
                print(f"\n⚠️ 開盤後 {why}。\n"
                      "   今天應該是休市日(或行情來源異常)。休市時 Shioaji 會回\n"
                      "   上一個交易日的收盤快照 —— 報價看起來正常,但那是昨天的價,\n"
                      "   繼續推上去等於整個上午在網站上掛假的即時行情。提早停止。",
                      flush=True)
                holiday = True
                _feed.stopped = True
                break
    _feed.join()          # 收盤那一次推送還在路上,等它
    print(f"\n🔚 {_feed.error or '已停止'}", flush=True)
    print(f"   共 {_feed.rounds} 輪,推送成功 {_feed.push_ok} 次、"
          f"失敗 {_feed.push_fail} 次。", flush=True)
    # 一次都沒推成功就讓 job 紅掉 —— 否則「綠燈但手機上沒資料」會
    # 一直沒人發現。
    if holiday:
        print("(休市日提早結束,不算失敗。)")
        return
    if _feed.push_ok == 0:
        print("❌ 一次都沒有推送成功,手機上不會有資料。")
        sys.exit(1)


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if mode == "universe":
        api = sjapi.login()
        uni, sk = build_universe(api)
        save_universe(uni)
        print(f"✅ {len(uni)} 檔個股期貨近月 → {UNIVERSE_FILE}")
        print(f"   略過:{sk}")
        api.logout()
    elif mode == "capture":
        capture()
    elif mode == "pushtest":
        pushtest()
    elif mode == "pushloop":
        pushloop()
    elif mode == "serve":
        _feed.start()
        if _feed.error:
            print(f"❌ {_feed.error}")
            sys.exit(1)
        if AUTH_MODE == "required" and not (WEB_USER and WEB_PASSWORD):
            print("❌ FUTARB_AUTH=required 但沒有 WEB_USER / WEB_PASSWORD。\n"
                  "   對外開放(tunnel)時沒有帳密等於完全公開,所以這裡拒絕啟動。\n"
                  "   請在 .env 填入 WEB_USER 與 WEB_PASSWORD,"
                  "用和研究網站同一組。")
            sys.exit(1)
        if WEB_USER and WEB_PASSWORD:
            print("🔒 已啟用帳號密碼")
        else:
            print("⚠️ 沒有設 WEB_USER / WEB_PASSWORD,這個伺服器沒有任何驗證。\n"
                  "   只在本機用沒問題;**不要**把它接上 cloudflared tunnel 或"
                  "對外開放。")
        if PUSH_URL:
            print(f"↑ 每 {PUSH_EVERY} 輪({PUSH_EVERY*POLL_SEC} 秒)推送到 {PUSH_URL}")
        if STOP_AFTER:
            print(f"⏰ {STOP_AFTER} 收盤後自動停止")
        if keep_awake(True):
            print("☕ 已要求 Windows 盤中不要睡(螢幕仍會關)")
        elif sys.platform == "win32":
            print("⚠️ 無法阻止系統睡眠 —— 若電腦中途睡著,推送會停在那一刻。")
        print(f"個股期貨價差分析 → http://{HOST}:{PORT}  ({POLL_SEC} 秒更新一輪)")
        srv = ThreadingHTTPServer((HOST, PORT), Handler)
        # 開一個執行緒等引擎停,然後把伺服器也關掉 —— 否則排程器會看到
        # 一個永遠不結束的工作,明天的排程就不會再啟動一份。
        def _wait_then_close():
            while not _feed.stopped:
                time.sleep(5)
            _feed.join()      # 不要用 sleep 猜最後那次推送做完了沒
            srv.shutdown()
        threading.Thread(target=_wait_then_close, daemon=True).start()
        try:
            srv.serve_forever()
        finally:
            keep_awake(False)
        print("伺服器已關閉。")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
