# geoBingAn 建案監測同步工具

自動同步各縣市建案監測 PDF 到 Google Drive，並上傳到 geoBingAn Backend API 建立監測報告。支援多城市（PDF 列表或 CSV 匯入）。

## 📊 系統概況（2026-10-02）

> ⚠️ 本表為靜態快照、僅在重大變化時手動更新；**即時數據以下方
> [線上追蹤報告](#-線上追蹤報告)為準（每日自動更新）**。

| 項目 | 數量 | 說明 |
|------|------|------|
| 政府清單建照 | 440 筆 | 建管處清單動態抓取（#78；原寫死網址過期 8 個月、只看到 351 筆） |
| 可進同步 | 403 案 | 含 link_resolver 救回與 adapter 接上的非 Drive 來源（#95/#99/#102/#107/#108） |
| 接不到的來源 | 37 案 | `state/unsupported_sources.json`，每 7 天實測。**自動探測確認需登入 18 案**（SharePoint 16、Google 非資料夾 2）；另 10 案 Synology 自動探測只能測到「可開啟」、9/29 **瀏覽器**實測為需 DSM 帳號。兩者證據等級不同，不併成一個數字。這部分是揭露合規問題，非工程問題 |
| 已上傳至究平安 | 1,179 份 | 永久去重歷史（`upload_history_all.json`，2026-04-13 起）；上傳目前依營運要求暫停 |
| 建案 PDF inventory | 39,551 個 | 已對應建案資料夾的 PDF（state/pdf_inventory.json，每日更新） |
| 建案名稱覆蓋 | 477/571 筆（83%） | API 優先 + 6 來源交叉比對（registry 母體隨清單成長而變大） |
| 每日排程 | 10:00 | launchd 觸發：同步 → 上傳 → 名稱比對 → 報告 → GitHub |
| 執行時間 | ~25 分鐘 | 上限 `MAX_RUNTIME_SECONDS=3600` 看門狗（#98） |

### 📋 線上追蹤報告

👉 **[建照監測追蹤報告](https://htmlpreview.github.io/?https://github.com/GeoThings/geoBingAn-pdf-sync-tool/blob/main/docs/index.html)** 👈

報告包含：建案同步狀態、究平安對應情況、即時警戒值標記、建案名稱（覆蓋率見上方系統概況）、可搜尋篩選

**功能特色：**
- ✅ 檔名日期智慧解析（民國年/西元年 9 種格式，含裸民國年前綴+MMDD）
- ✅ 依檔名日期過濾上傳（非 Google Drive 修改時間）
- ✅ JWT Token 自動刷新（過期前 5 分鐘自動更新）
- ✅ 每日全量掃描（完整翻頁 + 429/5xx 重試）＋ PDF inventory 落盤（月度趨勢/decline 分析資料源）
- ✅ 跨 process 安全的 state 管理（flock + read-merge-write + atomic replace）
- ✅ 上傳重試機制（503 指數退避，502/504 不重試避免重複）
- ✅ JWT Token 共用模組（jwt_auth.py，thread-safe）
- ✅ Shell 級聯失敗保護（步驟失敗自動跳過下游）
- ✅ 支援每日 cron job 自動執行
- ✅ 線上追蹤報告自動更新
- ✅ 環境變數管理（.env 檔案，向後相容 fallback）
- ✅ 建管處清單動態抓取（從發布頁解析當前 PDF 連結，失效自動退回靜態網址；PR #78）
- ✅ 告警確實送達：ClickUp 留言＋error 級 @ 人、去重/升級/每 7 天提醒/恢復通知（PR #79）
- ✅ 解析預算守門：後端日上限 US$20（上傳＋重推共用、強制裁切）、單次門檻需 --yes、先預留後退還（PR #80／#85）
- ✅ 解析引擎健康探測：上傳前先看近 24h 我方報告——帳戶無餘額或 worker 停擺就不上傳（exit 5＝EXIT_PARSER_HELD）並告警；**看不到資料時沿用先前狀態**（沒有證據 ≠ 健康），held 由每日 1 份 canary 探路解除；隔日 08:20 自動放行卡住的報告（`steps/drain_stuck.py`）
- ✅ 健康檢查（項目以 `health_check.DEFAULT_CHECKS` 為準，文件不抄數量）：JWT Token／磁碟空間／同步狀態／排程 Job／清單新鮮度／雲端硬碟清單／名稱比對／來源資料夾／未支援來源／同步錯誤／待送告警
  - 2026-12-14 拿掉只為 v2（riskmap.today）而存在的四項：API 連線／解析積壓／解析預算／上傳暫停（slayer 於 ClickUp z956jf7zrd 指名）。健檢自此不對 v2 發任何請求。
  - 代價記在這裡：**不再有任何地方能分辨「v2 關站了」和「只是 token 過期」**——2026-11-09 就是靠「API 連線」回 200 才查出報告停更 10 天的真因是沒換 token。
- ✅ 自動化測試（pytest ＋ GitHub Actions CI，兩個 Python 版本各跑整套；數量以 `pytest -q` 的輸出為準，不抄進文件）
- ✅ 多城市支援（cities.json 配置，PDF 或 CSV 資料來源）
- ✅ Refresh Token 自動輪替（API 回傳新 token 時自動寫回 .env）

詳見文件：
- [建照監測追蹤報告](https://htmlpreview.github.io/?https://github.com/GeoThings/geoBingAn-pdf-sync-tool/blob/main/docs/index.html) 📊 線上即時查看
- [問題排解指南](docs/troubleshooting.md) 🔧 常見問題解決方案
- [系統架構設計](docs/architecture.md) 🏗️ 模組架構與設計決策

---

## 🎯 工具定位

**這是一個多縣市建案監測自動化工具**，負責：
1. ✅ 從各縣市政府同步建案 PDF 到 Google Drive（支援 PDF 列表或 CSV 匯入）
2. ✅ 從 Google Drive 上傳 PDF 到 geoBingAn Backend API（AI 分析）
3. ✅ 建案名稱交叉比對（6 個資料來源）
4. ✅ 產生追蹤報告（HTML/CSV）+ 週報 PDF 上傳 ClickUp
5. ✅ 全自動排程（cron：每日健檢 / 週一同步 / 週五總結）
6. ✅ CI 測試保護（GitHub Actions，`test (3.11)`／`test (3.12)` 兩個具名 check 各跑整套）

**後端負責（不由此工具處理）**：
- AI 分析（Gemini 2.5/3.0 Pro）
- 建立 Report 和 ConstructionProject
- 檔案儲存（S3 或本地）
- JSON 資料儲存

---

## 🚀 快速開始

### 1. 安裝依賴

```bash
# 建立虛擬環境
python3 -m venv venv
source venv/bin/activate

# 安裝套件
pip install -r requirements.txt
```

### 2. 設定 Google Drive 認證

1. 前往 [Google Cloud Console](https://console.cloud.google.com/)
2. 建立 Service Account
3. 下載 JSON 金鑰並儲存為 `credentials.json`
4. 將 Service Account email 加入共享雲端的協作者

### 3. 設定環境變數

複製範例並填入你的認證資訊：
```bash
cp .env.example .env
# 編輯 .env 填入以下資訊
```

**.env 必要設定：**
```bash
# Google Drive
GOOGLE_CREDENTIALS=./credentials.json
SHARED_DRIVE_ID=your-shared-drive-id

# geoBingAn API 認證
JWT_TOKEN=your_access_token           # Access Token（會自動刷新）
REFRESH_TOKEN=your_refresh_token      # Refresh Token（有效期 7 天）
USER_EMAIL=your_email@example.com
USER_ID=your-user-id
GROUP_ID=your-group-id
GROUP_NAME=your-group-name

# API 端點
GEOBINGAN_API_URL=https://riskmap.today/api/reports/construction-reports/upload/
GEOBINGAN_REFRESH_URL=https://riskmap.today/api/auth/auth/refresh_token/

# ClickUp 週報上傳
CLICKUP_TOKEN=your-clickup-token      # 從 ClickUp Settings > Apps 取得

# 告警（Email 為 error 級的送達通道；ClickUp 降為紀錄；LINE Notify 已停服）
ALERT_EMAIL_TO=you@example.com        # error 級告警寄到這裡（實測唯一會推播到手機）
# Google 應用程式密碼（個人帳號設定，勿提交）
# ⚠️ 註解要自己一行：dotenv 只有在 `#` 前面已經有值時才剝行尾註解，
#    寫成 `ALERT_SMTP_PASSWORD=  # ...` 會把整串註解當成密碼，
#    於是「沒設定」會被誤判成「設定了但寄不出去」，告警通道無聲死亡。
ALERT_SMTP_PASSWORD=
ALERT_SMTP_HOST=smtp.gmail.com        # 預設值，通常不用改
HEALTHCHECK_CLICKUP_TASK_ID=xxxxxxxx  # 告警留言要貼的 task（紀錄用）
ALERT_MENTION_USER_ID=48123565        # ClickUp @ 對象（⚠️ 對 token 擁有者本人無效）
ENABLE_MACOS_NOTIFY=true              # 輔助通道

# 上傳節流與解析預算守門（後端解析受 OpenAI 專案花費上限硬性節制）
MAX_UPLOADS=15                        # 夜間每日上限（穩態約 6 份/日；0=不限，有打爆後端預算風險）
COST_PER_REPORT_USD=0.3               # 單筆解析估算成本
DAILY_BUDGET_USD=20                   # 後端解析日上限（上傳＋重推共用，約 66 份）
BUDGET_CONFIRM_USD=15                 # 單次估算超過此值需 --yes
```

### 4. 執行

#### 快速執行：
```bash
# 完整流程（同步 + 上傳 + 報告）
./run_weekly_sync.sh

# 只同步特定城市
python3 -m geobingan_sync.steps.sync_permits --city taipei

# 只上傳 PDF
python3 -m geobingan_sync.steps.upload_pdfs

# 健康檢查
python3 health_check.py
```

#### 自動排程設定（launchd + pmset wake schedule）：
```bash
# 步驟 1: 安裝 launchd 排程（移除舊 cron）
./setup/setup_launchd.sh

# 步驟 2: 設定 pmset 喚醒 schedule（必要 — 否則 Mac 睡眠時排程不會跑）
sudo pmset repeat wakepoweron MTWRFSU 07:55:00

# 排程內容：
# 每日 08:00 — 健康檢查（項目以 health_check.DEFAULT_CHECKS 為準）
# 每日 10:00 — 完整同步（核心 PDF 同步 + 上傳 + 報告 + Git push）
#              週一額外產 sync 週報 PDF 上傳 ClickUp
# 週五 17:00 — 總結週報（summary 週報 PDF）

# 管理指令：
launchctl list | grep geobingan                                    # 查看狀態
launchctl kickstart gui/$(id -u)/com.geothings.geobingan.weeklysync  # 手動觸發
pmset -g sched                                                      # 查看 wake schedule
./setup/uninstall_launchd.sh                                              # 卸載
```

> **為什麼需要 pmset？** macOS launchd `StartCalendarInterval` **不會主動喚醒 Mac**。若 Mac 在排程時間處於睡眠狀態，job 會完全跳過（不像 cron 也不會補跑）。`pmset wakepoweron` 讓 Mac 在排程前自動醒來、launchd 才能準時觸發。
>
> ✅ **2026-06-09 ROOT CAUSE RESOLVED — repo 必須放在 `~/Developer/` 不能放在 `~/Documents/`**：原因是 macOS `Desktop & Documents` iCloud Drive 同步把 Documents 接管成 `com.apple.CloudDocs` FileProvider domain、會偶發性拒絕 launchd-spawn 出來的 bash read、造成 18 天 silent fail（exit 78 EX_CONFIG、stderr 0 bytes）。詳見 [`docs/architecture.md` 的「Auto-trigger 失敗 root cause」段](docs/architecture.md)。<br>**重要 setup 步驟**：clone 後務必驗證 `xattr ~/Developer/geoBingAn-pdf-sync-tool` 不要出現 `com.apple.file-provider-domain-id`。

#### 查看日誌：
```bash
tail -f logs/weekly_sync_*.log
```

---

## 📋 核心腳本說明

### `geobingan_sync/steps/sync_permits.py`
從各縣市政府同步建案 PDF 到 Google Drive（支援多城市）

**功能：**
- 支援兩種資料來源：政府 PDF 列表（`source_type: pdf`）或 CSV 匯入（`source_type: csv`）
- **清單動態抓取（PR #78）**：先從建管處發布頁（`list_page_url`）解析當前的清單 PDF 連結再下載；解析失敗、非 2xx 或內容非 PDF 時自動退回靜態 `pdf_list_url`。政府改版會換 relfile 路徑，寫死網址曾讓工具同步過期清單 8 個月（351 → 440 筆）
- **清單指紋**：每次同步記錄清單檔名／建照數／內容 hash；內容變更時發資訊性通知（新增 N 筆／移除 M 筆），**退回靜態備援或 >60 天未更新則由健康檢查告警**——否則上面那個 fallback 會靜默退化回原本的 bug
- 解析建案代碼和 Google Drive 連結
- 自動建立資料夾並複製 PDF 到共享雲端（5 thread 並行）
- 斷點續傳、增量同步
- `--city` 參數指定城市或 `--city all` 處理所有啟用城市

**多城市配置（cities.json）：**
```json
{
  "cities": [
    {"id": "taipei", "source_type": "pdf",
     "list_page_url": "https://cmo.gov.taipei/cp.aspx?n=DDC36EA7C18D67F2",
     "pdf_list_url": "https://...",
     ...},
    {"id": "newtaipei", "source_type": "csv", "csv_path": "./data/newtaipei.csv", ...}
  ]
}
```

**CSV 格式（data/example_permits.csv）：**
```csv
permit_no,source_url,name
112建字第0238號,https://drive.google.com/drive/folders/ABC,建案名稱
```

---

### `geobingan_sync/steps/upload_pdfs.py`
依**檔名日期 30 天滾動窗**，從 Google Drive 上傳 PDF 到 geoBingAn Backend API

**功能：**
- 掃描 Google Drive 中的建案 PDF
- 依**檔名日期**（非 Drive 修改時間）過濾 30 天滾動窗；`--catchup-days N` 可放大窗口補掃
- 呼叫 Backend API `/api/reports/construction-reports/upload/` 上傳 PDF
- 自動建立 Report（後端 LLM 解析；provider-neutral，預設 gpt-5.5 + 備援鏈）
- JWT Token 自動刷新（過期前 5 分鐘）
- 每次完整翻頁掃描（舊的 24h 掃描快取已移除）；靠永久 history 去重，不會重傳
- 避免重複上傳

**設定（.env）：**
```bash
MAX_UPLOADS=15                  # 夜間每日上限（0=不限）
DELAY_BETWEEN_UPLOADS=2         # 上傳間隔 2 秒
COST_PER_REPORT_USD=0.3         # 單筆解析估算成本
DAILY_BUDGET_USD=20             # 日上限（與後端實際節流對齊；上傳＋重推共用）
BUDGET_CONFIRM_USD=15           # 單次估算超過此值需 --yes
```

**解析預算守門（PR #80／#85）**：後端解析成本受 OpenAI 專案花費上限硬性節制，額度是**每日 US$20**（2026-09-16 與後端確認），一次大量上傳曾把當日額度打爆、後續 116 份卡 pending 一整天沒人發現。上傳與手動重推**共用同一份日額度**，兩者走同一把鎖、同一份帳本，流程固定為四步：

1. **單次門檻**：對「原始請求量」估算（份數 × 單價），超過 `BUDGET_CONFIRM_USD` 且未帶 `--yes` 即擋下（exit 3）。夜間配合 `MAX_UPLOADS` 永遠不會觸發，只擋人為大批次。
2. **日上限原子預留**：在跨程序鎖內「讀今日餘額 → 算可放行份數 → 立刻計入」；投影超過日上限就裁切為今日剩餘可容納份數（保留最新），耗盡則擋下（隔日重置，日界以台北日曆日計、午夜重置，與後端閘門對齊）。**`--yes` 不會放寬日上限**——它只解單次門檻，若兩者共用一個旗標，任何合法的大批次都會順帶突破後端硬限。真要超支得另外明講 `--override-daily-budget REASON`（排程不帶）。**手動重推請走 `steps.retry_parse`**，它在送出前用同一個 `reserve` 取得額度；事後記帳（`--reconcile-retry`）擋不住競態，只作為補救。
3. **POST 前日期守門**：每份在下載完成、送出前確認日期仍等於預留日期；已跨日則停止本批次、該份不寫歷史，留待下次在新的一天重新預留。
4. **預留預設視為已消耗**：只有 4xx 明確拒絕立即退 1 份；5xx／逾時／未知例外保守計入；結束（含 Ctrl-C）只退還從未嘗試的份數，且只作用於預留當日。

```bash
python3 -m geobingan_sync.steps.upload_pdfs --catchup-days 14        # 補掃：放大檔名日期窗（history 去重不重傳）
python3 -m geobingan_sync.steps.upload_pdfs --catchup-days 62 --yes  # 大批次：仍受日上限裁切
python3 -m geobingan_sync.budget --show                              # 今日消耗（上傳＋重推）／估算成本
python3 -m geobingan_sync.steps.retry_parse --ids-file IDS.txt       # 重推卡住的報告（先預留日額度再送出）
python3 -m geobingan_sync.steps.drain_stuck --days 7 --max 20        # 放行我方近 7 天卡住的（先探健康、再預留、再送；launchd 08:20 自動跑）
python3 -m geobingan_sync.steps.upload_pdfs --skip-parser-health     # 人工確認後繞過解析引擎探測（探測異常時預設 exit 5 不上傳）
#   exit 0=完成 / 3=預算擋下 / 4=有報告查不到狀態（**不等於沒有待重推**，排除後重跑）
python3 -m geobingan_sync.budget --reconcile-retry 55                # 事後補記（不預留，僅補救用）
python3 -m geobingan_sync.budget --set 15                            # 校正今日上傳份數
```

**狀態追蹤：**
```
state/uploaded_to_geobingan_7days.json   # 近期上傳（本機）
state/upload_history_all.json            # 永久上傳歷史（git 追蹤、去重）
state/upload_budget.json + .lock         # 當日解析預算帳本（本機、flock、跨日歸零、台北午夜換日）
```

**API 呼叫：**
```bash
POST /api/reports/construction-reports/upload/
Headers:
  - Authorization: Bearer <JWT_TOKEN>
Body (multipart/form-data):
  - file: PDF 檔案
  - group_id: "user-group-id"
```

---

### `geobingan_sync/steps/match_permits.py`
建案名稱交叉比對工具，整合 6 個資料來源匹配建照號碼與建案名稱

**功能：**
- 從台北市政府 PDF、Google Drive、riskmap.today API 等 6 個來源交叉比對
- 即時從 construction-alerts API 取得警戒值和建案名稱
- 支援手動確認名稱（覆寫自動匹配結果）
- 產出 `state/permit_registry.json`（git 追蹤，供報告生成使用）

**執行：**
```bash
python3 -m geobingan_sync.steps.match_permits
```

**輸出：**
```
state/permit_registry.json    # 396 筆建案，362 筆有名稱（91%）
```

---

### `generate_permit_tracking_report.py`
生成建案追蹤報告，整合台北市政府建案清單與究平安系統資料

**功能：**
- 下載台北市政府最新建案清單 PDF
- 從究平安 API 取得所有監測報告
- 比對建案與系統報告的對應關係
- 載入警戒值資料並標記異常
- 生成 HTML 和 CSV 格式的追蹤報告

**輸出檔案：**
```
state/permit_tracking_report.html  # 互動式 HTML 報告
state/permit_tracking.csv          # CSV 資料匯出
```

**執行：**
```bash
python3 -m geobingan_sync.steps.generate_permit_tracking_report
```

---

### `run_weekly_sync.sh`
自動執行完整流程的 Shell 腳本

**執行順序：**
1. `sync_permits.py` - 同步最新 PDF 到 Google Drive
1.5. `refresh_pdf_inventory.py` - 重新整理雲端硬碟 PDF 清單 ＋ 月度監測趨勢（**不依賴 v2，也不吃前面任何一步的旗標**）
2. `upload_pdfs.py` - 上傳檔名日期 30 天窗內的 PDF 到 Backend（含解析預算守門）
3. `match_permits.py` - 建案名稱交叉比對（6 來源）
4. `generate_permit_tracking_report.py` - 生成追蹤報告
5. Git push - 更新線上報告
6. `generate_weekly_report.py` - 產生週報 PDF 並上傳到 ClickUp

**自動化功能：**
- 執行狀態追蹤（`state/sync_status.json`）
- 失敗時發送告警：貼 ClickUp 並 @（連日失敗不重發、恢復時發恢復通知）；Token 過期同樣走 ClickUp
- 完成時發送摘要通知（macOS，輔助）
- 步驟 2 可用 `.pause_upload` 旗標暫停上傳（後端解析停擺或預算未確認時），其餘步驟照常
- 週報 PDF 自動產生並上傳 ClickUp
- 錯誤處理與自動清理

**日誌管理：**
- 日誌檔案：`logs/weekly_sync_YYYYMMDD_HHMMSS.log`
- 自動清理超過 30 天的舊日誌

**手動執行：**
```bash
./run_weekly_sync.sh

# 查看日誌
tail -f logs/weekly_sync_*.log
```

**查看執行歷史：**
```bash
# 查看狀態追蹤
python3 -c "from geobingan_sync.sync_status import SyncStatus; SyncStatus().print_summary()"
```

---

## ⏰ 定期執行設定

預設使用 launchd + pmset、設定步驟見上方「🚀 快速開始 → 自動排程設定」段。Cron 已棄用（macOS 睡眠不補跑、與 launchd 衝突）。

---

## 🔔 告警與通知（PR #79）

> 2026-09 復盤：告警其實一直有在發（Token 到期連喊四天、「上傳暫停 N 天」連發 25 天），但都落在沒人訂閱、沒 @ 人、同一句話天天洗版的 ClickUp task 裡——真正的盲點是**告警沒有到達人**。以下設計就是為了這件事。

### 通道

| 通道 | 狀態 | 用途 |
|------|------|------|
| **Email**（`ALERT_EMAIL_TO`） | **error 級的送達通道** | 2026-09-16 實測唯一會推播到手機。健康檢查由 launchd 自行執行、沒有互動 session，故用 Gmail SMTP + 應用程式密碼自行寄送 |
| ClickUp 留言（`HEALTHCHECK_CLICKUP_TASK_ID`） | 紀錄 | 所有告警都留一份；**但對 token 擁有者本人不會推播**——機器人用他的帳號發文，ClickUp 會把自我 @ 的 tag block 吃成空的、也不通知自己發的留言（實測確認） |
| macOS 系統通知 | 輔助 | launchd 下權限受限常送不到，只在人在電腦前時有效 |
| LINE Notify | 已停服 | 設定保留但無效 |

> **送達判準分兩級**：需打擾的事件（error 的新增／升級／提醒／**恢復**）以 **Email 成功**為準（ClickUp 只算紀錄）；只有 warning 時以 ClickUp 為準（純紀錄、不打擾）。未設定 Email 時退回看 ClickUp，避免整條通道卡死不發。

### 去重與升級（`geobingan_sync/alert_state.py`）

每個告警只在**新出現 / warning→error 升級 / 每 7 天提醒一次 / 解除（發恢復通知）**時送出，其餘抑制。狀態檔 `state/alert_state_<producer>.json`：健康檢查與同步結果**各自一個 namespace**（共用會把對方的項目誤判成已恢復）。採 **plan → send → commit**：**真正會到人的通道**送達才寫入狀態，失敗或例外則保留舊狀態、下一輪重試。不帶 `--notify` 的乾跑為唯讀，不會悄悄把問題標成「已看過」。


**除了 ok／warning／error，還有第四種結果：`skip`＝沒有檢查**（PR #127；2026-12-14 起**暫時沒有任何檢查會回它**，唯一的生產者「解析積壓」已隨 v2 移除，語意與渲染保留給下一個量不到的項目）。需要 v2 憑證才量得到的項目**不查也不猜**：報告裡以 ⏭️ 印出理由，但**不算問題、不進告警狀態、不通知**；原本亮著的燈會被關成「⏭️ 不再檢查：X（理由）」而**不是**「✅ 已恢復」——後者是斷言問題解決了。摘要同理：有項目沒查時不印「所有檢查通過」，改印「已執行的檢查都沒有異常」並點名沒查的是哪幾項。**沒查過不算通過。**

判準向 `geobingan_sync/v2_guard.py` 要（與兩支週報、快照共用同一條規則），健檢不抄一份。刻意**不**閘門的是 `check_token`：它是閘門自己的輸入，關掉就沒人會去換 token。

〔歷史，2026-12-14 前〕當時還有三個刻意不閘門的反例：`check_api`（不需要憑證，而且是唯一能分辨「關站了」和「只是 token 過期」的訊號）、`check_pause` 與 `check_budget`（量的是本機的檔）。這三項已隨 v2 退場移除，連同它們的反例測試。

**「網路就緒」只由告警通道決定**（PR #127）：開跑前等 DNS 的那道閘門只等 `alert_channel_hosts()`（ClickUp、SMTP）。原本把被檢查的 v2 和通道混在同一份清單、而就緒要求全部解析成功，於是 v2 關站後會每天誤報「檢查與告警可能失敗」，而告警其實一直送得出去——永遠亮的燈會蓋掉**真的**通道故障。

〔歷史，2026-12-14 前〕當時分成兩群：被檢查對象（`measured_hosts()`）只影響它自己那一項，另給較短的預算。健檢不再對 v2 發請求之後，那一群連同 `MEASURED_DNS_TIMEOUT` 一起移除。

**退場的檢查要關成「不再檢查」，不是「已恢復」**（2026-12-14）：把一項檢查從 `DEFAULT_CHECKS` 拿掉，只會讓它不再出現在 `current` 裡，而狀態機對「上一輪有、這一輪沒有」一律發解除。`RETIRED_CHECKS` 把退場理由餵進 `skipped`，舊告警才會被關成「⏭️ 不再檢查：X（已退場——理由）」；而且只在舊狀態裡還留著它的時候餵，關一次就不再出現，不會變成另一盞永遠亮著的燈。

### 觸發時機

| 事件 | 等級 | 內容 |
|------|------|------|
| 健康檢查異常（項目見 `DEFAULT_CHECKS`） | warning / error／**skip＝沒查** | 一輪一則彙整；error 才 @；skip 不通知、但會在報告裡印出理由 |
| 同步執行失敗／恢復 | error | 錯誤訊息；連日失敗每 7 天提醒；**恢復同樣寄 Email** |
| Refresh Token 過期／即將過期 | error / warning | 請至 riskmap 重新登入更新 `.env` |
| 名稱比對停住 | error（步驟 2.5 連 3 輪沒重建 registry，或 registry 找不到／讀不出筆數）／warning（連 2 輪沒重建、連續失敗次數讀不出來、或發布收據讀不出來／和 registry 對不上；收據還不存在**而且**沒累積到要出聲的失敗時才不出聲——已經記下來的失敗不需要收據也成立） | `permit_registry.json` 是步驟 3 那份監測追蹤報告的建案名稱來源，也是快照「名稱覆蓋」「監測警戒」兩個數字的來源。步驟 2.5 刻意不拖垮整輪，所以 2026-12-31 10:00 那輪（`riskmap.today` 兩次 ReadTimeout）registry 停在 12/29，而摘要、`sync_status`、健檢、快照趨勢四個出口一起失聲——趨勢甚至印「名稱覆蓋：→ 不變」，那個「不變」是資料沒更新造成的假安心。計數規則與步驟 1.5 **同一份實作**，版本錨點是**發布收據**（`state/permit_registry_receipt.json`，由步驟 2.5 在提交 registry 之後自己寫下，計數記在 `state/step_result_match.json`；不從產物內容反推——`max(updated_at)` 會被未來的戳記釘死，「排除未來戳記」會讓版本隨時間自己變動，內容指紋則分不出「什麼都沒走訪到的成功重建」與「別的工具改到 registry」），但歸零條件嚴一級——這一步逐城市各存一次檔，所以要「版本前進」**且**「回報成功」才算斷；健檢那一側不另外實作，直接呼叫帳本自己的判定（只讀不寫），否則被看門狗殺掉的那一輪兩邊會各說各話。收據用 `registry_digest` 綁在它所認證的那份 registry 上（還原舊檔／複製別處的收據／別的工具改到 registry 都會對不上 → 判準暫時不作數），而「收據不見了」不算發布。所有城市都發布完之後才出錯（例如寫 URL 404 CSV 失敗）不計入連續輪數，但摘要會講；v2 不可用時這一步是刻意跳過的，所以這一項沒有天數判準，不會把那段正常停擺報成故障（Q-226） |
| 雲端硬碟清單落後 | error（同步有跑、清單沒跟上／步驟 1.5 連 3 輪沒更新）／warning（步驟 1.5 連 2 輪沒更新、>14 天沒更新、或連續失敗次數讀不出來） | 月度監測趨勢唯一的資料源。2026-10-02 起它跟著上傳步驟一起停了 74 天，結果從另一個出口冒出來：一則「2026-11 監測報告下滑 100%（0 份）」的假警報。**連續失敗次數由步驟 1.5 自己寫**，數的是「`last_scan` 沒有前進的輪次」：進掃描前先記一筆 `pending`（卡死被看門狗殺掉時由下一輪回頭認定成失敗），計數與清單版本綁在一起——確認版本一動連續就歸零（讀不出版本時不歸零——「不知道」不是「變了」），所以掉帳大多會自己癒合，健檢也只在「這筆帳記的就是現在這一版」時才採信（`state/step_result_inventory.json`），健檢只讀不數——相對判準會跟著 `last_run` 在連假凍結，2026-12-24 的逾時就這樣過了四輪綠燈（`pdf-sync/Z-1228-1`） |
| 清單新鮮度 | error（退回靜態備援）／warning（>60 天未更新） | 動態解析失效時會靜默同步過期清單，必須知道 |
| 來源資料夾由活轉死 | error | 近 7 天新失效＝資料流失訊號（對應 111建字第0311號 253 份消失） |

---

## 📁 專案結構

```
geoBingAn-pdf-sync-tool/
├── run_weekly_sync.sh           # 進入點：每日自動同步（launchd 10:00）
├── run_friday_report.sh         # 進入點：週五總結週報
├── health_check.py              # 進入點：每日健康檢查（項目見 DEFAULT_CHECKS；異常去重後貼 ClickUp、error 級 @）
│
├── geobingan_sync/              # 共用模組 package
│   ├── config.py                #   設定載入（REPO_ROOT/.env）
│   ├── city_config.py           #   多城市設定（data/cities.json）
│   ├── drive_utils.py           #   Drive 掃描（paginate_files_list 翻頁+retry）
│   ├── jwt_auth.py              #   JWT Token 管理（thread-safe）
│   ├── filename_date_parser.py  #   檔名日期解析
│   ├── permit_utils.py          #   建照號碼正規化 + 名稱提取
│   ├── notify.py                #   通知模組（ClickUp 留言 + @ mention；macOS 輔助）
│   ├── alert_state.py           #   告警去重/升級狀態機（plan→send→commit、namespace 分檔）
│   ├── budget.py                #   解析預算守門（估算/門檻/日額度帳本/預留退還）
│   ├── list_fingerprint.py      #   政府清單指紋（更新偵測／靜態退回／停更）
│   ├── sync_status.py           #   狀態追蹤模組
│   ├── report_template.py       #   HTML/CSV 報告模板
│   ├── analyze_decline.py       #   月度下滑分析（被 weekly_snapshot 引用）
│   └── steps/                   #   pipeline 步驟（python3 -m 呼叫）
│       ├── sync_permits.py      #     同步 PDF from 台北市政府
│       ├── upload_pdfs.py       #     上傳 PDF to Backend API
│       ├── match_permits.py     #     建案名稱 6 來源交叉比對
│       ├── generate_permit_tracking_report.py  # 建案追蹤報告（HTML）
│       ├── generate_weekly_report.py           # 週報 PDF + ClickUp
│       ├── record_sync_result.py               # 執行結果記錄
│       ├── network_ready.py                    # 網路就緒檢查
│       └── weekly_snapshot.py                  # 週快照 + 月度趨勢告警
│
├── tools/cleanup_stale_folders.py  # 維運工具：清失效 Drive 連結
├── setup/                       # setup_launchd / setup_cron / uninstall_launchd
├── data/cities.json             # 多城市設定檔
├── launchd/                     # launchd plist
│
├── .env / credentials.json      # 秘密（需自行建立，勿提交）
├── state/                       # 狀態追蹤（registry / 上傳歷史 / pdf_inventory…）
├── logs/                        # 執行日誌
├── docs/                        # 技術文檔 + 線上追蹤報告
└── tests/                       # 自動化測試（306 tests）
```

---

## 🔍 狀態追蹤

### `state/sync_permits_progress.json`
記錄已同步的建案（從台北市政府）
```json
{
  "processed": ["112建字第0001號", "113建字第0008號", ...],
  "errors": [],
  "restricted": []
}
```

### `state/uploaded_to_geobingan_7days.json`
本機的近期上傳記錄（檔名中的 `7days` 為歷史遺留，與實際窗口無關；跨機器的去重以 git 追蹤的 `upload_history_all.json` 為準）
```json
{
  "uploaded_files": [
    "112建字第0087號/北士科服務中心監測日報20251229.pdf",
    "111建字第0252號/1141222 25觀測報告.pdf",
    ...
  ],
  "errors": []
}
```

### `state/sync_status.json`
執行狀態追蹤與歷史記錄
```json
{
  "last_run": "2026-03-09T12:00:00",
  "last_status": "success",
  "stats": {
    "total_runs": 52,
    "success_count": 50,
    "failure_count": 2,
    "total_synced_pdfs": 1234,
    "total_uploaded_pdfs": 567
  },
  "history": [
    {
      "date": "2026-03-09",
      "status": "success",
      "synced": 45,
      "uploaded": 12,
      "duration_seconds": 3600
    }
  ]
}
```

### 重置狀態

```bash
# 清除本機近期上傳記錄（去重仍以 git 追蹤的 upload_history_all.json 為準，不會因此重傳）
rm state/uploaded_to_geobingan_7days.json

# 清除同步記錄（重新同步所有建案）
rm state/sync_permits_progress.json

# 清除所有狀態
rm state/*.json
```

---

## 🔧 故障排除

詳細問題排解請參考：**[docs/troubleshooting.md](docs/troubleshooting.md)**

### 常見問題快速解答

| 問題 | 解決方案 |
|------|----------|
| 腳本卡住不動 | 死鎖問題，已在 v2.1.0 修復 |
| 401 Unauthorized | JWT Token 過期，會自動刷新 |
| 500 Server Error | 檢查 API 端點是否正確 |
| 504 Timeout | 大型 PDF，增加 timeout 設定 |

### 1. Google Drive 認證失敗

```
❌ 找不到 Service Account 金鑰
```

**解決：**
```bash
# 確認檔案存在
ls -la credentials.json

# 確認 JSON 格式正確
python3 -m json.tool credentials.json
```

### 2. JWT Token 過期

```
❌ 401 Unauthorized - Token has expired
```

**解決：**
- v2.1.0 已內建自動刷新機制
- 確認 `.env` 中有設定 `REFRESH_TOKEN`
- Refresh Token 有效期 7 天，過期需重新登入取得

### 3. PDF 上傳失敗

可能原因：
- API 速率限制 → 增加 `DELAY_BETWEEN_UPLOADS`
- PDF 格式不支援 → 檢查 Backend 日誌
- 認證過期 → Token 會自動刷新

---

## 📊 監控

### 查看處理統計

```bash
# 已同步建案數量
python3 -c "
import json
with open('state/sync_permits_progress.json') as f:
    data = json.load(f)
    print(f'已處理建案: {len(data[\"processed\"])}')
    print(f'錯誤: {len(data[\"errors\"])}')
"

# 已上傳 PDF 數量
python3 -c "
import json
with open('state/uploaded_to_geobingan_7days.json') as f:
    data = json.load(f)
    print(f'已上傳: {len(data[\"uploaded_files\"])}')
    print(f'失敗: {len(data[\"errors\"])}')
"
```

### 查看最新日誌

```bash
# 查看最新週期執行日誌
tail -100 logs/weekly_sync_*.log | tail -100

# 即時監控
tail -f logs/weekly_sync_*.log
```

---

## 🔐 安全性

### 敏感檔案管理

**不要提交到 Git：**
- ❌ `.env` - 環境變數（含 Token 等敏感資訊）
- ❌ `credentials.json` - Service Account 金鑰
- ❌ `state/*.json` - 可能包含敏感資訊
- ❌ `*.log` - 執行日誌

這些檔案已在 `.gitignore` 中排除。

**安全的檔案（可提交）：**
- ✅ `.env.example` - 環境變數範本（不含實際值）
- ✅ `config.py` - 設定載入器（從 .env 讀取，不含硬編碼值）

### 權限最小化

Service Account 只需要：
- Google Drive API - 讀取權限
- 共享雲端 - 檢視者權限

---

## 📝 版本歷史

### v4.8.0 (2026-10-02) — 來源涵蓋擴大／非 Drive adapter／可見性修正

**來源涵蓋：清單 440 筆建照中可進同步的從 366 → 403 案，接不到的從 41 → 37 案**

- ✅ **PR #99** 清單解析抓任何 http(s) 連結（不限 Drive），folder id 抽取限定 Drive 主機（其他空間常帶 `?id=`，寬鬆比對會抓出假 folder id）；母體 366 → 393 案。舊版只抓 `drive.google.com` 開頭，71 案在此被當「無連結」丟掉——`link_resolver` 模組測過了，但正式管線只餵到 2 個候選而不是 73 個
- ✅ **PR #95** 間接連結解析：來源不是 Drive 資料夾時（Google Sites 頁面、短網址）再走一步找出背後的 Drive 資料夾，**恰好一個才採用**（有歧義寧可放棄，猜錯會把別人的資料夾掛到這個建案）；實測 73 個非 Drive 連結救回 30 個。含逐跳 SSRF 防護與 14 天快取
- ✅ **PR #102／#107／#108** 非 Drive 來源 adapter：redsun 3 案 104 份、pCloud 1 案 44 份、Dropbox 整包 3 案 269 份，合計 **7 案 417 份**。白名單分「精確主機」與「網域後綴」兩個獨立欄位；逐跳守門在**每次請求之前**驗 scheme／port／主機／跳數（交給 requests 自動跟隨等於把主機邊界還給對方）；bundle 另有解壓後總量、成員數、zip-slip 與逐成員 magic bytes 檢查
- ✅ **PR #100** 已失效的來源資料夾改為定期重驗（7 天），不再永久跳過。404 有兩種成因：資料夾真的被刪，或**公開分享被取消**（隨時可改回來）；原本標過一次就再也不重打 API，實測 66 個建照被卡住、其中 38 個我方已有 2,107 份 PDF。狀態欄位改為只記「**有定論**」的觀測——讓 error／逾時覆寫會同時造成復活漏認與資料流失漏報
- ✅ **PR #101** PDF 頁尾頁碼被黏進網址，把 19 個**活著的**來源判成失效（1,125 份 PDF）；去頁碼要有邊界，否則會誤傷網址裡本來就有的 `/19/37`

**可見性：三類「靜默失敗」修正**

- ✅ **PR #103** 接不到的來源變成可追蹤名單（`unsupported_sources.json`）並納入健康檢查。「近期新增」比的是 `baseline_since` 而非每筆 `first_seen`——追蹤剛開始時每筆都很新，第二輪就誤報 41 件
- ✅ **PR #104** 計數由**產生端**寫成資料，不再從日誌人話裡 grep 回推：實測 119 輪的 `total_synced` 全都靜默顯示 0。讀不到時回 `None` 而**不是 0**——「未取得」與「量到 0」必須分得開
- ✅ **PR #105** 清單指紋改取「PDF 裡的建照」，不再混入我方解析能力：原本改自己的程式會被記成「政府改了資料」，還會重設停更時鐘。含 `basis` 欄位與遷移
- ✅ **PR #109** 接不到的來源每 7 天**實測**一次並偵測恢復，取代手寫的家族結論（手寫結論三天就偏離現實：4 案裸 IP 自架主機標「需登入」，實測 3 案連不上）。自動探測刻意只認 URL 層級證據，HTTP 200 一律不下結論
- ✅ **PR #106** 上傳要送 `report_date`，否則後端存的是「我們上傳那天」（既有約 1,100 筆維持原值，不回填）

**營運與測試防線**

- ✅ **PR #98** 整體執行時間上限 `MAX_RUNTIME_SECONDS`（預設 3600，正常 15–17 分）看門狗；超時記為獨立錯誤並在 SIGKILL 前留 60 秒讓告警送出（2026-09-27 曾無上限重試 12.2 小時、壓到隔天排程）
- ✅ **PR #94** 檔名日期兩類誤判：西元年中文格式被當民國年（`2026年08月21日` → 民國 26 年）、未來日被採信；兩者一律視為解析失敗
- ✅ **PR #90／#91／#92／#93** 上傳順序改報告日期優先；上傳前探解析引擎健康、隔日 08:20 自動放行；「沒有證據」不等於健康（held 持久化 + canary 探路）；`drainstuck` 的正常結束碼是 **exit 5**（`EXIT_PARSER_HELD`，有意不放行）與 exit 0／6，不該誤報 launchd 鎖死——**exit 4（重推查詢失敗）必須仍告警**，列為正常就會吞掉真正的查詢失敗
- ✅ **PR #96／#97** `.pause_upload` 同時擋住重推（吃同一份額度）；測試不得讀到正式的 `.pause_upload`
- ✅ **PR #86／#87／#88** 自動提交加分支守門（非 main 不 commit）；測試不得真的寄告警信（conftest 防線擋在 `smtplib` 層）；ledger 用自己的時鐘，測試脫離牆上日期
- ✅ **PR #82／#83／#84** 清單指紋與來源資料夾失效偵測；error 級告警改走 Email（實測 ClickUp @ 自己無效）；清單下載路徑可注入，測試不污染正式檔
- 🧪 測試 265 → **900 餘條**（Python 3.11 + 3.12；精確條數見 CI——本 PR 兩度把硬編條數寫過期，故改用不會退化的下限）

### v4.7.0 (2026-09-15) — 名單動態抓取／告警送達／解析預算守門
- ✅ **PR #78** 建管處清單動態抓取：從發布頁解析當前 PDF 連結，失效退回靜態網址（原寫死網址已過期 8 個月，351 → 440 筆、registry +92 案）
- ✅ **PR #79** 告警確實送達：`alert_state.py` 去重／升級／7 天提醒／恢復通知、producer 各自 namespace、plan→send→commit；error 級 @ 人；同步失敗與 Token 過期改走 ClickUp（LINE Notify 已停服）
- ✅ **PR #80** 解析預算守門與健康檢查：`budget.py`（單次門檻 `--yes`、先預留後退還、跨程序鎖、綁定期間、POST 前守門、只退 4xx 明確拒絕）；健康檢查新增「解析積壓」「解析預算」
- ✅ **PR #85** 預算模型改為**日**：後端真實節流是每日 US$20（非月上限），帳本改 `day/uploaded/retried/units`、日界依後端閘門為台北日曆日（#85 曾誤設 UTC，#89 更正）；新增 `steps/retry_parse.py` 讓手動重推走同一把鎖先預留再送出；`--yes` 只解單次門檻不放寬日上限；查詢階段 fail-closed（查不到狀態絕不當成「不需重推」）
- 📌 營運：後端解析成本受 OpenAI 專案花費上限節制（2026-09-14 一次 178 份打爆、116 份卡 pending）；批量上傳前先與後端確認預算；`DAILY_BUDGET_USD=20` 已與後端對齊
- 🧪 測試 265 cases

### v4.6.0 (2026-07-29)
- 🏗️ repo restructure（#72/#74）：模組收進 `geobingan_sync/` package + `steps/`，launchd 進入點留根 plist 零改動；根目錄 30 檔 → 9 檔；merge 後完整實機驗證通過
- ✅ 抽出 `select_pdfs_to_upload()` 純函式（#64/#73）：候選過濾可單元測試；順修 production cutoff 帶時分秒錯殺 cutoff 當日報告的 bug
- ✅ parser 支援裸民國年前綴+MMDD（#75，裕光東湖 case）：全量 diff 0 regression、救回 70 筆（意外含 `112/`、`114.11/` 民國年資料夾前綴）
- ✅ catchup 180 天補傳 380/380（裕光東湖 5 份 + #65 截斷時代 1/30–4/29 窗口漏網）；累計補回 546 份
- 🧪 測試 175 → 193

### v4.5.0 (2026-07-28)
- ✅ `drive_utils.paginate_files_list()` 共用 helper（#67/#68）：nextPageToken 翻頁到底 + fields 自動補 + 429/5xx 指數退避重試 + 持久失敗 raise（fail-closed）；全 repo 5 份翻頁實作收斂為 1
- 🐛 修 `sync_permits.list_files_recursive` 未翻頁（同步端 >1000 檔截斷，#67）與 upload fallback 未翻頁
- 🧹 刪死碼 `list_project_folders` 與死快取機制（每上傳白序列化 ~3MB；state 檔載入時自動瘦身）（#69）
- ✅ 新增 `state/pdf_inventory.json`：建案 PDF inventory（已成功對應建案資料夾的 PDF 清單），月度趨勢告警/decline 分析的正式資料來源；inventory 未落地前保留 legacy cache fallback（升級零空窗）
- ✅ 根目錄 PDF 告警降噪（ℹ️ 分開計數）；fallback 任一資料夾持久失敗改 fail-closed raise
- 🧪 新增 15 tests（helper/遞迴翻頁/fail-closed/跨模組 inventory contract/升級保護），全套 175

### v4.4.0 (2026-07-28)
- 🐛 修復資料夾列表 1000 上限靜默截斷（PR #65）：Drive 資料夾成長到 1,758 個後，未翻頁的單次查詢截斷 758 個資料夾，其內 PDF 被 folder lookup 靜默丟棄 → 15+ 建案報告從未上傳
- ✅ `list_all_folders()`：nextPageToken 完整翻頁；可見 PDF 11,613 → 28,603 個
- ✅ parent 對不到資料夾表改為計數 + 顯式告警（不再靜默丟棄）；fallback 重掃時重設計數避免誤報
- ✅ `--catchup-days 90` 補傳漏檔 166 份（166/166 成功，含國產建材A棟、蘭雅段、台肥南港C4 等）
- 🧪 新增 `tests/test_upload_folder_scan.py` 5 tests（翻頁、告警、fallback 重設）

### v4.3.0 (2026-04-15)
- ✅ 全自動化流程：sync → upload → match_permits → report → git push → 週報 PDF → ClickUp
- ✅ 新增 `generate_weekly_report.py`：自動產生 A4 週報 PDF（Chrome headless 渲染）
- ✅ 新增 `run_friday_report.sh`：週五 18:00 自動產生總結週報
- ✅ 週報自動上傳 ClickUp task comment（task ID: 86ex8u782）
- ✅ 報告優化：AI=0 顯示 `-`、狀態改為「部分對應」「待上傳」
- ✅ 警戒值只在有 AI 辨識的建案顯示（避免誤配混淆）
- ✅ 通用名稱清理：35 個壞名稱修正/清空
- ✅ 高信度 API 匹配：支援多 permit 共用同一 api_match
- ✅ 括號名稱解析：`(嘉鎷)115.01監測月報.pdf` → 嘉鎷

### v4.2.0 (2026-04-15)
- ✅ 遞迴掃描子資料夾：18,931 → 26,820 個 PDF（+7,889 個來自 1,222 個子資料夾）
- ✅ API 報告模糊匹配：名稱滑動視窗匹配，對應成功 15,002 筆
- ✅ 監測警戒欄位重構：「異常紀錄」→「監測警戒」，顯示即時狀態 + 觸發日期
- ✅ 業界術語：⚠️ 警戒值 / 🔴 行動值（取代累計次數）
- ✅ 名稱優化：API 名稱自動取代通用/短名稱（監測報告、工地監測數據等 → API project 正式名稱）
- ✅ API project 匹配：580 個 construction-projects 去重 + 滑動視窗，116 筆建案匹配
- ✅ 括號名稱解析：支援 `(嘉鎷)115.01監測月報.pdf` 格式
- ✅ 通用名稱過濾：防止「監測」「監測報告」等誤配大量不相關報告
- ✅ 警戒值清除機制：每次比對清除舊的 live_alerts，避免殘留錯誤匹配
- ✅ 最近更新日期修正：取 max(Drive 時間, API 報告 created_at)

### v4.1.0 (2026-04-14)
- ✅ 新增 `match_permits.py`：6 來源交叉比對建案名稱（政府 PDF、Drive 資料夾、Drive PDF 檔名、API projects、API reports、API alerts）
- ✅ 建案名稱覆蓋率 69% → 91%（362/396 筆）
- ✅ 31 筆建案名稱手動確認
- ✅ 即時警戒值改用 construction-alerts API（取代靜態 alert_data.csv）
- ✅ 報告改從 `permit_registry.json` 載入名稱（取代即時多來源提取）
- ✅ 建立 ClickUp task 請後端加入 `report_category_name` 欄位（[#86ex8c82c](https://app.clickup.com/t/86ex8c82c)）

### v4.0.0 (2026-04-13)
- ✅ 建案名稱自動提取（4 來源：alert CSV + API 檔名 + Drive PDF 檔名 + 來源資料夾），覆蓋 69%（350/504）
- ✅ 已結案建案標記（🏁 建照年份 ≤ 110 年且無系統報告，193 個）
- ✅ 預設排序改為最近更新排前面
- ✅ 究心黑紅品牌主題（深黑 Header + 紅色點綴 + 等寬數字）
- ✅ SaaS 級表格 UX（排序箭頭、nowrap 防斷行、進度條 flexbox、空狀態提示）
- ✅ 觸控優化（擴大點擊熱區、搜尋 debounce 250ms）
- ✅ 無障礙（aria-pressed、手機不隱藏欄位）
- ✅ 用語白話化（等待同步、AI 處理中、異常紀錄 + 次數單位）
- ✅ Token 過期預警（LINE Notify，< 2 天警告 / 已過期中止）
- ✅ 上傳歷史持久化到 git（防 fresh clone 重複上傳）

### v3.8.0 (2026-04-13)
- ⚡ 報告 UX 改善（表格間距、badge 圖示、Segmented Control、Drive ↗ 圖示）

### v3.7.0 (2026-04-13)
- ✅ 上傳歷史持久化到 git（防止 fresh clone 重複上傳）
- ✅ load_state() 自動合併 git 追蹤的上傳記錄
- ✅ push 條件改為 git diff --cached（history 變更也會推送）

### v3.6.0 (2026-04-07)
- ✅ 報告可讀性改善：統計卡片、表格欄位、狀態 badge、filter 按鈕全部改為易懂中文
- ✅ 新增「📖 圖例說明」可收合區塊（狀態顏色意義 + 欄位說明 + 行動指引）
- ✅ 統計卡片加入 tooltip 說明
- ✅ 「需要關注」改為「需要處理」行動導向標題

### v3.5.0 (2026-04-02)
- ✅ 報告重新設計：「需要關注」儀表板（警戒值 + 過期報告）
- ✅ 動態日期計算（瀏覽器端即時計算，報告永不過期）
- ✅ 搜尋強化（同時搜尋建照號碼和建案名稱）
- ✅ 欄位精簡（14 欄 → 10 欄，合併警戒欄位）
- ✅ 行色彩標記（警戒紅底、過期黃底）
- ✅ 響應式設計（手機隱藏次要欄位）
- 🔒 HTML escaping 防止外部資料污染 DOM

### v3.4.0 (2026-04-02)
- ⚡ sync_permits 並行處理（5 thread ThreadPoolExecutor）
- ⚡ Thread-local Drive service（httplib2 非 thread-safe，每 thread 獨立 instance）
- ⚡ 174 建案同步時間：7 分 19 秒 → 2 分 37 秒
- ⚡ State 格式升級為 dict（向後相容舊 list 格式自動轉換）

### v3.3.0 (2026-04-02)
- ⚡ sync_permits 預載入目標檔案樹（逐檔 API 查詢 → 記憶體 set lookup）
- ⚡ 子資料夾 ID 快取（避免重複查詢同一路徑）
- ⚡ 174 建案同步時間：30+ 分鐘 → 7 分 19 秒
- 🔧 預載入 fail-closed：不完整掃描自動回退逐檔 API 查詢

### v3.2.0 (2026-04-02)
- ⚡ PDF 掃描改為批次 Drive 查詢（1000 次 API → ~61 次分頁）
- ⚡ 報告生成 PDF 統計同樣改為批次查詢（497 次 → ~61 次）
- ⚡ 上傳間隔從 2 秒降到 0.5 秒（後端非同步處理）
- 🔧 批次掃描中斷時完整回退到逐資料夾掃描（不使用部分結果）
- 🔧 報告 PDF 統計保留 unique filename 去重（與舊版語意一致）

### v3.1.0 (2026-04-02)
- ✅ 抽取 JWT Token 管理到 `jwt_auth.py` 共用模組（消除 175 行重複）
- ✅ State 檔案跨 process 安全（flock + read-merge-write + atomic replace）
- ✅ 上傳重試機制：503 指數退避（5s/15s/30s），502/504 不重試避免重複
- ✅ Shell 級聯失敗保護：步驟 1/2 失敗自動跳過下游步驟
- ✅ SHARED_DRIVE_ID 統一從 config.py 載入（含向後相容 fallback）
- ✅ 移除已停用的 parallel upload 死碼（~30 行）
- ✅ 修正 exit code：錯誤情境 exit(1)，正常情境 exit(0)
- ✅ 新增 JWT 測試（20 cases），總計 63 tests（GitHub Actions CI）
- 📄 新增 `docs/architecture.md` 設計文件

### v3.0.0 (2026-04-02)
- ✅ 上傳過濾改為依 PDF 檔名日期（非 Google Drive modifiedTime）
- ✅ 新增 `filename_date_parser.py` 獨立模組，支援 7 種日期格式
- ✅ 完整掃描所有資料夾（不再依賴 DAYS_AGO 截斷）
- ✅ 智慧快取失效機制（偵測資料夾數量變化自動重建）
- ✅ 新增 pytest 自動化測試（21 cases）
- 🔧 修復 4 碼日期誤判問題（如 `1231觀測報告` 不再誤判為 2026-12-31）
- 🔧 修復 `_parsed_date` datetime 物件導致 JSON 序列化失敗

### v2.3.0 (2026-03-09)
- ✅ 新增環境變數管理（`.env` 檔案 + `python-dotenv`）
- ✅ 新增通知模組（LINE Notify / macOS 系統通知）
- ✅ 新增執行狀態追蹤與歷史記錄（`sync_status.py`）
- ✅ 改善 `run_weekly_sync.sh` 錯誤處理（`set -e` + `trap cleanup`）
- ✅ JWT Token 更新現在會正確寫入 `.env` 檔案
- 🔒 敏感資訊從 `config.py` 移至 `.env`（不會被提交到 Git）
- 📄 新增 `docs/automation_improvement_plan.md` 文件

### v2.2.0 (2026-03-09)
- ✅ 新增 `generate_permit_tracking_report.py` 建案追蹤報告功能
- ✅ 更新台北市政府 PDF 來源 URL
- ✅ 修正輸出緩衝問題（加入 flush=True）
- ✅ 完成 522 個 2026/115年 PDF 上傳至究平安
- 🧹 整理 repository：移動測試檔案至 archive/

### v2.1.0 (2026-01-09)
- ✅ 新增 JWT Token 自動刷新機制
- ✅ 修復死鎖問題（threading.Lock 優化）
- ✅ 改用正確的 API 端點 `/api/reports/construction-reports/upload/`
- ✅ 新增問題排解指南 `docs/troubleshooting.md`
- ⚡ 上傳間隔優化：20秒 → 2秒

### v2.0.0 (2026-01-02)
- ♻️ 簡化工具定位：只負責同步和上傳
- ♻️ 移除附件補充功能（由後端處理）
- ♻️ 移除狀態檢查工具（可選功能移到 archive/）
- ✅ 保留核心功能：`sync_permits.py` + `upload_pdfs.py`
- ✅ 定期執行設定：cron job 每週一早上 9:00
- 📄 更新文檔反映正確需求

### v1.1.0 (2026-01-02)
- ✅ 完成自動上傳測試：13 個 Reports 成功建立
- ✅ 新增完整的上傳歷史記錄
- ✅ 改進狀態追蹤機制
- 📊 測試結果：81.25% 成功率（13/16）

### v1.0.0 (2025-12-31)
- ✅ 初始版本
- ✅ 支援從台北市政府同步建案 PDF
- ✅ 支援上傳到 geoBingAn Backend API
- ✅ 狀態追蹤和 7 天時間過濾

---

## 🆘 獲取幫助

### 問題回報

1. **工具問題**：建立 Issue 在此 repository
2. **Backend 問題**：前往 [geoBingAn_v2_backend](https://github.com/GeoThings/geoBingAn_v2_backend)
3. **API 問題**：查看 Backend API 文檔

### 相關連結

- [geoBingAn Backend Repository](https://github.com/GeoThings/geoBingAn_v2_backend)
- [geoBingAn Web App](https://riskmap.tw/)

---

## 📄 授權

MIT License

---

**維護者**: geoBingAn Team
**最後更新**: 2026-09-15 v4.7.0
