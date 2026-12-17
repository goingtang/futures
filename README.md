# 台股個股期貨 ↔ 現股價差引擎

盤中計算個股期貨近月合約與現股之間**可成交**的價差,扣掉來回成本後
排序,並把結果推到一個需要帳密的網站。

這個 repo 只有引擎。它是由另一個私有 repo 產生的子集,
**請不要直接在這裡修改** —— 改動會在下次同步時被覆蓋。

## 它在算什麼

價差一律用「現在就能成交」的那一邊:

- 正價差 = 期貨委買價 − 現股委賣價(賣期貨、買現股)
- 逆價差 = 現股委買價 − 期貨委賣價(買期貨、賣現股,需借券)

不用成交價相減 —— 那是歷史價,不是你能成交的價格。缺五檔就留空,
不補近似值。

成本含現股手續費(雙邊)、賣出證交稅 0.3%、期貨手續費與期交稅(雙邊)。
合約口數標準 2,000 股、小型 100 股,另有除權減資造成的調整契約
(例如 2,020、1,500、298 股),程式會個別讀契約的實際股數,
不是假設 2,000。

## 為什麼要跑在一般的 Linux 機器上

`shioaji` 只發編譯好的 wheel(`cp37-abi3-manylinux2014_x86_64` 等),
沒有純 Python 版本。Cloudflare Workers(V8)與 Python Workers
(Pyodide/WASM)都裝不起來,失敗發生在 `import`,設環境變數也沒用。
ARM 機器同理(沒有 aarch64 的 wheel)。

## 用法

```bash
pip install -r requirements.txt
export SHIOAJI_API_KEY=... SHIOAJI_SECRET_KEY=...

python futfeed.py universe   # 建立合約清單
python futfeed.py capture    # 抓一輪寫成 JSON
python futfeed.py pushtest   # 測「抓 → 推 → 讀回來」整條鏈路
python futfeed.py pushloop   # 盤中持續輪詢並推送(給 CI 用)
```

### 環境變數

| 變數 | 預設 | 說明 |
| --- | --- | --- |
| `SHIOAJI_API_KEY` / `SHIOAJI_SECRET_KEY` | — | 必填 |
| `FUTARB_PUSH_URL` | — | 推送端點,`POST` 一份 JSON |
| `WEB_USER` / `WEB_PASSWORD` | — | 推送端點的 Basic auth |
| `FUTARB_POLL_SEC` | `30` | 幾秒一輪 |
| `FUTARB_PUSH_EVERY` | `1` | 每幾輪推一次 |
| `FUTARB_STOP_AFTER` | `13:35` | 幾點後自動停止 |
| `FUTARB_QUOTA_RESERVE_MB` | `120` | Shioaji 剩餘配額低於此值就停止輪詢 |
| `FUTARB_HOLIDAY_ROUNDS` | `20` | 開盤後連續這麼多輪沒報價就判定休市 |

## 不是投資建議

這是把算式攤開,不是建議。沒有計入滑價、部分成交、借券可得性,
也沒有計入保證金追繳的現金流。逆價差需要先借到券,對散戶多半不可行。
