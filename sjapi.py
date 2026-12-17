# -*- coding: utf-8 -*-
"""Shioaji 連線與合約查詢的最小共用層。

抽成獨立模組,是為了讓價差引擎不必 import 那支一千八百行、裝著整套
策略與帳本的模組 —— 引擎要能單獨搬到別的地方跑,而策略不跟著走。

這裡只有「怎麼連上 Shioaji」和「怎麼安全地查一張合約」,沒有任何
策略、參數或帳務。
"""
import os
import sys

try:
    import shioaji as sj
except Exception:                      # 沒裝也要能 import 這個模組
    sj = None

API_KEY = os.environ.get("SHIOAJI_API_KEY", "")
SECRET_KEY = os.environ.get("SHIOAJI_SECRET_KEY", "")
SIMULATION = os.environ.get("SHIOAJI_SIMULATION", "True").lower() in ("1", "true", "yes")


def login():
    if sj is None:
        print("❌ 未安裝 shioaji 套件,無法連線。請先 pip install -r requirements.txt")
        sys.exit(1)
    if API_KEY in ("", "YOUR_API_KEY") or SECRET_KEY in ("", "YOUR_SECRET_KEY"):
        print("❌ 尚未設定金鑰。請設定環境變數 SHIOAJI_API_KEY 與 SHIOAJI_SECRET_KEY。\n"
              "   本機:export SHIOAJI_API_KEY=...  export SHIOAJI_SECRET_KEY=...\n"
              "   GitHub:Settings → Secrets and variables → Actions 新增同名 Secret。")
        sys.exit(1)
    api = sj.Shioaji(simulation=SIMULATION)
    api.login(api_key=API_KEY, secret_key=SECRET_KEY)
    return api


def futures_contract(api, code):
    """安全取得期貨合約。查無此代號時回 None,不讓例外往外炸。

    合約清單是事先建好存檔的,到期換月後舊代號就查不到了。不攔截的話
    整輪價差計算會中斷、畫面一片空白。contracts v2 的 get() 找不到
    會拋例外而不是回 None。
    """
    try:
        return api.contracts.get(code)
    except Exception:
        return None


def stock_contract(api, code):
    """安全取得個股合約。查無此代號時回 None,不可讓例外往外炸。

    api.Contracts.Stocks[code] 對「已下市/不存在」的代號會拋 KeyError
    (不是回傳 None)。
    """
    try:
        return api.Contracts.Stocks[code]
    except (KeyError, TypeError):
        return None
