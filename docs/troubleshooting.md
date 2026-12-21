# 問題排解指南

本文件記錄開發與維護過程中遇到的問題及解決方案。

## 目錄

1. [腳本執行卡住（死鎖問題）](#1-腳本執行卡住死鎖問題)
2. [JWT Token 過期](#2-jwt-token-過期)
3. [API 端點錯誤](#3-api-端點錯誤)
4. [HTTP 狀態碼處理](#4-http-狀態碼處理)
5. [504 Gateway Timeout](#5-504-gateway-timeout)
6. [PDF 檔案缺少副檔名](#6-pdf-檔案缺少副檔名)
7. [launchd 自動排程 step1 下載失敗（post-wake DNS race）— ✅ 已緩解](#7-launchd-自動排程-step1-下載失敗post-wake-dns-race-已緩解)
8. [告警沒收到／收到重複告警](#8-告警沒收到收到重複告警)
9. [上傳被擋下（exit 3：預算門檻／日上限）](#9-上傳被擋下exit-3預算門檻日上限)
10b. [同步執行超過時間上限被終止](#10b-同步執行超過時間上限被終止)
10. [解析積壓：報告卡在 pending 不動](#10-解析積壓報告卡在-pending-不動)
11a. [上傳被擋下（exit 5：解析引擎探測）](#11a-上傳被擋下exit-5解析引擎探測)
11. [跨日時批次中途停止](#11-跨日時批次中途停止)
12. [某建案沒被同步：先查是不是「接不到的來源」](#12-某建案沒被同步先查是不是接不到的來源)
13. [同步日誌出現「先前打不開的來源現在有回應了」](#13-同步日誌出現先前打不開的來源現在有回應了)

---

## 1. 腳本執行卡住

### 症狀
- 腳本無回應，CPU 使用率低

### 解決方案
v3.1+ 已修復死鎖問題。`save_state()` 現在使用 `flock` + read-merge-write + atomic replace，不再有 thread-level 死鎖風險。如仍卡住，可能是網路逾時 — 檢查 Google Drive API 連線。

---

## 2. JWT Token 過期

### 症狀
- API 回傳 401 Unauthorized

### 解決方案
v3.1+ 的 `jwt_auth.py` 模組自動處理 Token 刷新（過期前 5 分鐘觸發）。

**如果 Refresh Token 也過期（7 天有效期）：**
1. 登入 riskmap.today
2. F12 → Application → Local Storage
3. 複製 `access_token` 和 `refresh_token`
4. 更新 `.env` 中的 `JWT_TOKEN` 和 `REFRESH_TOKEN`

---

## 3. API 端點錯誤

### 症狀
- 上傳回傳 500 Internal Server Error
- 錯誤訊息：`FormTemplate matching query does not exist` 或 `NOT NULL constraint failed`

### 原因
使用了錯誤的 API 端點 `/api/reports/upload-file/`，該端點有後端 Bug。

### 解決方案
改用網頁介面使用的端點：

```python
# 錯誤
GEOBINGAN_API_URL = 'https://riskmap.today/api/reports/upload-file/'

# 正確
GEOBINGAN_API_URL = 'https://riskmap.today/api/reports/construction-reports/upload/'
```

### 如何發現正確的端點
1. 開啟瀏覽器開發者工具 (F12)
2. 切換到 Network 分頁
3. 在網頁上手動上傳 PDF
4. 觀察實際發送的 API 請求

---

## 4. HTTP 狀態碼處理

### 症狀
- 上傳成功但腳本顯示錯誤
- 狀態碼 202 被當作失敗處理

### 原因
原本只檢查 200 和 201 狀態碼：

```python
# 錯誤
if response.status_code in [200, 201]:
    # 成功
```

### 解決方案
加入 202 (Accepted) 狀態碼：

```python
# 正確
if response.status_code in [200, 201, 202]:
    # 成功 - 202 表示請求已接受，正在處理中
```

### 常見狀態碼說明
| 狀態碼 | 意義 | 處理方式 |
|--------|------|----------|
| 200 | OK | 成功 |
| 201 | Created | 成功建立資源 |
| 202 | Accepted | 請求已接受，非同步處理中 |
| 401 | Unauthorized | Token 過期，需要刷新 |
| 500 | Server Error | 後端錯誤，檢查端點或參數 |
| 504 | Gateway Timeout | 請求超時，可能檔案太大 |

---

## 5. 504 Gateway Timeout

### 症狀
- 大型 PDF 上傳時回傳 504 錯誤
- Nginx 超時錯誤

### 原因
- Nginx 預設超時時間約 60 秒
- 大型 PDF 處理時間超過限制

### 解決方案

**方案 A：減小檔案大小**
- 壓縮 PDF 後再上傳
- 分批上傳大型報告

**方案 B：增加請求超時**（客戶端）
```python
response = requests.post(
    url,
    files=files,
    headers=headers,
    timeout=120  # 增加到 120 秒
)
```

**方案 C：調整 Nginx 設定**（需要伺服器權限）
```nginx
# /etc/nginx/nginx.conf
proxy_read_timeout 300;
proxy_connect_timeout 300;
proxy_send_timeout 300;
```

---

## 6. PDF 檔案缺少副檔名

### 症狀
- 上傳回傳 400 Bad Request 錯誤
- 錯誤訊息：`{"file":["只接受 PDF 或 JSON 檔案"]}`
- 檔案確實是 PDF（MIME type 正確）但上傳失敗

### 原因
某些 Google Drive 上的 PDF 檔案沒有 `.pdf` 副檔名。後端 API 根據檔名副檔名判斷檔案類型，因此拒絕上傳。

```
# 問題檔案範例
中華電信濱江資料中心監測報告-(1141226)    ← 沒有 .pdf 副檔名
MIME Type: application/pdf                   ← 實際上是 PDF 檔案
```

### 解決方案
腳本已自動處理：上傳時檢查檔名，如果沒有 `.pdf` 副檔名會自動補上。

```python
# upload_to_geobingan() 函數中
if not file_name.lower().endswith('.pdf'):
    file_name = file_name + '.pdf'
    print(f"  ℹ️  自動加上 .pdf 副檔名: {file_name}")
```

### 如何檢查 Google Drive 檔案
```python
python3 -c "
from google.oauth2 import service_account
from googleapiclient.discovery import build

# ... 初始化 service ...

file = service.files().get(
    fileId='FILE_ID',
    supportsAllDrives=True,
    fields='name, mimeType, fileExtension'
).execute()

print(f'檔名: {file.get(\"name\")}')
print(f'MIME: {file.get(\"mimeType\")}')
print(f'副檔名: {file.get(\"fileExtension\", \"無\")}')
"
```

---

## 7. launchd 自動排程 step1 下載失敗（post-wake DNS race）— ✅ 已緩解

> **狀態**：已由 [#59](https://github.com/GeoThings/geoBingAn-pdf-sync-tool/issues/59) 修復（`network_ready.py` 就緒 probe + `download_pdf_list` retry-with-backoff）。本節保留為歷史紀錄與防呆參考。

### 歷史症狀（2026-06-10 觀測）
```
❌ 下載失敗: HTTPSConnectionPool(host='www-ws.gov.taipei', port=443): Max retries exceeded
   ... NameResolutionError("Failed to resolve 'www-ws.gov.taipei' ([Errno 8] nodename nor servname provided, or not known)")
❌ 錯誤: 步驟1: 同步 PDF 失敗
⚠️  步驟 1 失敗，跳過步驟 2-3
```
- 只在 launchd **自動** fire（08:00 健康檢查 / 10:00 同步，皆 post-wake）出現；同一指令手動跑正常
- `launchctl list | grep geobingan` 的 weeklysync 顯示 status=`1`；摘要：同步 0 / 上傳 0 / 0.0 分鐘
- step1 下載曾是 **硬中止點**——單一 transient DNS fail 就跳過步驟 2-3、整條 pipeline 中止

### 原因
pmset wake schedule 喚醒 Mac 後，launchd 幾乎立即觸發 job，但此時 Wi-Fi 重連 / DNS resolver 尚未就緒，政府網站 host 解析失敗。plist 既有 `sleep 30` 緩衝不足。屬 **transient 網路 race**，非認證或程式錯誤。

### 修復方式（#59）
- **`network_ready.py`**：步驟 1 前阻塞等待 — 對 `cities.json` 所有 enabled 城市的 PDF host 做 DNS 解析 probe，一就緒立即繼續（典型數秒），逾時（預設 120s）也只記警告不 abort。由 `run_weekly_sync.sh` 在步驟 1 之前呼叫。
- **`download_pdf_list` retry-with-backoff**：下載失敗改 3 次重試（5s/10s backoff），吸收 mid-run 網路 blip，而非一失敗就 `sys.exit(1)`。

### 殘餘情境的手動補跑
若 probe 逾時（>120s，代表真實斷網而非 race）仍可能 step1 失敗；網路恢復後手動補跑（增量同步，不會重複）：
```bash
./run_weekly_sync.sh
```
`launchctl` status=1 會在隔天自動排程成功後 reset 成 0。

---

## 除錯技巧

### 1. 啟用詳細輸出
```bash
PYTHONUNBUFFERED=1 python3 -m geobingan_sync.steps.upload_pdfs 2>&1 | tee upload.log
```

### 2. 檢查 Token 狀態
```python
python3 -c "
from config import JWT_TOKEN
import base64, json, time

payload = JWT_TOKEN.split('.')[1]
payload += '=' * (4 - len(payload) % 4)
data = json.loads(base64.urlsafe_b64decode(payload))

exp = data.get('exp', 0)
print(f'過期時間: {time.ctime(exp)}')
print(f'剩餘: {int((exp - time.time()) / 60)} 分鐘')
"
```

### 3. 測試 API 連線
```bash
curl -X GET "https://riskmap.today/api/reports/construction-reports/" \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json"
```

### 4. 檢查上傳狀態
```python
python3 -c "
import requests
from config import JWT_TOKEN, GROUP_ID

response = requests.get(
    f'https://riskmap.today/api/reports/construction-reports/?group_id={GROUP_ID}&page_size=5',
    headers={'Authorization': f'Bearer {JWT_TOKEN}'}
)
print(response.json())
"
```

---

## 8. 告警沒收到／收到重複告警

### 症狀
健康檢查 log 有 ⚠️／❌，但沒人收到通知；或同一句話每天都來。

### 原因與解決
- 告警貼在 `HEALTHCHECK_CLICKUP_TASK_ID` 指向的 task，**只有被 @ 的人會收到推播**。確認 `.env` 有 `ALERT_MENTION_USER_ID`（error 級才 @）。
- LINE Notify 已停服、macOS 通知在 launchd 下常送不到，不可依賴。
- 同一問題只在「新出現／升級／每 7 天／解除」時發送，狀態在 `state/alert_state_<producer>.json`。懷疑被誤抑制時，可先跑 `python3 health_check.py`（乾跑唯讀）看「將通知事件」；刪掉該狀態檔會讓下一輪重新宣告一次。
- 若 ClickUp 發送失敗，狀態不會落地、下一輪自動重發（log 會印「告警未送達…下輪重試」）。

---

## 9. 上傳被擋下（exit 3：預算門檻／日上限）

### 症狀
`upload_pdfs` 印出「🛑 已擋下：估算解析成本 … 超過確認門檻」或「剩餘預算不足」後 exit 3；或「待上傳（裁切後）」份數變少。

### 原因與解決
後端解析成本受 OpenAI 專案花費上限節制（**每日 US$20**，上傳與手動重推共用），工具在送出前估算（份數 × `COST_PER_REPORT_USD`）並對日上限做原子預留。

- **單次估算 > `BUDGET_CONFIRM_USD`**：屬人為大批次。先與後端確認預算餘裕再加 `--yes`，或縮小 `--catchup-days`／降低 `MAX_UPLOADS` 分批。注意 `--yes` 只解這道門檻，日上限仍會裁切。
- **日上限自動裁切或耗盡**：`python3 -m geobingan_sync.budget --show` 查今日帳（上傳＋重推）；等台北午夜重置（與後端閘門同一個日界），或與後端調高上限後修改 `DAILY_BUDGET_USD`。
- **換機後帳本從 0 開始**：`python3 -m geobingan_sync.budget --set N` 校正當日份數（`state/upload_budget.json` 不入版控，跨日本來就會歸零）。

---

## 10. 解析積壓：報告卡在 pending 不動

> 〔歷史，2026-12-14 起不再適用〕健康檢查的「解析積壓」「解析預算」「上傳暫停」
> 「API 連線」四項已隨 v2（riskmap.today）退場移除，上傳也停在 `.pause_upload`。
> 本節留作當時的處理紀錄，**現在不會再有這個告警**；真要查佇列得自己打 v2 的 API。

### 症狀
健康檢查「解析積壓」告警：N 份近期解析停滯 ≥6h；或上傳成功但 `parse_status` 長時間為 `pending`。

### 原因與解決
- `pending` 表示**後端 worker 尚未取件**（取件即改 `processing`）。常見原因是 **OpenAI 專案花費上限爆了**（2026-09-14 事故，PROD-348）或 worker／佇列停擺。額度爆掉時 provider 回 quota 錯誤、任務可能被延後而狀態不動——**pending 不等於 worker 死掉**。
- 這屬後端範圍：開卡給後端並附 report ID 清單與最後一份 completed 的時間。上限恢復後 pending 會自動消化；失敗的可用 `POST /api/reports/construction-reports/{id}/retry-parse/` 單筆重試（只接受 failed／pending，不會製造重複）。
- 期間維持 `.pause_upload`，避免把新報告推進死佇列。
- 陳年積壓（>7 天）只在告警訊息中註記、不驅動燈號，避免舊帳讓告警永遠紅燈而蓋掉新事故。

---

## 10b. 同步執行超過時間上限被終止

### 症狀
log 出現「⏱️ 已達執行時間上限 3600s，強制終止」，同步失敗信寫「執行超過 3600s 上限被終止」。

### 原因與解決
多為 Drive 連線重置後無上限重試（2026-09-27 曾跑 734.6 分鐘＝12.2 小時）。正常一次 15–17 分鐘。

- 先看 log 裡 `Connection reset by peer` 的次數；數十次代表當時網路或 Drive 端不穩。
- 網路恢復後手動補跑即可：`./run_weekly_sync.sh`
- 人工補掃預期會超過 60 分鐘時：`MAX_RUNTIME_SECONDS=0 ./run_weekly_sync.sh`（關閉看門狗）或調大該值。
- 若**每天**都超時，才是真的有問題（Drive 資料夾數量成長、API 配額、或掃描邏輯退化）。

---

## 11a. 上傳被擋下（exit 5：解析引擎探測）

### 症狀
`upload_pdfs` 印出「🛑 解析引擎異常，今日暫停上傳」後 exit 5（`EXIT_PARSER_HELD`；exit 4 另有其意＝重推查詢失敗）；同步失敗信寫「解析引擎異常，今日上傳已暫停」。

### 原因與解決
上傳前探測近 24h 我方報告：有「You have no credits remaining」（OpenAI 帳戶無餘額）或 pending 超過 6h 且零完成（worker 停擺）。這兩種情況送進去只會變成不會自動恢復的 pending/failed。

- **帳戶無餘額**：請後端加值（PROD-348 類）。加值後隔天 08:20 `drain_stuck` 會自動放行卡住的；要立刻放行可手動 `python3 -m geobingan_sync.steps.drain_stuck`。
- **worker 停擺**：交後端查 celery/redis。
- **只撞應用層閘門（quota）不會觸發**：那是額度用完，午夜重置。
- **「視窗內沒有任何報告可判斷，且先前為 held」**：探測看不到新資料（例如一天沒上傳），沿用先前的 held——沒有證據不等於健康。`drain_stuck` 每天會送 1 份 canary 探路，恢復後隔天自動解除；狀態存在 `state/parser_health.json`（本機、不入版控）。
- 人工確認引擎其實正常時，`--skip-parser-health` 可繞過（會印警告）。
- **`.pause_upload` 同時擋住 08:20 的 `drain_stuck`**（exit 6）：重推吃的是與上傳同一份後端解析額度，額度用完時放行只會堆出不會自動恢復的 failed。

---

## 11. 跨日時批次中途停止

### 症狀
log 印出「⏹️ 已跨日（預留屬 YYYY-MM-DD），停止本批次；剩餘 N 份待下次執行於新的一天重新預留」。

### 說明
這是預期行為。預算預留綁定**日期**，跨日後送出的解析成本應占用新一天的額度，因此該份不 POST、不寫去重歷史；下一次執行會在新的一天重新預留後送出，不會漏掉。

日界以**台北日曆日**計、午夜重置（與後端閘門 `timezone.localdate()`、`TIME_ZONE=Asia/Taipei` 同一個日界）。所以早上 10:00 的排程不會撞到日界，會撞到的是橫跨午夜的長批次。

---

## 12. 某建案沒被同步：先查是不是「接不到的來源」

### 症狀
清單上有這個建照，但 Shared Drive 裡沒有它的資料夾，log 也沒有該建案的錯誤。

### 原因
它的來源連結不是 Google Drive 資料夾，而且 link_resolver 解不開、也沒有對應的
adapter。這類建案在建目標資料夾**之前**就被剔除（否則會留下一堆空資料夾），並記進
`state/unsupported_sources.json`。現況：清單 440 筆建照 → 403 案進同步、37 案接不到。

### 怎麼查

```bash
python3 -c "
import json
d = json.load(open('state/unsupported_sources.json'))
i = d['sources'].get('111建字第0363號')   # 換成要查的建照號
print(json.dumps(i, ensure_ascii=False, indent=2) if i else '不在未支援名單')
"
```

欄位讀法：

| 欄位 | 意義 |
|------|------|
| `family` | 主機家族（SharePoint／Synology 分享／自架主機（裸 IP）…） |
| `probe_verdict` | 最近一次實測結論：`auth_redirect` 需登入／`unreachable` 連不上／`reachable_unknown` 可開啟但未支援 |
| `probed_at` | 最後實測時間（每 7 天重測一次） |
| `first_seen` / `last_seen` | 第一次／最近一次被判定接不到 |

### 解決方案
- `auth_redirect`（自動探測確認 18 案：SharePoint 16、Google 非資料夾 2）：**不是程式問題**。承造人把雲端庫設成要登入，北市只彙整連結、不驗證可及性。要走對外溝通請對方開放，寫 adapter 沒有用。
- `reachable_unknown` 但**已知**需登入（Synology 分享 10 案）：9/29 瀏覽器實測要 DSM 帳號，但 DSM 登入牆在 JS 外殼後面、自動探測只看到 HTTP 200，所以 verdict 停在 `reachable_unknown`。處置同上，但**不要**把它和上面那 18 案加成一個「需登入 28 案」——證據等級不同。
- `reachable_unknown`：頁面打得開但我們還不會讀它。要先用**真實瀏覽器**確認裡面真的有 PDF、以及列檔方式，再評估加 adapter。自動探測刻意不替 JS 外殼下結論，所以這個狀態代表「待人工確認」而不是「已確認可用」。
- `unreachable`：對方主機掛了或連結已死。可與 `first_seen` 對照判斷死多久。

---

## 13. 同步日誌出現「先前打不開的來源現在有回應了」

### 症狀
```
🔁 重測 12 案
🟢 先前打不開的來源現在有回應了（1 案）
   · 112建字第0123號 SharePoint → 可開啟但未支援（實測）——請確認是否已可取得資料
```

### 說明
這**不是錯誤**，是刻意要你看見的訊號：那個來源先前判定需登入或連不上，這次回了
HTTP 200。可能是承造人改了權限。

恢復偵測存在的理由是：手寫的「需登入」結論會過期，而恢復如果無聲無息，等於沒偵測
到（實測手寫結論三天就開始偏離現實）。

### 該做什麼
1. 用瀏覽器打開該建案的來源連結，確認是否真的能列出 PDF。
2. 能列檔 → 評估是否加 adapter，或看 link_resolver 現在解不解得開。
3. 仍不能 → 不必處理，下一輪（7 天後）會再測。狀態會留在 `reachable_unknown`，不會謊報成已支援。

⚠️ `reachable_unknown` 只代表「URL 回了 200」，**不代表內容可取得**。自動探測只認
URL 層級證據，不讀 body 關鍵字——那樣判斷曾經把 Dropbox 與 Synology gofile 都判錯。

---

**最後更新**: 2026-10-02
