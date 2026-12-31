# 系統架構設計文件

> geoBingAn 建案監測同步工具 v5.3 架構說明
> 最後更新：2026-09-15（新增：清單動態抓取、告警送達、解析預算守門）

## 系統概覽

```
┌─────────────────┐
│  各縣市政府       │──┐
│  PDF 列表         │  │
└─────────────────┘  │  ┌──────────────┐     ┌─────────────────┐
                     ├─▶│ Google Drive  │────▶│  riskmap.today  │
┌─────────────────┐  │  │ Shared Drive │     │  (geoBingAn API)│
│  CSV 匯入         │──┘  └──────────────┘     └─────────────────┘
│  (NGO 手動整理)   │   sync_permits.py         upload_pdfs.py
└─────────────────┘       步驟 1                  步驟 2

                    ┌──────────────────┐     ┌──────────────┐
                    │ 追蹤報告 HTML/CSV │────▶│ GitHub Pages │
                    └──────────────────┘     └──────────────┘
               generate_permit_tracking_report.py
                         步驟 3                  步驟 4

                    ┌──────────────────┐     ┌──────────────┐
                    │  週報 PDF         │────▶│   ClickUp    │
                    └──────────────────┘     └──────────────┘
               generate_weekly_report.py
                         步驟 5
```

### 自動化排程（macOS launchd）

使用 `launchd` 而非 `cron`。**注意：`StartCalendarInterval` 不會主動喚醒 Mac，睡眠期間錯過的排程也不保證補跑**，因此必須搭配 `sudo pmset repeat wakepoweron MTWRFSU 07:55:00`（詳見下方 wake-from-sleep 段）。

| 時間 | LaunchAgent | 內容 |
|------|-------------|------|
| 每日 08:00 | `com.geothings.geobingan.healthcheck` | 巡檢（**項目以 `health_check.DEFAULT_CHECKS` 為準，不在這裡抄數量**）：JWT Token／磁碟空間／同步狀態／排程 Job（PR #53）／清單新鮮度／雲端硬碟清單（2026-12-14）／名稱比對（Q-226，2026-12-31）／來源資料夾（PR #82）／未支援來源（PR #103）／同步錯誤／待送告警（PR #122）；異常經 alert_state 去重後貼 ClickUp，error 級 @（PR #79）；v2 不可用時，需要它憑證的項目回 `skip`＝不查（PR #127，見不變量 1.11） |
| 每日 08:20 | `com.geothings.geobingan.drainstuck` | 放行我方近 7 天卡住的 pending/failed（**先看 `.pause_upload`**、再探解析引擎健康、走 retry_parse 預留、上限 20；PR #91／#96） |
| **週一至週五** 10:00 | `com.geothings.geobingan.weeklysync` | 完整流程（步驟 1-4）+ 週一加步驟 5 產 PDF |
| 週五 17:00 | `com.geothings.geobingan.fridayreport` | 總結週報 PDF → ClickUp |

安裝：`./setup/setup_launchd.sh` · 卸載：`./setup/uninstall_launchd.sh` · plist 位於 `launchd/`

> ✅ **2026-06-09 ROOT CAUSE 確認 + RESOLVED**：18 天 launchd 自動觸發系統性 fail 的 root cause = repo 位於 `~/Documents/` 被 iCloud Drive `FileProvider` 接管。fix = 把 repo 搬到 `~/Developer/`（FileProvider 域外）。搬完後第一次 launchd kickstart healthcheck = exit 0、echo 寫入。詳見下方「Auto-trigger 失敗 root cause」段。

**2026-10-19 起週末不排程**（plist 的 `StartCalendarInterval` 從單一 dict 改成 Weekday 1–5 的陣列）。依據是 10/17、10/18 兩輪各跑了 539.1／586.6 分鐘卻只同步到 9／10 份——機器在那個執行窗裡多半是睡著的，耗電池又把失敗率推高。`pmset repeat wakepoweron MTWRFSU 07:55:00` **不變**，因為 08:00 的健檢每天都要跑。

#### 不變量 1.12：「網路就緒」只由**送得出告警的通道**決定

健檢開跑前會阻塞等 DNS（根治 launchd post-wake 的 DNS race）。原本那份 host 清單
把**被檢查的對象**（riskmap.today）和**告警通道**（ClickUp、SMTP）混在一起，而
「就緒」要求全部解析成功。

v2 關站之後 riskmap.today 永遠解不到，於是每天都會印「檢查與告警可能失敗」——
而事實是告警一直送得出去。**永遠亮的燈會蓋掉真的通道故障**，所以當時（2026-11-09，PR #127）兩群分開：
`alert_channel_hosts()` 決定就緒，`measured_hosts()` 只影響它自己那一項（API 連線），
而且另給較短的預算（`MEASURED_DNS_TIMEOUT`），不必每天為一台關掉的主機等滿 90 秒。

**2026-12-14 起只剩通道這一群**：健檢不再對 v2 發任何請求（「API 連線」「解析積壓」
都已移除），所以沒有東西要等它的 DNS，`measured_hosts()` 與 `MEASURED_DNS_TIMEOUT`
一併移除——留一份永遠空的清單讀起來像「還沒設定」，不像「刻意不需要」。

**我們決定不去查的主機，不可以把閘門擋住。**

#### 不變量 1.11：沒查過不算通過——「不查」要有自己的狀態

健檢的結果不是只有 ok／warning／error。需要 v2 憑證才量得到的項目會回 **`skip`**：
報告裡以 ⏭️ 印出理由，但不算問題、不進告警狀態、不通知。

**2026-12-14 起暫時沒有生產者**：唯一會回 `skip` 的「解析積壓」已隨 v2 移除。狀態、
渲染與告警狀態機這一側保留——「量不到」一定會再出現，下一次是「JWT Token」退場時。

為什麼不能用現有的三種：`warning` 會變成**永遠亮著的燈**（10/31–11/09 連報 10 天
「解析積壓檢查失敗: 401」，而真正的新訊號——未支援來源 42 案、4 案近 14 天新增
——排在三盞永久紅燈後面）；`ok` 是**假綠燈**（未取得 ≠ 0）。

兩個連帶規則：

- **「不再檢查」不可以寫成「已恢復」。** 後者是一句斷言，它說問題解決了。所以
  `AlertEvent` 帶一個 `note`、`plan_alerts` 收 `skipped`，通知寫「⏭️ 不再檢查：X
  （理由）」。真的恢復照舊寫「已恢復」。
- **摘要不可以宣稱「所有檢查通過」。** 有項目沒跑的時候那句話是假的，改印
  「已執行的檢查都沒有異常」並點名沒查的是哪幾項。

判準向 `v2_guard` 要，健檢不抄一份（#126 那個「30 天」抄成四處的同一條教訓）。
刻意**不**閘門：`check_token`——它是閘門自己的輸入，關掉就沒人會去換 token。
這一項有反例測試釘住。

〔歷史，2026-12-14 前〕當時還有 `check_api`（不需要憑證，而且是唯一能分辨
「關站」和「token 過期」的訊號——2026-11-09 就是靠它才知道 v2 還活著、報告停更
10 天是因為沒換 token）與 `check_pause`／`check_budget`（量本機的檔）。這三項
已隨 v2 退場移除，它們的反例測試也一併移除。**代價：pdf-sync 自此沒有任何地方
能分辨「v2 關站了」和「只是 token 過期」。**

#### 不變量 1.10：步驟 1 不可以被 v2（riskmap.today）的狀態擋住

背景（ClickUp `z956jf7zrd`，slayer 2026-10-25）：`geoBingAn_v2_backend`——
riskmap.today 的 API 與 riskmap.tw 前端——要關閉，日期未定。

**步驟 1（台北市網站 → Google 雲端硬碟）用 Google 服務帳號憑證，完全不需要
riskmap 的 token**；而新版 riskmap.taipei 的資料源就是那個雲端硬碟，所以它是
整條流程裡唯一不能停的一步。

原本的寫法讓它停得掉：`run_weekly_sync.sh` 在 refresh token **過期**時 `exit 1`，
而那一段在步驟 1 之前。等於讓一個步驟 1 用不到的憑證，擋掉最重要的那一步。
這有硬期限——token 2026-10-30 18:03 到期，關站後拿不到新的。

〔已更正〕slayer 卡上寫「`set -e` 會讓步驟 2 失敗連帶停掉步驟 3、4」，**機制不是
這樣**：每一步都用 `if ! cmd; then` 包著（errexit 對這種條件式不生效），
`handle_error` 只設旗標不 exit，步驟 3 被跳過是 `run_weekly_sync.sh` 裡一道明寫的
`STEP2_FAILED` 閘門（註解寫「報告會使用不完整的資料」）。而且 `.pause_upload`
在的時候步驟 2 是**被跳過**、`STEP2_FAILED` 維持 0，那條路根本沒啟用。
10/17 的實測可以對照：步驟 3 失敗、步驟 4 照跑。

判斷集中在 `lib/v2_gate.sh`，只放判斷不做副作用（同 `lib/watchdog.sh`，測試
source 同一份跑真邏輯，不在測試裡抄一份）：

- `v2_token_state(exit_code)`：把 token 檢查的 exit code 翻成有名字的狀態
  （`ok`／`warning`／`expired`／`unknown`），呼叫端不要散落 magic number。
- `v2_usable(state)`：需要 v2 的三步（2 上傳、2.5 名稱比對、3 追蹤報告）能不能跑，
  理由寫進 `V2_SKIP_REASON`。`expired` 與 `unknown` 都當不可用——對 v2 fail-closed，
  但**步驟 1 照跑**。`warning`（剩不到兩天）只是提醒，不是停工理由。
- `sync_final_status(has_error, v2_skipped)`：本輪狀態。

**狀態要能分辨三件事，不能只有 success／failure 兩格**：步驟 1 成功、v2 步驟被
跳過 ⇒ `partial`。記 `success` 會把「追蹤報告已經停止更新」藏起來；記 `failure`
不對，因為步驟 1 成功了，而那是現在最重要的一步。真錯誤優先於 v2 skip。

連帶三條，缺一條就會長出新的盲區：

- **partial 的原因要落檔。** `record_sync_result` 原本只為 `failure` 保留
  `error_message`，partial 的被丟掉（10/19 那輪「中斷後補跑」的說明是人工補寫的）。
- **partial 走 `warning` 級告警**：仍進 ClickUp 與告警狀態（看得見、7 天提醒一次），
  但不 @人、不寄 email——`needs_attention` 只看 `error` 級。已知且已決定的狀態
  每天 @人就是「永遠亮的告警」。
- **健檢要看得見 partial。** `check_last_sync` 原本對 `partial` 回 `ok`，等於每輪都
  partial 時燈永遠不亮——那是同一個問題的另一面：**看不見的故障**。改成 `warning`
  並顯示原因。順帶注意 `end_run` 把 partial 計入 `failure_count`，所以
  `weekday_summary` 的成功率也會反映出來。

**停更要停乾淨：所有吃同一份資料的產物都要一起停**（#125 review P1）。我第一版只擋了
追蹤報告，卻讓快照與週一週報照跑。`weekly_snapshot.save_snapshot()` 讀的
`permit_system_mapping.json` 與 `permit_registry.json` **只由步驟 2.5 與步驟 3 更新**，
而那兩步正是被跳過的——寫下去會產生一份日期是今天、內容卻沒量到的快照；趨勢是前後
兩份快照相減，於是輸出「建案 +0、AI +0」，而「+0」和「沒量到」在那個輸出裡**分不出來**。
週報更嚴重：它會自動上傳 ClickUp，收到的人看不出資料其實停在關站前。兩者都要跳過，
而不是「標註資料截止日」——標註也行，但在沒有「未量測」狀態的資料模型裡（見待確認
清單）那個標註到不了 JSON／CSV／HTML，所以先停。

**判讀失敗要有自己的狀態，而且判讀不能寫在 shell 裡**（#125 review P2）。原本的
token 判讀是 `run_weekly_sync.sh` 裡一段 inline python：`exp` 不是數字時
`(exp - time.time())` 拋 `TypeError`、python 以 **exit 1** 結束，而腳本把 1 解讀成
「快過期」→ 照樣放行三個需要 v2 的步驟。也就是「讀不出來」被偽裝成「還能用」。
這和 #124 的 `socket.gaierror` 是同一種錯：**拿我們想像中的失敗模式當代理**。
現在判讀在 `geobingan_sync/steps/check_refresh_token.py`（可測試），
`exit code` 本身就是介面：`0=ok 1=快過期 2=已過期 3=讀不出來`，
而 `3` 經 `v2_token_state` 對映成 `unknown` → v2 不可用、步驟 1 照跑。
連帶兩條：`bool` 要先擋（它是 `int` 子類，`True` 會被算成 1970 年）；
`unreadable` 時 `days_left` 回 `None`，**不給編造的數字**（舊寫法
`.get('exp', 0)` 會報「已過期 20000 天」）。

**守門放在產物的邊界，不是放在呼叫點**（#125 review r2 的 P1）。我先把閘門加在
`run_weekly_sync.sh`，結果漏了 `run_friday_report.sh`——那支週五 17:00 的 launchd job
自己呼叫 `generate_weekly_report --type summary --upload`，於是照樣用停在關站前的
mapping 產出一份標著本週日期的週報並**自動上傳 ClickUp**。漏掉的原因不是粗心，
是結構：守門放在呼叫點就得靠每個呼叫點自律，而呼叫點會長出新的。
現在規則在 `geobingan_sync/v2_guard.py`，由兩個 CLI 入口
（`generate_weekly_report`、`weekly_snapshot`）在**做任何事之前**呼叫，任何 shell
入口進來都會被同一條規則擋住；判準沿用 `check_refresh_token.classify`，不另寫一份。
「刻意跳過」用獨立的 `exit 4`，和失敗分開——否則週五的日誌會寫成「週報產生失敗」，
讓人去查錯的方向。

**「是數字」不等於「能用的數字」**（#125 review r2 的 P2）。`exp: 1e309` 經 json 解析是
`inf`，型別檢查過得去，於是判成「ok、剩 inf 天」——一張永不過期的 token。
`exp: 10**400` 是任意精度整數，`float()` 拋 `OverflowError`。所以要捕捉轉換失敗、
並要求 `math.isfinite`。

**而且整個類別要一起關掉。** 「例外 → `exit 1` → 被當成快過期 → 放行 v2」已經發生
三次：inline python 的 `TypeError`、#124 的 `socket.gaierror`、這次的 `OverflowError`。
單獨修每個案例只會等下一個，所以 `check_refresh_token.main()` 外面包一層：**任何**
沒預料到的例外都回「讀不出來」的 code。這一層不是裝飾，它是這個不變量唯一不依賴
「有沒有想到這個失敗模式」的部分。

**CLI 的結束碼只能是結束碼**（#125 review r3，這是我在同一個 PR 裡造成的回歸）。
為了讓「刻意跳過」傳得出去，我把入口寫成 `sys.exit(main() or 0)`；但
`weekly_snapshot.main()` 最後是 `return diff`，有前次快照時那是一個非空的 dict，
`sys.exit(dict)` 會把它印到 stderr 並以 **exit 1** 結束——快照其實寫成功了，結束碼
卻說失敗。排程那行的 `|| true` 遮住了它，但 dict 會被 `2>&1 | tee` 寫進日誌，而直接
呼叫或用 `&&` 串接的人會誤判。對映集中在 `v2_guard.cli_exit_code()`：`int` 原樣傳遞
（那是刻意給的結束碼），其他任何東西都是**資料**、一律 0；`bool` 先擋，它是 `int`
的子類，`True` 會變成 exit 1＝假的失敗。

**原始碼斷言要用語法樹，不要用字串比對。** 這個 PR 裡「註解騙過原始碼斷言」發生了
三次：兩次是 `#` 註解（測試誤判紅、以及注入沒被抓到），第三次是我寫在 docstring 裡
解釋 bug 的那一句——而只濾 `#` 的 `code_only()` 濾不掉 docstring。Shell 檔先過
`code_only()`，Python 檔改用 `ast` 找真正的呼叫節點。

**不要繞過告警狀態機**（#125 review P3）。token 過期那段原本直接呼叫
`send_notification(..., mention=True)`。v2 關站後每一輪都會走到那裡，等於每天 @ 一次，
正好抵銷上面「partial 走 warning、七天提醒一次」的政策。改成交給狀態機：本輪記
`partial` 並帶原因，健檢的「JWT Token」項另有一條，兩邊都有去重。

**還沒決定的事**（不在這一版）：追蹤報告／週報要改用什麼資料源，還是先暫停；
pdf-sync 之後怎麼跟 `pdf-transfer-tool` 的 data foundry 銜接（卡 MANG-849）。
另外 v2 真的關站而 token 還沒過期的那段期間，步驟 3 會每天失敗一次——這一版沒有
加「v2 可達性探測」，見待確認清單。

#### 不變量 1.8：週期性檢查用「日曆日」判斷，兩個消費端共用同一條規則

「每 7 天一次」原本在兩個地方各自寫成 `(now - last) >= timedelta(days=7)`：已標 404 的重驗（`match_permits._due_for_recheck`）與 dropbox 整包取用（`source_adapters/dropbox.is_due`）。兩邊的時間戳都是**做完才寫**，而下一輪走到它的時刻每週飄動幾十秒（看前面的步驟跑多久），於是「滿 168 小時」變成每週擲一次硬幣：

| 日期 | 現象 | 差多少 |
|---|---|---|
| 2026-10-15 | 已標 404 的 14 案整批被跳過一輪 | 38 秒 |
| 2026-10-19 | dropbox 三包只抓到一包 | 約 10 秒、47 秒 |

2026-10-19 起週末不排程之後，跳過一輪的代價從 +1 天變成可能 **+3 天**（週五到期 → 週六不跑 → 下週一），7 天的節奏會變成 10 天。

所以改成按**日期**比較（`schedule.is_due_by_calendar_days`）：同一個星期幾固定重來，不受幾十秒飄動影響；而且週末不排程下，到期日永遠落在排程日。**兩個消費端走同一個函式**，由 `tests/test_schedule.py::test_both_consumers_go_through_the_one_rule` 釘住——「差幾秒」本來就是在兩個地方各自長出來的，只修一邊、或兩邊各自減掉幾十秒，下一個消費端還是會再長一次。

沒有時間戳或讀不出來一律視為到期（fail-open 倒向「做」那一側，同 #100 的紀律）。

#### 不變量 1.7：送不出去的告警要留著、補送，而且不重複

2026-10-19 08:00:35 的健檢（post-sleep）`riskmap.today` 與 `api.clickup.com` 全都解不到 DNS，**9 個要關注的問題一個都沒送出**（Email 失敗、ClickUp 失敗）。原有的 plan→send→commit 只做對一半：送不出去就不落地狀態，所以下一輪會重新產生同樣的事件——**但那只在問題還在的時候有效**。問題若在下一輪之前消失，事件會變成 `resolved`，原本那則「新問題」就永遠沒送到人手上，當天發生過什麼事會從帳上消失。

三道一起上（`geobingan_sync/pending_alerts.py`）：

1. **先等 DNS**，重用同步那支的 `network_ready.wait_for_dns`（不另寫門檻），有上限、逾時只回報不中止；host 從設定推導，不寫死。
2. **送不出去的通知本身入列**，照時間序補送，補送文字標明原本的時間與「內容是當時的狀況」。有限重試：每則記 `attempts`，超過上限就停止自動重打並標 `stalled`，但**仍留在佇列**並由健檢的「待送告警」項目報成 error——逾時不代表可以丟訊息。佇列滿了也不丟最舊的，而是合併成摘要（則數會累加、原標題跟著進去）。
3. **不重複通知**：成功送出本輪事件後，先把「key 已被本輪涵蓋」的積壓消掉再補送。只有 key 完全被涵蓋才消——積壓那則講了 A、B 而本輪只講 A 時，整則留著。

一個通道不通時 `flush` 只試第一則就停手：把同一個失敗乘上佇列長度沒有意義。

#### 不變量 1.6：告警的「漏跑」要按排程日算，不是小時數

健檢有兩處「容忍漏跑一輪」的判斷（未支援來源名單的 `generated_at`、同步錯誤結算的 `at`），原本都寫成 48 小時。那是**每日排程下的代理**：週末停排程後，週五 10:00 跑完到週一 08:00 的健檢是 70 小時，兩處都會在**每個週一**誤報；而把門檻放寬到 96 小時又會讓週二的故障要到週六才超過門檻。永遠亮的告警與看不見的故障是同一個後果。

改由 `geobingan_sync/schedule.py` 直接數「這段時間內應該跑過幾輪」（`is_overdue`），週間語意與舊的 48 小時完全相同。`SYNC_WEEKDAYS` 與 plist 的 `Weekday` 由 `tests/test_schedule.py` 釘住相等——兩邊漂走就是「告警以為今天該跑、排程其實沒排」。另外 `sync_status.weekday_summary()` 只看排程日重算成功率（**不改寫 history**），避免睡著跑完的週末輪次把排程日的數字拖低。

#### Wake-from-sleep 排程行為（2026-05 incident RCA）

筆電型 Mac 長期睡眠會讓 `StartCalendarInterval` 完全跳過排程時間（launchd 不會主動喚醒系統）。修復走兩層：

1. **`pmset repeat wakepoweron MTWRFSU 07:55:00`** — 每天 07:55 把系統喚醒，讓 launchd 排程能準時觸發。系統指令、不在 repo plist 內、需手動 `sudo pmset` 安裝。
2. **healthcheck plist 加 `sleep 30 &&` + diagnostic echo**（PR #47）— 喚醒到 launchd spawn 之間的 race window 暫時緩衝。

#### Auto-trigger 失敗 root cause（2026-05~2026-06-09 已 RESOLVED）

##### 現象

5/22 起連續 18 天觀察，三個 LaunchAgent 自動觸發**系統性失敗**：

| Job | launchd auto-trigger（舊位置） | 手動 `./script.sh` |
|---|---|---|
| healthcheck（每日 08:00） | runs +1、exit=1、echo **沒寫入** logs/health_check.log | exit 0、echo 正常寫入 |
| weeklysync（每日 10:00、原 09:00） | runs +1、exit=78 EX_CONFIG、trigger marker **沒寫入** | exit 0、PDF 流程完整跑完 |
| fridayreport（週五 17:00、原 18:00） | runs +1、exit=78、trigger marker **沒寫入** | exit 0、週報 PDF 上傳 ClickUp |

共通指紋（所有自動 fail case）：

1. `launchctl print` runs 計數 +1（launchd 確實「嘗試」）、但 last exit code != 0
2. `launchd_*_err.log` size = **0 bytes**（stderr 完全沒寫入 = script 根本沒跑到第一行）
3. trigger marker / echo 沒寫入對應 log（script 第一行就是 marker，沒寫入 = 失敗發生在 launchd-spawn 階段、bash 沒接管）
4. 同樣 plist、同樣 user 環境，user shell 直接跑 script = 100% 成功

##### ✅ 確認的 root cause：iCloud Drive FileProvider 域

**repo 位於 `~/Documents/GitHub/geoBingAn-pdf-sync-tool/`、被 iCloud Drive 的 `com.apple.CloudDocs` FileProvider 接管**。FileProvider 對 launchd-spawn 出來的 child process 偶發性拒絕檔案讀取，造成：

- bash spawn 時 fork → 載入 script 的 read = `Operation timed out / canceled`
- 沒寫到 script 第一行 echo
- exit 1 或 78 EX_CONFIG（launchd 視為 config error）
- stderr 0 bytes（因為 bash 連起來都沒起來）

**6/09 觸發 root cause 確認的 sequence**：

1. 早上 manual `./run_weekly_sync.sh` 跑步驟 2.5/3/4 時 Python `<frozen site>` import 開始大量 `TimeoutError`
2. `cp docs/index.html` 與 `git commit` 全部 timeout
3. 排查發現 `cat .git/HEAD` 也 `Operation timed out`
4. `brctl status` 顯示 `com.apple.CloudDocs[1] foreground ... last-sync:2026-06-09 10:38:53.334`
5. 跟 manual sync timeout 時間 `10:38:56` 對齊 **3 秒**
6. `xattr ~/Documents` → `com.apple.file-provider-domain-id = com.apple.CloudDocs.iCloudDriveFileProvider/...` 確認 Documents 在 iCloud Drive 域

**Fix（已執行）**：把 repo 搬到 `~/Developer/geoBingAn-pdf-sync-tool/`（不在 iCloud Drive 任何 root 下），更新 launchd plist 三條絕對路徑，bootout + bootstrap。搬完第一次 launchd kickstart healthcheck = **runs 0→1、exit=0、echo 正常寫入**，18 天內第一次成功。

##### 已推翻的 hypothesis（誠實記錄）

下列 4 個 hypothesis 都做過對照實驗、全部推翻——但**它們之所以全錯，是因為都沒考慮 iCloud FileProvider 這條變數**：

1. **❌ macOS 15 `~/Documents` TCC 保護擋 launchd spawn**
   - 4 個對照 experiment（home root / Documents 路徑 / 真實 repo 深處 + cd + mkdir + 寫入 / venv activate + python3.14）全部 spawn 成功 exit 0
   - 真相：TCC 沒問題、但 experiment script 是當下手寫的「新檔」、iCloud 還沒接管所以沒踩 FileProvider 拒絕；real weeklysync.sh 是長期存在的 iCloud-managed 檔

2. **❌ 距 pmset wake event 的時間是關鍵變數**
   - 6/01 09:00 weeklysync 距 wake 65 分鐘也 fail
   - 真相：時間不是變數、iCloud sync 隨時可能 race 鎖住 FileProvider read

3. **❌ 「user 在用 Mac 才會成功」（user context 假設）**
   - 6/03 10:30 手動 `launchctl kickstart` 真 weeklysync job 也 exit 78
   - 真相：kickstart 走 launchd-internal spawn path = iCloud 還是會卡；user shell 跑成功是因為 shell 已經 warm、檔案 cache 命中、繞過 FileProvider 重檢

4. **❌ 改 schedule 從 09:00 → 10:00（PR #56）讓系統多 settle 1 小時就會通過**
   - 6/04、6/08、6/09 10:00 都 fired 但 exit 78
   - 真相：iCloud 8:00–10:00 都活躍、settle 沒用

##### 為何 manual shell 大多成功、偶爾也 fail？

manual shell 跑 = user shell 已經把 bash / venv / script 載入記憶體；FileProvider 只在 cold-start read 時 throttle。但 6/09 manual sync 跑了 37 分鐘後 fail 出現了 — 那是 iCloud 在 sync 中觸發整個 Documents tree 的 FileProvider verification、即使 warm process 也被卡。所以「manual 100% 成功」其實是觀察偏差、不是事實。

##### launchd backoff silent permanent lock（systematic 不是偶發）

EX_CONFIG 78 觸發 launchd 內部 backoff **silent permanent lock**，後續 schedule 完全不再 spawn（連嘗試都沒、runs 計數不再 +1）。兩週內 3 個 job 都踩過（PR #47 healthcheck / PR #49 fridayreport / PR #51 weeklysync），無 alerting、需下游發現「咦週報沒進來」才察覺。fridayreport 鎖 3 週、weeklysync 鎖 4 週才被人手動 spot。**這條 backoff 行為跟 iCloud root cause 是獨立的、修了 root cause 之後仍然要小心 backoff 鎖死**。

**清除方式**：

```bash
launchctl bootout "gui/$(id -u)" ~/Library/LaunchAgents/com.geothings.geobingan.X.plist
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.geothings.geobingan.X.plist
```

**Ops discipline（每兩週手動巡檢）**：

```bash
for j in healthcheck drainstuck weeklysync fridayreport; do
  echo "=== $j ==="
  launchctl print "gui/$(id -u)/com.geothings.geobingan.$j" 2>/dev/null \
    | grep -E "runs|last exit|state"
done
```

**自動兜底（PR #53）**：`health_check.py` 加 `check_launchd_jobs()`，每日 08:00 healthcheck 跑時掃所有 job（清單在 `check_launchd_jobs()`，新增 plist 必同步；該清單是 dict，值為**該 job 的正常結束碼**——`drainstuck` 的 `EXIT_PARSER_HELD`（**5**）＝探測到解析引擎異常、今天有意不放行，是設計結果不是失敗，不列入就會每天誤報一次。**`4` 不可列入**：那是 `retry_parse` 的查詢失敗／狀態未知，列進去會把 API／token 故障吞掉變 silent failure。避開 `78`（EX_CONFIG 會觸發 launchd backoff 鎖死））、發現 `last exit != 0` 寫進 ClickUp 通知。6/02 首次真實救援——把原本要等 4 週才被發現的 weeklysync 鎖死提早到 1 天浮現。

##### Diagnostic marker 兩種模式（PR #47 / #49 / #51）

無 stderr、無 log 的 fail 唯一線索就是「script 第一行有沒有跑到」。兩種 plist shape 對應兩種 marker 位置：

| Plist 形式 | Marker 位置 | 範例 job |
|---|---|---|
| `bash -c '...'` 包裝型 | echo 寫在 plist 命令字串裡 | healthcheck |
| 直接呼叫 script 型 | marker 寫在 script 最早可能位置（第 10-15 行內、setup `set -e` 之前） | weeklysync / fridayreport |

兩者目的相同：marker 寫入 = launchd spawn 成功、後續錯誤可往下排查；marker 沒寫入 = 確認 launchd-spawn-level fail、無法繼續排查（接受 workaround）。

##### Follow-up backlog（updated 2026-06-09）

- [x] ~~連續觀察 healthcheck.log 量化 wake-to-spawn delay~~ — **撤銷**：原假設前提（成功時的 delay 分佈）不存在；root cause 是 iCloud FileProvider、跟 wake delay 無關
- [x] ~~移除 / 升級 / 保留 `sleep 30` 三選一~~ — **保留**：`sleep 30` 在新位置可能依然冗餘、但移除回報太低、留著當 defense in depth
- [x] ~~維持每日手動觸發 + PR #53 兜底~~ — **解除**：repo 搬家後 launchd 自動觸發應穩定、回到原設計
- [ ] 6/09 後 7 天觀察期：每日驗證 weeklysync / healthcheck runs 計數 + last exit；連續 5 天 exit 0 後關閉觀察
- [ ] 若 macOS 升級或 user 重啟 iCloud Drive Documents 同步、要記得驗證 repo 不被重新接管（`xattr ~/Developer/geoBingAn-pdf-sync-tool` 應該無 `file-provider-domain-id`）

##### 「不要把任何 macOS 開發工具放在 ~/Documents/」(general principle)

iCloud Drive `Desktop & Documents` 同步是 macOS 預設開啟的、會把 `~/Documents` 整棵樹接管成 FileProvider domain。任何放在裡面的 git repo / venv / 大量小檔案，都會踩到本案的 silent FileProvider throttle。**正確位置 = `~/Developer/` / `~/Code/` / `~/src/` 等不在 iCloud sync root 下的目錄**。

## 模組依賴關係（#72 restructure 後）

```
根目錄（launchd 進入點，路徑不變）
├── run_weekly_sync.sh / run_friday_report.sh / health_check.py
├── geobingan_sync/                  ← 共用模組 package
│   ├── config.py → .env（REPO_ROOT/.env）
│   ├── city_config.py → data/cities.json
│   ├── drive_utils.py（paginate_files_list 共用翻頁+retry）
│   ├── jwt_auth.py / notify.py / permit_utils.py
│   ├── filename_date_parser.py / sync_status.py / report_template.py
│   ├── alert_state.py / budget.py / parser_health.py（告警去重／預算帳本／引擎探測）
│   ├── link_resolver.py（間接連結解析 + SSRF 守門，PR #95）
│   ├── list_fingerprint.py（政府清單指紋 + basis 遷移，PR #82/#105）
│   ├── unsupported_sources.py（接不到的來源名單 + 定期重測，PR #103/#109）
│   ├── step_results.py（步驟計數由產生端落檔，PR #104）
│   ├── step_round.py（降級步驟的輪次帳本，步驟 1.5／2.5 共用，Q-226）
│   ├── permit_registry.py（registry 的發布收據與筆數，只用標準庫，Q-226）
│   ├── match_ledger.py（步驟 2.5 的帳本實例，產生端與健檢共用同一個）
│   ├── analyze_decline.py（被 weekly_snapshot import，故在 package 內）
│   ├── source_adapters/             ← 非 Drive 來源讀取器（PR #107/#108）
│   │   ├── base.py（SourceFile／逐跳 SSRF 守門／zip 解包限額）
│   │   └── redsun.py / pcloud.py / dropbox.py
│   └── steps/                       ← pipeline 步驟（shell 以 python3 -m 呼叫）
│       ├── sync_permits.py / upload_pdfs.py / match_permits.py
│       ├── generate_permit_tracking_report.py / generate_weekly_report.py
│       ├── drain_stuck.py / retry_parse.py（卡住報告排清／重推解析）
│       └── record_sync_result.py / network_ready.py / weekly_snapshot.py
├── tools/cleanup_stale_folders.py   ← 一次性維運工具
├── setup/                           ← setup_launchd / setup_cron / uninstall_launchd
└── data/cities.json
```

呼叫方式：`python3 -m geobingan_sync.steps.<step>`（CWD＝repo root，
`./state`、`./logs` 相對路徑不變；credentials/.env/cities.json 以
`geobingan_sync.REPO_ROOT` 定位、不依賴 CWD）。

### 獨立可測試模組（零外部服務依賴）

| 模組 | 職責 | 測試 |
|------|------|------|
| `permit_utils.py` | normalize_permit + 檔名名稱提取（30+ 預編譯 regex） | 16+13 cases |
| `filename_date_parser.py` | 從 PDF 檔名解析日期（9 種格式，含裸民國年前綴+MMDD） | 27 cases |
| `jwt_auth.py` | JWT decode/expire/refresh（thread-safe） | 14 cases |
| `drive_utils.py` | 共用 Drive 掃描（list folders, resolve subfolder hierarchy） | 8 cases |
| `report_template.py` | HTML/CSV 報告生成 | 11 cases |
| `config.py` | 配置 + escape_drive_query | 7 cases |
| `city_config.py` | 多城市配置載入/解析 | — |
| `link_resolver.py` | 間接連結解析 + 逐跳 SSRF 守門（連線層驗對端 IP） | 42 cases |
| `list_fingerprint.py` | 政府清單指紋、basis 遷移、空集合保護、部分抽頁保護 | 39 + 12 cases |
| `unsupported_sources.py` | 接不到的來源分類／彙總／定期重測／恢復偵測 | 120 cases |
| `step_results.py` | 步驟計數落檔（unknown ≠ 0、跨輪邊界） | 47 cases |
| `step_round.py` | 降級步驟的輪次帳本：`pending` 回頭認定（含 zombie）、版本兩邊都確定且不同才歸零、自稱成功但版本沒動時維持原值。**步驟 1.5 與 2.5 共用同一份**——這套規則是七輪外部審查打出來的，抄第二份一定會漂開（Q-226）。`zero_requires_ok`：產物由**多次寫入**組成的步驟（步驟 2.5 逐城市各存一次檔）要設 True——否則「城市 A 存完、城市 B 逾時」時版本已前進，失敗那一輪會被歸零，B 的名稱一直是舊的而健檢永遠綠燈。收緊處有三：`conclude()`、下一輪開頭的 `concluded_failures()`，以及「從沒有基準變成讀得到版本」那條捷徑（那條對步驟 1.5 是第七輪審查的結論——一次原子發布時被終止的那輪也許其實成功了；但對多次寫入的步驟，它會把明確記下來的失敗一起丟掉）。步驟 1.5 全部維持 False | 共用於兩支步驟的測試 |
| `permit_registry.py` | `permit_registry.json` 的**發布收據**（版本）與筆數；**只用標準庫**，健檢才不必為了讀一個 JSON 相依 requests／google 用戶端／dotenv。版本錨點被外部審查打掉三版才定案：① `max(updated_at)` 會被一筆未來的戳記釘死（`build_registry()` 只刷新走訪到的建案），之後每次成功重建版本都不動；② 改成「排除未來的戳記」更糟——版本變成**時間的函數**，registry 一個字沒動，等到那筆戳記的時刻過去就看起來「發布了新版本」，健檢在沒有任何重建發生的情況下轉綠（假平安）；③ 內容指紋仍然是拿「內容相同」當「沒發布過」——一次什麼都沒走訪到的成功重建會被當成沒發布，而別的工具（如 `tools/cleanup_stale_folders.py --apply`）改到 registry 又會被當成發布過；④ **發布收據**：`commit_registry_with_deaths()` 原子換上 registry 之後，由發布的人自己寫下 `seq`＋`published_at`＋`pid`＋`run`＋`registry_digest`。只比相等不比大小，所以時鐘往回跳也不會讓舊的看起來比較新。`registry_digest` 把收據**綁在它所認證的那份 registry 上**：還原舊 registry 而留著新收據、把別的環境的收據複製過來、或別的工具改到 registry，都會讓兩者對不上 → 回「問不出版本」，判準在它恢復一致之前不作數。**綁定是必要條件，不是選配**：收據少了 `registry_digest`、欄位是空字串或不是字串，以及 registry 自己讀不出來（`digest()` 回 `None`），一律回「問不出版本」——寫成「有才驗」的話，正好是綁定要擋的那些情況會整個繞過檢查（第五輪外部審查）（摘要只用來驗綁定，不當發布判準——那是第 ③ 版踩過的坑）。`None`（收據不見了）**不是一個發布身分**：證據消失就是證據消失，不可以當成「發布了新版本」而歸零。另有 `last_rebuilt()` 取收據的發布時間，**只進訊息、不參與判斷**（解析失敗、極端時區、未來值一律回 `None`，絕不讓裝飾用的值把整盞燈變成例外錯誤） | 31 cases |
| `source_adapters/base.py` | SourceFile 白名單、逐跳守門、zip 解包限額 | 62 cases |

設計原則：這些模組不依賴 `credentials.json` 或任何外部服務（lazy init），可在 CI 或乾淨環境直接 import 和測試。

### CI Pipeline

```
GitHub Actions → pytest tests/ → Python 3.11 + 3.12（全套，條數見 CI）
觸發條件：push to main / PR to main
刻意不在此釘精確 case 數：每新增一支測試就過期，且條數不是架構契約
```

## 資料流

### 步驟 1：sync_permits.py

```
cities.json（多城市配置）
    │
    ▼ 依 source_type 分流
    │
    ├── PDF: 解析清單來源 → 下載政府 PDF → 智慧分塊解析
    │       resolve_list_pdf_candidates(list_page_url)：抓發布頁上**所有** Download.ashx
    │       PDF 連結、去重，檔名像清單的（表單回復）排前面
    │       候選依序 [動態候選… → 靜態 pdf_list_url]，各自 retry
    │       每個候選都要過三關：raise_for_status → 驗 %PDF 開頭 →
    │       classify_pdf_candidate()「配得出建照號→網址」才採用；判定是三態：
    │       不是清單→換候選（不重試），讀不出來（截斷/壞檔）→走一般 retry
    │       與 parse_pdf_list() 做完全一樣的事：同樣逐頁 strip_page_footer()、
    │       同樣呼叫 pair_permits_with_urls()、整份讀完再判定（不提前接受——
    │       尚未定界的最後一段可能被下一頁改寫，見 r3 反例）
    │       （PR #78：政府改版會換 relfile 路徑，寫死網址曾同步過期清單 8 個月）
    │       （2026-12-30：發布頁多掛一份問答集、佔掉第 1 個連結，當時「挑第一個 PDF」
    │        的寫法下載到 193 頁的掃描手冊 → 0 筆建照號 → 台北市同步停擺一整輪）
    │       解析後寫 list_fingerprint.json（PR #82）：記錄來源（動態／靜態）、檔名、
    │       建照數與內容 hash；內容變更發資訊性通知，退回靜態或 >60 天未變由
    │       health_check 告警——否則 #78 的 fallback 會靜默退化回原本的 bug
    │       不變量 1：指紋寫入 **fail-closed**——寫不進去就讓同步步驟失敗，不可
    │       吞例外繼續；否則本輪明明退回靜態、health_check 卻仍讀到上輪的
    │       source=動態，silent fallback 原封不動回來
    │       不變量 1.5：清單 PDF **逐頁**抽文字，哪一頁抽不到／拋例外都記下來
    │       （`list_parse_complete` / `list_parse_detail`）。只抽到部分頁面時那份
    │       建照集合是**下限**：指紋不寫內容欄位（保留上一次完整觀測、不推進
    │       last_changed），只記 `parse_incomplete`＋頁次，health_check 報 error；
    │       沒有基線時拋 IncompletePermitList（別留下少幾頁的基線，下一輪抽完整
    │       會誤報新增）。實測掉第 12 頁＝少 12 案，舊版會發「移除 12 筆（多為完工
    │       下架）」並把那 12 案在列管表標成已離開清單（2026-10-14 以真實清單驗證）
    │       不變量 2：指紋照常更新（health_check 才不會讀到過期的來源資訊），但變更
    │       通知存成 pending_notices，**ClickUp 送達才清除**、否則下輪重試——
    │       若先把指紋存成新 hash 再送，下一輪 changed=False，通知永久遺失
    └── CSV: 載入本地 CSV（NGO 手動整理）
    │
    ▼
N 個建案（含 Google Drive 連結）
    │
    ▼ 比對 state/sync_permits_progress.json
未處理建案
    │
    ▼ ThreadPoolExecutor（5 並行，thread-local Drive service）
    │
    ├── 每個建案：預載入目標檔案樹到記憶體 set
    │   （fail-closed：不完整掃描回退逐檔 API）
    │
    ├── 來源檔案 vs 目標 set 比對（O(1) lookup，零 API）
    │
    └── 只複製新檔（子資料夾 ID 快取）
    │
state/sync_permits_progress.json 更新（thread-safe _state_lock）
```

**來源量測結果（`source_scan`）：**

每案每輪把「來源到底有什麼」寫成資料，而不是只印進日誌。空清單有三種成因，
證據等級不同，必須分開記——`pdf: null` 一律代表「這輪沒量到」，絕不可寫成 `0`：

| `reason` | `pdf` | `other` | `skipped` | 意義 |
|---|---|---|---|---|
| `ok` | PDF 份數 | 鏡像的非 PDF 數／`null` | 不收的型別數／`null` | 列完、有 PDF |
| `empty` | `0` | `0`／`null` | `0`／`null` | 列完、來源真的什麼都沒有（**實測** 0） |
| `no_pdf_but_other` | `0` | 鏡像的非 PDF 數 | 不收的型別數 | 列完、有檔案但沒有 PDF |
| `partial` | `null` | 鏡像的非 PDF 數／`null` | 同左 | 抓到一些，但清單不完整，份數只是下限 |
| `list_failed` | `null` | 鏡像的非 PDF 數／`null` | 同左 | 列出失敗（Drive API 或 adapter） |
| `not_measured` | `null` | `null` | `null` | 整包來源本輪沒吐出任何成員 |
| `invalid_url` | `null` | `0` | `null` | URL 解不出 folder id 且無對應 adapter |
| `source_gone` | `null` | `null` | `null` | 列出零筆，而且資料夾本身已 404／在垃圾桶 |

三個數字回答三個不同的問題：`pdf`＝**riskmap 收得到幾份**、`other`＝我們鏡像了
幾個非 PDF、`skipped`＝連鏡像都不收的型別數。`pdf` 只算 PDF 是刻意的——
`110建字第0038號` 有 13 個月的 `.xls`，算進 `pdf` 就等於宣稱這案有 13 份報告在收。

`sync_permit` 的這三個數字與 reason 由 `_scan_result()` 這一個純函式算出來，
不在「沒東西可鏡像」和「複製完」兩條路各推一遍：加上鏡像之後兩條路會交會，
分頭推導必然出現互相矛盾的結論（而且後寫的那次會覆寫前一次）。該函式的輸入
組合在測試裡窮舉過，再送進 `_record_source_scan()` 驗一致性。

`reason` 與 `pdf` 的一致性由 `_record_source_scan()` 自己擋（`UNKNOWN_SCAN_REASONS`
裡的 reason 只能配 `null`，其餘只能配數字），不靠 10 個呼叫點自律——其中三個的
`reason` 是條件運算式，掃原始碼的守門測試只認常數就會看漏。

`other: null` 是第三種狀態：**非 PDF 檔數沒量到**。adapter 路徑在列檔／解壓時就把
非 PDF 丟掉了（見各 adapter 的 `.pdf` 過濾），那個數字取不到，寫 `0` 等於宣稱
「看過、沒有」。要讓 adapter 也回報得出來，得改 adapter 協定，另案處理。

**鏡像什麼、上傳什麼（2026-10-12，Zhe 的範圍決定）：收圖片和 `.xls`，但不上傳到
riskmap。** 共享雲端硬碟從此是來源的完整鏡像（PDF、圖片、Excel），而送進後端
解析的只有 PDF。代價不對稱：漏收一份報告是看得見的缺口，誤送一張 jpg 進解析
佇列則是 US$0.3 的無效支出，還會排擠當日 66 份的額度（PROD-233／348）。

允收清單 `MIRROR_MIME_TYPES`／`MIRROR_EXTENSIONS` **mimeType 與副檔名兩條都看**：
實測來源是 `application/vnd.ms-excel`（13 份 `.xls`）與 `image/jpeg`／`image/png`，
但同一個檔案被某些上傳端標成 `application/octet-stream` 是常態，只看 mimeType
會靜默漏掉。`copy_file` 的下載回退路徑也要用**來源的** mimeType 重建檔案——
寫死 `application/pdf` 會把一張 jpg 標成 PDF 落進目標資料夾，而下游是以 mimeType
篩選的，那等於讓它混進上傳佇列。

不上傳這件事由**兩道互相獨立的防線**保證：伺服器端的掃描查詢帶
`mimeType='application/pdf'`（`upload_pdfs` 的批次與逐資料夾回退、`match_permits`
的 registry 掃描），以及 `select_pdfs_to_upload` 自己再剔除一次（計入
`counts['not_pdf']`）。第二道的理由是第一道是單點：查詢字串改一個字、或哪天換
別的列檔方式，非 PDF 就直接流進佇列。

adapter 三條路（dropbox／pcloud／redsun）仍然只收 `.pdf`——那要改 adapter 協定，
另案。

**三條來源路徑都要落檔**（Drive 遞迴、adapter 逐檔、adapter 整包）。整包路徑有一個
分不開的狀況：dropbox 每 7 天才取用一次，未到間隔時 `fetch_all` 什麼都不吐，而那
不是錯誤——從同步端看不出「刻意跳過」與「整包真的沒有 PDF」的差別，所以記成
`not_measured`。要分得開就得讓整包協定回報跳過（待辦）。

**清單不完整 ⇒ 本輪記一筆同步錯誤。** 不論抓到幾份：`partial` 原本只寫了
`pdf: null` 就結束，該案已被 `_mark_visited()` 卻不在 `_errored_permits`，於是
`finalize_run()` 把它判成「這輪成功」並清掉既有 `error_streak`——同一個子資料夾
天天 403 也永遠到不了三輪告警（#114 review P1，與 #111 同一個錯誤類型：
資料層知道本輪不完整，連續失敗層得到相反結論）。

**零筆要先問資料夾還在不在（2026-10-14）：** 列檔用的查詢是 `'<id>' in parents`，
資料夾被刪掉之後它**不會報錯**，只是回零筆。於是「資料夾不存在了」與「資料夾是
空的」在列檔結果上一模一樣——那一天 14 個建照（來源 URL 正是 `gov_pdf_url_404.csv`
列管的失效連結）被記成 `empty`、`pdf: 0`，再被讀成「承造人的資料夾開著但裡面
沒東西」送出去。現在真的零筆時會多問一次 `files().get`（只在零筆時問，每輪十幾
次）：404 或 `trashed` 記 `source_gone`；403／5xx 一律當成未取得（`list_failed`
並進錯誤帳），因為權限被收回或對方掛掉都不足以斷定「不存在」，斷言失效會讓這案
被拿去找承造人。`source_gone` 會在本輪摘要以 🔗 列出——它是狀態不是失敗，所以不進 error
streak。**我們不主動聯絡承造人**（Zhe 2026-10-14 定），所以摘要的作用是讓這些案
一直看得見、而不是提示去發信；要不要補件由市府與承造人那邊自己走。

為什麼要分這麼細：2026-10-12 盤點「清單 438 案有沒有遺漏」時，99 案的
`pdf_count` 是 `None`，看起來全是「從沒量過」。實際上程式早就量到了，只是
`if not files:` 印一行「來源無檔案」就 return。結果是 57 個實測 0 和真正的未取得
無法區分，而 4 案「有檔案但不是 PDF」完全隱形——其中 `110建字第0038號` 有 13 個月
的 `.xls` 觀測資料從未被收進來。`no_pdf_but_other` 會在本輪摘要列出，等人決定
要不要支援該格式。

**Thread safety 設計：**
- `credentials`：共用（thread-safe）
- `httplib2.Http`：每 thread 獨立（`threading.local()` + `get_thread_drive_service()`）
- `state` 寫入：`_state_lock` 保護
- 輸出：`_print_lock` 保護
- 快取：`_target_file_cache` 每建案獨立 key，`_subfolder_cache` 跨建案共享但寫入不衝突（不同路徑）

### 步驟 2：upload_pdfs.py

```
Shared Drive
    │
    ▼ list_all_folders()：全量資料夾列表（~1,758 個）
    │  走 drive_utils.paginate_files_list()：nextPageToken 翻頁到底 +
    │  429/5xx 指數退避重試；持久失敗 raise（fail-closed）
    │  ⚠️ 歷史事故：單次呼叫上限 1000、未翻頁靜默截斷 758 個資料夾
    │     → 15+ 建案的 PDF 從未上傳（#65 修復 + catchup 補傳 166 份；
    │        #67/#68 將翻頁收斂為共用 helper，未翻頁的寫法從此絕跡）
    │
    ▼ 批次查詢所有 PDF（~63 次分頁，28,000+ 個）+ folder lookup table 對應資料夾
    │  parent 對不到資料夾表 → 計數 + 顯式告警（不再靜默丟棄）
    │  根目錄 PDF（非建案資料）→ ℹ️ 分開計數，不觸發告警
    │  （批次失敗時回退到逐資料夾查詢〔亦完整翻頁〕；任一資料夾持久失敗
    │    → raise 放棄本次掃描，絕不回傳部分結果〔fail-closed〕）
    │
    ▼ 寫出 state/pdf_inventory.json（已成功對應建案資料夾的 PDF 清單 snapshot，atomic）
    │  （不含根目錄 PDF 與 parent 對不到的 PDF——後兩者僅計數/告警）
    │  → weekly_snapshot 月度趨勢告警 / analyze_decline 的正式資料來源
    │
    ▼ 候選過濾 select_pdfs_to_upload() 純函式（#64）：排除清單 →
    │  history 去重 → run 內同名去重（記檔名供 operator 分辨）→
    │  filename_date_parser 解析檔名日期 →
    │  cutoff 30 天 rolling（正規化當日 00:00；--catchup-days N 可放大補掃）→
    │  max_uploads
    │
    ▼ 清單解析（parse_pdf_list）：抓**任何** http(s) 連結，交下游判斷能不能用。
    │  舊版只抓 drive.google.com 開頭 → 71 案在此被當「無連結」丟掉，
    │  link_resolver 只收到 2 個候選而非 73（模組測過了，但正式管線沒餵到料）。
    │  字元集用 RFC 3986 含 `:`——少了它 SharePoint 的 `/:f:/g/...` 會被切斷。
    │  `extract_folder_id_from_url` 同時限定 Drive 主機：其他空間常帶 `?id=`／`?oid=`，
    │  寬鬆比對會抓出假 folder id 再拿去查 Drive。
    │
    ▼ **`parse_pdf_list` 有兩個 consumer，必須分流**（PR #99 review P1）：
    │  match_permits 要完整清單（含非 Drive，供 registry／監控），
    │  但 PermitSync.run() 假設來源能直接抽出 folder id。不分流的話 run() 會為
    │  74 個非 Drive 網址都先建好 Shared Drive 目標資料夾，之後才在 sync_permit
    │  因 Invalid URL ID 失敗 —— 留下空資料夾與同步錯誤紀錄。
    │  → `run()` 在 `create_target_folder` **之前**呼叫 `_resolve_or_skip_indirect()`：
    │    解得出來的換成 Drive 網址納入同步（實測 27 案）；有 adapter 的保留走
    │    adapter 路徑（PR #107/#108）；兩者都不行的**剔除**並落檔到
    │    `unsupported_sources.json`（PR #103，不是靜默丟掉）。
    │    現況：清單 440 筆建照 → 403 案進同步、37 案接不到。
    │    詳見「非 Drive 來源」一節。
    │
    ▼ 間接連結解析（link_resolver，PR #95）：來源 URL 取不出 Drive folder id 時
    │  跟隨轉址／抓頁面找內嵌的 Drive 資料夾；**恰好一個才採用**（兩個以上視為有歧義
    │  而放棄——猜錯會把別人的資料夾掛到這個建案）。結果快取 14 天，來源 URL 變更即失效。
    │  URL 來自外部文件＝不可信輸入：逐跳檢查目的地、拒絕內網／回環／link-local。
    │  **真正的守門在連線層**：連線前查 DNS 驗 IP 擋不住 DNS rebinding（requests 實際
    │  連線時會再查一次，低 TTL 可讓兩次回不同 IP）。因此於 urllib3 `_new_conn()` 之後、
    │  送出任何資料之前，用 `getpeername()` 檢查**實際連上的**對端 IP。
    │  同時 `trust_env=False`、`proxies={}`：走 proxy 時連線由 ProxyManager 建立、
    │  完全不經過守門，且 peer 是 proxy 的 IP 檢查也沒意義（DNS 與連線都在 proxy 那端）。
    │  `proxy_manager_for()` 直接 raise，寧可大聲失敗也不要靜默失去防護。
    │
    ▼ 解析引擎健康探測（parser_health.probe）：近 24h 我方報告有 billing 失敗，或
    │  pending ≥6h 且期間零 completed → exit 5（EXIT_PARSER_HELD）今日不上傳（run_weekly_sync 記失敗並告警）
    │  只撞應用層閘門（quota）不擋——那是額度用完的正常結果，午夜重置
    │
    ▼ 解析預算守門（PR #80，詳見「告警送達與預算守門」）：
    │  單次門檻（對原始請求量，超過 BUDGET_CONFIRM_USD 需 --yes）
    │  → 鎖內原子預留（日上限：超過則裁切為今日剩餘可容納份數、耗盡擋下）
    │
    ▼ 逐一下載 → [POST 前一刻：日期仍等於預留日期？否則停批] → 上傳（2 秒間隔）
    │
    ▼ 成功立即寫入 state（flock + merge）；預算帳本：4xx 明確拒絕即時退 1 份，
    │  5xx／逾時／未知保守計入，finally 只退未嘗試份數（綁定預留日期）
```

### 步驟 2.5：match_permits.py（建案名稱交叉比對）

### 來源完整性：沒取到不可以變成 0（Q-232）

三個 API 來源各自回 `(資料, 問題)`，問題是 `None` 才代表**這一輪完整取得**：

| 來源 | 原本怎麼吞的 | 現在 |
|---|---|---|
| 4 construction-projects | 分頁中途非 200 就 `break`，把「前幾頁」當成全部 | 回報 `HTTP 500（停在第 N 頁）` |
| 5 construction-reports | 同上，另有「401 重試超過上限」也只印一行 | 兩種都回報 |
| 6 construction-alerts | `except Exception: print; return {}`，呼叫端完全不知道 | 回報 `HTTP 503` 或 `RuntimeError: …` |

`build_registry()` 在**六個來源都抓完、任何寫檔都還沒發生**的位置檢查，有任何一個不完整就拋 `SourceIncomplete`，這一輪不發布。

為什麼要擋在發布之前：這一步每輪會**無條件清掉每筆的 `live_alerts`** 再用這次抓到的資料重填（註解寫的「避免殘留錯誤匹配」本身沒錯）。所以來源 6 回空字典時，產物會被改寫成「全部建案都沒有告警」，而讀它的有三處——週報的 🔴 行動值／⚠️ 警戒值（`generate_weekly_report.py:72`）、步驟 3 的監測追蹤報告（`generate_permit_tracking_report.py:861`）、快照的監測警戒（`weekly_snapshot.py:146`）。**那不是少一點資料，是把「未取得」寫成 0**，而且落在最不能錯的欄位上。擋下來之後 registry 維持上一輪那份由完整來源建出來的資料，失敗則由上面四個出口各說一次。

沿用 `Z-1023-1` 的同一個判斷（量不到的資料夾不記成 0 份，改成讓這一步失敗）。注意 **200 ＋ 空結果是「真的沒有」，不是「沒取到」**——空字典本身不是問題，「空字典而且沒取到」才是，所以兩個值要一起傳。

**已知的殘餘缺口**（既有問題，刻意不在這支處理，已登記待辦）：

1. ~~`fetch_live_alerts()` 等來源讀取失敗時回空字典而不是往外拋~~ **已修（Q-232，見下方「來源完整性」）**。
2. 帳本是**單筆紀錄**，沒有跨行程鎖（`run_weekly_sync.sh` 沒有 flock）。手動執行和排程重疊時，後開始的那一輪會用自己的起點覆寫紀錄，先開始的那一輪收尾時就比不到自己的起點——它的成功發布會被記成「未確認」。PID 檢查擋得住「把還在跑的那輪算成失敗」，擋不住紀錄被覆寫。這個暴露是從步驟 1.5 繼承的（同一種帳），要修得整步序列化或改成以輪次 ID 為鍵的不可變紀錄。
3. 快照跑在步驟 3 之前，而 `permit_system_mapping.json` 是步驟 3 寫的，所以快照裡 mapping 那三個數字慢一輪（Q-227）。這支只負責 registry 那一側說實話。

這一步**刻意不拖垮整輪**：失敗時 `run_weekly_sync.sh:378–380` 沿用現有 registry 繼續。
2026-12-31 10:00 那輪因 `riskmap.today` 兩次 ReadTimeout 失敗，於是 registry 停在 12/29，
而摘要、`sync_status`、健檢、快照趨勢**四個出口一起失聲**（趨勢還印「名稱覆蓋：→ 不變」，
那個「不變」是資料沒更新造成的假安心）。Q-226 之後：`main()` 進比對前先寫 `pending`、
兩條出口各寫一筆 `state/step_result_match.json`，健檢多一項「名稱比對」，摘要多一行
「比對:」，趨勢在 registry 沒重建時改印「未更新」。降級沒有錯，錯的是降級之後失聲。

```
6 個資料來源交叉比對：
├── 1. 台北市政府 PDF（建照清單 + 來源資料夾名稱）
├── 2. Google Drive 來源資料夾名稱
├── 3. Google Drive PDF 檔名（含子資料夾遞迴掃描，26,820 個 PDF）
├── 4. riskmap.today API construction-projects（580 個，去重 + 滑動視窗匹配）
├── 5. riskmap.today API construction-reports
└── 6. riskmap.today API construction-alerts（即時警戒值）
    │
    ▼ 名稱清理（extract_name_from_filename，支援括號格式）
    │
    ▼ 通用名稱過濾（監測、監測報告、工地監測數據等不用於匹配）
    │
    ▼ 優先順序合併（手動確認 > alert_csv > api_match > drive_pdf > source_folder）
    │
    ▼ 名稱優化（API 名稱自動取代通用/短名稱）
    │
    ▼ 產出 state/permit_registry.json
        411 筆建案，378 筆有名稱（92%），66 筆有即時警戒

手動確認：31 筆建案名稱已由使用者逐一確認
API project 匹配：116 筆（滑動視窗 + 去重）
```

**`pdf_count` 不跟著名稱消失（2026-10-14）：** 來源 3 掃完 Shared Drive 的 PDF
之後，份數與名稱是**兩件獨立的事實**。原本兩者一起放在「名字抽得出來」那個條件
底下，於是 41 個建照（來源明明有 PDF，抽查目標資料夾實際 147／86／42 份）在
registry 連 `pdf_count` 欄位都沒有，而下游把「沒有欄位」讀成 0 份——最後變成
對外說「資料夾開著但裡面沒東西」。現在：

- `fetch_drive_pdf_names()` 對每個有 PDF 的建照都回一筆，名字抽不出來就是空字串；
  回傳 `(names, scan_complete)`。
- 名稱相關的邏輯只看 `named_only()` 篩過的那一份，份數看完整的那一份。分流只做
  一次，不靠兩個呼叫點各自加條件（否則 `name: ''` 會把既有名稱覆寫成空字串）。
- 份數寫入走純函式 `apply_pdf_count()`，規則同 `apply_url_probe`：**翻頁中斷時
  份數只是下限，不得覆寫有定論的數字**，改記 `pdf_count_scan_error_at` 讓「這輪
  沒數完」看得見，下一輪數完就寫數字並清掉標記。沒有這一條，Fix 本身會把
  146 份寫成 40 份——錯的數字長得像對的，比沒有數字更糟。

### 步驟 3：generate_permit_tracking_report.py

```
資料來源（4 路合併）：
├── Google Drive（批次查詢 + 子資料夾遞迴 + unique filename 去重）
├── riskmap.today API（19,000+ 筆報告，名稱模糊匹配 15,002 筆對應）
├── 台北市政府 PDF（建照清單 + 來源資料夾名稱）
└── state/permit_registry.json（建案名稱 + 即時警戒值）
    │
    ▼ 合併 + html.escape() + 名稱載入（6 來源交叉比對，92% 覆蓋）
    │
    ▼ 已結案標記（建照年份 ≤ 110 年且無系統報告）
    │
    ▼ 預設排序：最近更新排前面
    │
    ▼ 產出究心黑紅品牌 HTML 報告 + CSV

建案名稱來源（permit_registry.json 優先順序）：
  1. 手動確認（31 筆）
  2. construction-alerts API（即時警戒值，16 筆）
  3. construction-projects / construction-reports API
  4. Drive PDF 檔名（最大來源，288 筆）
  5. 來源 Drive 資料夾名稱（65 筆）

報告功能：
├── 「需要處理」儀表板（預設折疊，可捲動）
├── 動態日期計算（瀏覽器端 JS）
├── 搜尋（建照號碼 + 工地名稱，250ms debounce）
├── Segmented Control 篩選 + aria-pressed 無障礙
├── 排序箭頭（↑↓ 紅色指示器）
├── 狀態 badge 圖示（✔⏳⬆🏁──✖）
├── 擴大觸控熱區、nowrap 防斷行、空狀態提示
└── 水平捲動（手機不隱藏欄位）
```

#### 不變量 1.9：Drive 呼叫的「暫時性故障」只有一條規則，連線中斷也算在內

2026-10-17、10-18 兩輪各栽在一次傳輸中斷，整輪沒有產出報告：10/17 是
`TimeoutError: The read operation timed out`（`list_all_subfolders` →
`paginate_files_list`），10/18 是 `ConnectionResetError: [Errno 54]`（當時手寫的
PDF 批次掃描）。兩次不是同一個例外型別，但同一個步驟、同一支 API、同一類故障。

真因不是 Drive 不穩，是**步驟 3 的三道錯誤處理都以 `HttpError` 為鍵**：翻頁器的
重試、批次掃描的 fallback 觸發條件、fallback 自己的逐案 catch。`HttpError` 只涵蓋
HTTP 狀態碼，不涵蓋傳輸層——它是「這通呼叫失敗了」的**代理變數**，而代理變數漏掉
的那一塊，三個地方同時漏掉。

所以規則寫成兩個有名字的判準，都放在 `drive_utils`，各自只有一份：

- `is_transient_drive_error(exc)` 回答**值不值得重試**：429/5xx、讀取逾時、連線
  重設、DNS 暫時失敗、SSL 讀取中斷、`IncompleteRead`。憑證驗證失敗**不算**——
  重試不會讓憑證變對，立刻失敗比退避三輪有用。
- `DRIVE_CALL_ERRORS` 回答**這通呼叫失敗了**（HTTP 層或傳輸層都算），供呼叫端
  決定 fail-safe（例如退回逐資料夾掃描）。

兩者回答的是不同問題，所以刻意不共用一條規則。連帶三條：

- 重試預算**每頁一份**。一趟掃描要翻幾十頁，整趟共用一份會讓長掃描比單次呼叫更
  容易失敗，而長掃描正是要保住的那一個；同一頁內不同型別則共用同一份，不會變成
  「逾時三次再加五百三次」。
- 批次掃描與逐資料夾 fallback **都走 `paginate_files_list`**，不手寫翻頁（#65／#67
  就是手寫翻頁造成的靜默截斷）。fallback 的用途是「確保完整性」，所以它自己更不能
  在第 1000 筆截斷。
- fallback 量不到的資料夾**不記成 0 份**，而是讓這一步失敗。下游把 `pdf_count == 0`
  當成 `status='no_reports'`，在報告上就是「這個建案沒有監測報告」——對一個監測工具
  來說那是對承造人的錯誤指控。**錯的資料比缺的資料糟**（同步驟 1 `apply_pdf_count`
  那一條的理由）。
- **fallback 的統計範圍與篩選條件必須和正常路徑逐項對齊**（PR #124 review 的 P1／P2）。
  正常路徑是拿 `folder_id_to_permit`（含遞迴解出的子資料夾）去對 `parents[0]`，所以
  子資料夾裡的 PDF 算得到。fallback 原本只查「`'根資料夾' in parents`」，在 2026-10-23
  那輪的規模下是 **579 個建案資料夾 vs 1,546 個子資料夾**——漏掉的是絕大多數，而且
  漏掉的結果不是「失敗」而是「0 份」，也就是一份看起來正常、內容錯誤的報告。查詢也
  必須帶 `trashed=false`，否則垃圾桶裡的 PDF 會被算進份數。
  這兩個缺口在放寬捕捉之前就存在，只是當時傳輸錯誤會讓整步驟中止、走不到；
  **把中止換成 fail-safe，就必須先確認那條 fail-safe 本身是對的**，否則等於把
  「不發布」換成「發布錯的」。代價是 fallback 的查詢次數從 579 變成 2,125。
- **暫時性故障要照「函式庫實際丟出來的型別」分類，並在那一層測試**（P3）。
  `httplib2` 把 DNS 失敗轉成 `httplib2.ServerNotFoundError`，它的 MRO 只到
  `HttpLib2Error → Exception`，**不是** `socket.gaierror`／`OSError`／`HTTPException`
  的子類；原本只列 `socket.gaierror` 是「我們想像中的 DNS 例外」，對真正的呼叫路徑
  完全沒作用。測試要走真實的 `HttpRequest.execute()` 路徑（`HttpRequest` + `JsonModel`
  + 假 http），只用自家的假 service 測不到這一層。
  交叉對照：`googleapiclient` 的 `_retry_request` 自己也把 `ServerNotFoundError`
  列為傳輸錯誤。另外 `OSError(errno.ECONNRESET, ...)` 在 Python 會自動建成
  `ConnectionResetError`，所以 errno 那一類本來就涵蓋到——這一點有測試記錄，
  免得以後有人再補一次。

**同類缺口，本次刻意沒改**（2026-10-23 盤點）：另有 5 處 `files().list` 沒走共用
翻頁器——3 處自己手寫 `nextPageToken` 迴圈（`match_permits.py:459`、
`sync_permits.py:696`、`upload_pdfs.py:360`）、2 處是單頁呼叫
（`sync_permits.py:733`、`:763`），而且全部都是 `except HttpError`。它們位在
步驟 1／2／2.5，那幾步有逐案的錯誤隔離（一案失敗不會帶走整輪），風險等級不同；
要不要一起收斂見待確認清單。

**待開發：** 後端 API `report_category_name` 欄位 — AI 解析出的 `projectMetadata.projectName` 存在後端 DB（ConstructionSite.name），但 construction-reports API 未回傳此欄位。已建立 ClickUp task（[#86ex8c82c](https://app.clickup.com/t/86ex8c82c)），待後端在 `ConstructionReportListSerializer` 加入 `report_category_name`，即可實現 100% 自動化名稱覆蓋。

## 非 Drive 來源：adapter、未支援名單與定期重測

政府清單上的連結只有一部分是 Google Drive 資料夾。`parse_pdf_list` 改抓**任何**
http(s) 之後（PR #99），非 Drive 的部分分三條路：

```
非 Drive 來源 URL
    │
    ├─① link_resolver 解得出背後的 Drive 資料夾 → 換成 Drive 網址，走原本的同步路徑
    │
    ├─② 有對應 adapter → 兩條子路徑，由 adapter 有沒有 fetch_all() 決定：
    │   · 逐檔（redsun／pCloud）：list_files() → upload_remote_file() → upload_bytes()
    │   · 整包（Dropbox zip，提供 fetch_all）：_sync_via_bundle() → upload_bytes()
    │   兩路共用 check_file_exists 去重與子資料夾邏輯，只有取檔方式不同
    │   （PR #102/#107/#108，實測 7 案 417 份）
    │
    └─③ 兩者都不行 → 寫入 state/unsupported_sources.json（PR #103），
        並每 7 天重測一次（PR #109）
```

### 為什麼「接不到」也必須落檔（PR #103）

被剔除的 47 案若只出現在當輪 log，隔天就沒人知道有多少案接不到，也看不出名單在
變大還是變小。落檔之後才做得到三件事：依主機家族彙總、偵測「近期新增」（新失聯
要有人去追）、被 health_check 讀取並告警。

兩個實測才抓到的缺陷：

- `_resolve_or_skip_indirect()` 的 early-return 路徑原本不寫檔，名單因此**只會長不會縮**——修法是該路徑也要寫入（空清單也算結果）。
- 「近 14 天新增」原本比每筆的 `first_seen`。追蹤剛開始時每筆都很新，第二輪就誤報 41 件。改比 `baseline_since`：**基準建立之後**才出現的才算新增。

可見性機制本身也要被監督：`health_check` 會檢查 `generated_at` 是否過期
（`UNSUPPORTED_STALE_HOURS`），否則「名單沒長」與「寫入早就壞了」長得一模一樣。
而「同步是不是太久沒跑」直接**呼叫** `check_last_sync()` 取得結論，不複製它的門檻
——兩邊各寫一份閾值就會出現誰都不報的真空區間。

### 為什麼要定期重測（PR #109）

家族結論原本是 2026-09-29 人工探測後**手寫進程式碼的常數**（`FAMILY_FINDINGS`）。
兩個缺陷：會過期（承造人改好權限我們不會知道），粒度是家族（同家族內個別恢復看
不出來）。這與「失敗快取必須有到期日」是同一個錯——把**一次觀測**當成**永久事實**。

```
每 7 天 probe_once(url)：手動逐跳跟隨轉址（最多 5 跳）
    │
    ├── 轉址到已知登入端點（SharePoint _forms/default.aspx、accounts.google.com、
    │   login.microsoftonline.com、login.live.com…）→ auth_redirect      「需登入」
    ├── 連線失敗／非 200                              → unreachable       「連不上」
    └── HTTP 200                                      → reachable_unknown 「可開啟但未支援」
```

**刻意只認 URL 層級證據。** HTTP 200 一律不下結論。2026-09-29 我用 body 關鍵字判斷，
把 Dropbox 與 Synology gofile 都判錯——那些頁面本來就含 `signin` 字串，是 JS 外殼
不是登入牆，最後要用真實瀏覽器才分得出來。寧可留「可開啟但未支援」，也不要讓程式
替它看不懂的東西下結論。

不變量：

- **恢復要出聲**：先前 `auth_redirect`／`unreachable`、這次 200 → 記 `probe_recovered_at` 並在同步日誌印出。**第一次測到 200 不算恢復**（沒有先前結論就談不上恢復，否則第一輪會把整份名單報成好消息）。
- **探測結果跟著同一個連結走**：`build()` 只在 URL 未變時保留 probe 欄位。舊結論套到新連結＝憑空宣稱沒測過的事（同「快取鍵必須綁實體 ID」）。
- **時間戳不可信就重測**：解析失敗、或**時間戳落在未來**，一律 fail-open 倒向重測。未來時間戳會讓 `now - last` 變成負數、永遠不到期（實測塞 `2099-01-01` 可以卡到 2099 年）。反向風險也要擋：`probed_at == now` **不**算未來，同一輪剛測完的不會被測第二次。
- **重測失敗不影響名單本身**：probe 是加值資訊，整段包在 try/except 裡。**因此部分涵蓋是正常路徑，不是例外**——下一條才是重點。
- **彙總的分子分母必須同源**：家族案數是全體、verdict 只收測過的，混用會把 16 案裡測到的 1 案印成「16 案需登入（實測）」。狀態一律帶涵蓋率（`需登入，實測 1/16`）；組內不一致時逐項列案數（`混合：連不上 3、可開啟但未支援 1`）——家族只是分類，不是證據單位。涵蓋率是彙總時才算得出來的，所以**不可以寫死在 verdict 標籤裡**（這正是上一條缺陷的根源）。

`FAMILY_FINDINGS` 降為備援，只在某家族完全沒測過時使用。

### 實測基線（2026-10-02，37 案全測，66 秒）

| 家族 | 案數 | 實測 verdict |
|------|------|--------------|
| SharePoint | 16 | 需登入 16 |
| Synology 分享 | 10 | 可開啟但未支援 10 |
| Google（非資料夾） | 4 | 需登入 2、可開啟但未支援 2 |
| 自架主機（裸 IP） | 4 | 連不上 3、可開啟但未支援 1 |
| MEGA / OneDrive / redsun.linkmygoods.com | 各 1 | 可開啟但未支援 |

與 9/29 人工結論大致一致，兩處差異值得記：

- Synology 10 案從「需登入」**降級**為「可開啟但未支援」。DSM 登入牆在 JS 外殼後面，自動探測看不到，不該宣稱——這是刻意的誠實降級，不是退步。
- 自架主機 4 案中 3 案從「需登入」**修正**為實測連不上。手寫結論三天就開始偏離現實，這本身就是重測機制存在的理由。

**需登入的部分是揭露合規問題，不是工程問題**：北市規定承造人自設雲端庫，建管處只
彙整連結、不驗證可及性。這部分要走對外溝通，不是再寫 adapter。

數字要分證據等級講，不可併成一個：

| 證據 | 案數 | 說明 |
|------|------|------|
| 自動探測確認需登入（`auth_redirect`） | 18 | SharePoint 16 + Google（非資料夾）2 |
| 瀏覽器實測需登入、自動探測測不到 | 10 | Synology 分享（DSM 登入牆在 JS 外殼後，verdict 仍是 `reachable_unknown`） |

把這兩個加成「28 案需登入」會重犯本節要修的那個錯——**把人工結論與實測混成一個
數字**。要彙總時必須標明哪一部分是實測的。

### adapter 的安全邊界（PR #107/#108）

adapter 連的是外部文件指定的網址，與 link_resolver 同屬不可信輸入：

- `SourceFile` 帶 `allowed_hosts`（精確比對）與 `allowed_host_suffixes`（網域或子網域）**兩個獨立欄位**。後者要求至少兩段標籤，否則白名單可以被寫成 `.com`。
- `_open_guarded()` **手動逐跳**跟隨轉址：每次請求**之前**驗 scheme／無 port／主機白名單／跳數。交給 requests 自動跟隨等於把主機邊界還給對方；跳數在事後才數只是統計，不是防線。
- 單檔 64 MB；bundle（Dropbox zip）另有解壓後總量、成員數、zip-slip 路徑檢查與逐成員 magic bytes 檢查。
- bundle 每 7 個**日曆日**抓一次（見不變量 1.8），`state/bundle_fetches.json` 記錄。`mark_fetched` 只在**真的完成**時寫入（原本放在 `finally`，失敗也會被記成成功）。read-modify-write 由模組級 `threading.Lock` 保護、暫存檔名唯一——adapter 跑在 sync 的 ThreadPoolExecutor（5 並行）裡，無鎖時 24 筆更新曾只存活 4 筆，且只用 PID 命名暫存檔會讓並行寫入互相覆蓋並拋 FileNotFoundError。**這是 process 內的保護，不是 flock**；跨 process 併發（兩輪 sync 重疊）不在此防護範圍，目前靠排程每日一次與看門狗時間上限避免。

## State 管理

### 狀態檔案

| 檔案 | 用途 | 寫入頻率 | Git 追蹤 |
|------|------|----------|----------|
| `upload_history_all.json` | 永久上傳歷史（防重複上傳） | 每次成功上傳 | ✅ 是 |
| `permit_registry.json` | 建案名稱交叉比對結果（6 來源） | match_permits.py 執行時 | ✅ 是 |
| `gov_pdf_url_404.csv` | 失效來源 URL 列管表（給建管處）。**分兩種**：`本輪仍在市府清單`＝是（對方真的有東西要更新）／否（我們的 404 是舊判決，同步也不會再走訪它，因為走訪範圍同樣來自那份清單）／**未取得**（這輪根本沒取到清單——上游 PDF 改版或解析器回歸都會讓它靜默變成零筆，那是量不到，不可以寫成「全部離開」；`gov_permits` 沒有預設值，漏傳會當場 TypeError）。`最後重驗日` 是逐案的 `gov_pdf_url_checked_at`，不是輸出當天——舊版把每列都寫成當天，整張表的批次資訊會被抹平（2026-10-14 實測 47 筆全同一天，我因此把兩種狀況讀成一件事、對外講錯案數）。輸出日另成一列。**只抽到部分頁面時**（`ListMembership.complete` 為 false）集合是下限：在集合裡的照樣判「是」，不在的一律 `未取得`——不可以因為沒抽到就說人家離開清單。判定基準取**清單成員**（`fetch_gov_pdf_data` 的第二個回傳值 `permits_in_list`），不是「解析出連結的案」：後者少掉的那些會被標成「已離開清單」，而歷史日誌裡這個落差一度是 439 案中的 71 案（regex 只收 drive.google.com 的時期） | match_permits.py 執行時 | ✅ 是 |
| `sync_permits_progress.json` | 已處理建案清單、錯誤結算、來源量測（`source_scan`） | 每個建案 | 否 |
| `uploaded_to_geobingan_7days.json` | 已上傳 PDF 記錄（legacy 掃描快取於 pdf_inventory 建立後自動移除） | 每次成功上傳 | 否 |
| `pdf_inventory.json` | 建案 PDF inventory（已成功對應建案資料夾的 PDF；不含根目錄/unmatched。月度趨勢/decline 分析資料源；未落地前 consumer fallback 讀 legacy cache） | 每次掃描完成 | 否 |
| `sync_status.json` | 執行狀態與歷史。history 每筆另記 `degraded_steps`：步驟 1.5／2.5 這一輪失敗或沒寫下結果時留下原因與連續輪數（**不動 `status`、不進 `stats`**——降級是刻意的，整輪仍算成功）。`step_result_*.json` 每輪覆寫，沒有這個欄位的話，下一輪一跑完就再也查不出「那天整輪 ✅ 成功、但某一步其實掛了」（2026-12-31 那次是翻 22 週 log 才還原的）。同 `counts_unavailable` 的作法 | 每次執行 | 否 |
| `weekly_snapshots/{date}.json` | sync 後狀態快照（供 compute_diff 算趨勢） | 每次 sync | 否（local-only，見下） |
| `alert_state_healthcheck.json` / `alert_state_sync.json` | 告警去重狀態（各 producer 一個 namespace；key → level/first_seen/last_sent） | 通知真的送達時 | 否 |
| `link_resolution.json` | 間接連結解析快取（permit → folder_id／method／resolved_at；14 天保鮮，來源 URL 變更即失效；**失敗也快取**，否則每次同步都會對 43 個解不開的連結重打一輪） | 每日同步 | 否 |
| `upload_budget.json` + `.lock` | **今日**解析預算帳本（day/uploaded/**retried**/units/est_usd；flock；**跨日歸零**，**台北午夜**換日；舊月格式檔自動視為非今日而歸零） | 上傳或重推預留／退還時 | 否（重推走 `steps.retry_parse`，它自己預留） |
| `list_fingerprint.json` | 政府清單指紋（source／label／permit_count／sha256／last_changed）。`parse_incomplete` 每輪實寫：只抽到部分頁面那輪為 true，內容欄位保留上一次完整觀測，`incomplete_parse_at`／`_detail`／`_lower_bound` 留下是哪幾頁與本輪看到幾筆（不靠「時間戳相等」推論，clear_pending 會推進 last_checked） | 每次 sync 解析清單後 | 否 |
| `folder_deaths.json` | 來源資料夾由活轉死的紀錄（append-only，附 detected 日期與 pdf_count）。**fail-closed**：先原子寫入此檔成功才提交 registry——順序相反時，中斷會讓 registry 已存 404、下輪 prior 非 alive，該次死亡永遠偵測不到；讀到損毀 JSON 一律 raise，不靜默重置以免丟失歷史。事件以 `(permit, source_url)` 去重（**不含日期**）——death 已寫、registry 提交失敗時，下一輪（排程每日跑，通常是隔天）prior 仍是 alive、會再次偵測到同一次死亡；鍵若含偵測日，去重只在同一天有效。同一建案換新 folder URL 後再失效會自然形成新事件 | 偵測到新失效時 | 否 |
| `unsupported_sources.json` | 接不到的來源名單（permit → url／host／family／note／first_seen／last_seen，加上定期重測的 `probe_verdict`／`probed_at`／`probe_recovered_at`）。頂層帶 `baseline_since`（判定「近期新增」的基準，不可用每筆的 first_seen）與 `first_run`。**probe 欄位只在 URL 未變時保留** | 每次 sync 重建 | 否 |
| `bundle_fetches.json` | bundle 來源（Dropbox zip）的抓取時間戳，7 天間隔。只在真的抓完才寫；read-modify-write 由模組級 `threading.Lock` 保護 + 唯一暫存檔名（**process 內保護，非 flock**） | adapter 抓取成功時 | 否 |
| `permit_registry_receipt.json` | `permit_registry.json` 的發布收據：`seq`（累加）、`published_at`、`pid`、`run`、`registry_digest`（綁定它所認證的那份 registry）。**由步驟 2.5 在原子提交 registry 之後立刻寫**，是「這一輪有沒有重新發布過」的唯一證據（不從產物內容反推，理由見 `permit_registry.py`）。收據被刪掉時 `seq` 從 1 重算——只會讓「版本沒有前進」（計數維持原值、不歸零），不會製造假平安 | 每次成功提交 registry | 否 |
| `step_result_sync.json` / `step_result_upload.json` | 步驟計數由**產生端**落檔（synced／uploaded／failed／skipped 等），shell 不再從 log 文字 grep 回推。讀不到時回 `None` 而**不是 0**——「未取得」與「量到 0」必須分得開（119 輪 total_synced 都靜默顯示 0 就是這樣來的）。帶 run 起始時間做跨輪邊界 | 每個步驟結束 | 否 |
| `step_result_match.json` | 步驟 2.5（建案名稱比對）的成敗與**連續失敗輪數**，規則與 `step_result_inventory.json` **同一份實作**（`step_round.RoundLedger`），差別只在版本錨點：這裡是**發布收據**的身分（記在 `registry_version`，確不確定記在 `version_known`），不是檔案 mtime，不是 `max(updated_at)`，也不是內容指紋——三種從產物反推的作法各有各的誤判，見 `permit_registry.py` 那一列。另記 `republished`：這一輪有沒有**確認重新發布過**。快照與週報讀這個欄位，不自己從 `ok` 再推一次（推第二次就會和帳本漂開）；快照另外再確認「**現在這份 registry 還是帳本所認證的那一版嗎**」——步驟 2.5 收尾之後、快照跑之前被還原或被別的工具改掉時，`republished` 仍然是 True，而量到的已經不是它認證的那份資料，這種情況記 `superseded`，報表沿用快照時也要求兩端都是真的身分（`None == None` 不算對得上）（第五輪外部審查）。`ok` 與 `republished` 是兩件事，摘要分成三種講法：都成立＝「✅」；做完了但沒有確認到發布紀錄（例如收據寫不出來）＝「⚠️ 已重建，但沒有確認到新的發布紀錄」（健檢的連續計數不會因為這一輪解除）；**所有城市都發布完之後才出錯**（例如寫 URL 404 CSV 失敗）＝「⚠️ registry 已更新，但這一步在發布完成之後出錯」，而且不計入「連續幾輪沒更新」——對一份每輪都在更新的產物告警是假告警。「發布了幾次」是用**收據序號的差**數出來的（`permit_registry.sequence()` 在輪首與出錯時各讀一次），不拿版本字串前後比對：版本在「收據和 registry 對不上」時是 UNKNOWN，而 `UNKNOWN != '7@…'` 會把「開頭讀到 UNKNOWN、出錯後又讀回原本那份收據」誤判成發布過（第五輪外部審查）。歸零條件比步驟 1.5 嚴一級（`zero_requires_ok`）：要「確認版本前進」**且**「這一步自己回報成功」才歸零，因為它的產物是逐城市多次寫入。健檢的「名稱比對」讀它（連 2 輪 ⚠️、連 3 輪 ❌）。健檢**直接呼叫帳本自己的 `concluded_failures()`**（只讀不寫，實例在 `match_ledger.py`），不另外實作一次判定——原本各自實作的時候，被看門狗殺掉的那一輪產生端算 2 輪、健檢算 1 輪，而且健檢要等到下一輪開始才看得到；沒有下一輪就永遠不會出聲。另外「還沒有發布收據」只有在**沒有累積到要出聲的失敗**時才安靜：已經記下來的失敗是產生端自己寫的證據，不需要收據也成立（否則這套上線後只要步驟 2.5 一直失敗，12-31 那次事故可以原封不動地繼續下去）；摘要「比對:」那行讀本輪那筆；快照與週報 PDF 用它決定「名稱覆蓋」「監測警戒」「警戒」這幾個來自 registry 的數字能不能說「不變」 | 每輪兩次：進比對前一次（`pending`）、收尾一次 | 否 |
| `step_result_inventory.json` | 步驟 1.5（雲端硬碟清單）的成敗與**連續失敗輪數**（`consecutive_failures`，**確認發布了不同版本才歸零**；自稱成功但版本沒動或讀不到時維持原值）。數的是「`last_scan` 沒有前進的輪次」，並把當下的清單版本記在 `inventory_scan`、那個值確不確定記在 `scan_known`（問不出版本時沿用前一筆並標成 `false`——`null` 不可以同時代表「確認沒有版本」和「問不出來」；**沒有基準的計數健檢不採信**，而且從沒有基準變成讀得到版本的那一刻，之前那段無法確認連續性的帳會丟掉）：兩邊都確定且不同時連續才歸零（掉帳大多自己癒合），健檢也只在版本相符時採信。進行中那筆還記著寫它的 `pid`，回頭認定失敗前要先確認那個行程真的終止了（含 zombie）。進掃描前先寫一筆 `pending: True`，行程被看門狗 SIGKILL 時由下一輪開頭回頭認定成失敗。健檢的絕對判準讀它（連 2 輪 ⚠️、連 3 輪 ❌）——相對判準比的是 `last_scan` 與 `last_run`，兩邊一起停就凍結，連假期間抓不到持續失敗。摘要那行讀的是**本輪**那筆（帶跨輪邊界），健檢讀的是跨輪累計（刻意不帶邊界） | 每輪兩次：進掃描前一次（`pending`）、收尾一次；被看門狗殺掉就只剩前面那次 | 否 |

### Weekly snapshots：local-only state（PR #45）

`weekly_snapshots/` 是純粹的 sync-to-sync diff 工具：
- `get_previous_snapshot()` 只讀**最近 1 筆**非今天的快照
- `compute_diff(curr, None)` 三重容錯 — fresh clone 第一次 sync 無 trend 輸出、之後正常
- 月度趨勢（`check_monthly_activity_trend`）走 `uploaded_to_geobingan_7days.json`，**不依賴 snapshots**
- 真正的歷史歸檔在 ClickUp（每週 sync 自動上傳 PDF）

→ 不進 git。每位執行者本地各自維護自己的 snapshot 序列。

### 上傳歷史持久化（v3.7+）

`upload_history_all.json` 提交到 git，`load_state()` 啟動時自動合併：
```
load_state()
    ├── 讀取本地 state（uploaded_to_geobingan_7days.json，可能不存在）
    ├── 讀取 git 追蹤歷史（upload_history_all.json，始終存在）
    └── uploaded_files = 本地 ∪ 歷史（set union，不重複上傳）
```

### 跨 Process 安全寫入（v3.1+）

```
save_state(state)
    │
    ▼ fcntl.flock(LOCK_EX)     ← 排他鎖，阻擋其他 process
    │
    ▼ 讀取磁碟最新 state
    │
    ▼ merge uploaded_files（聯集）
    ▼ merge errors（去重）
    │
    ▼ 寫入 .tmp.{PID}          ← 每個 process 獨立暫存檔
    │
    ▼ os.replace()             ← POSIX 原子操作
    │
    ▼ fcntl.flock(LOCK_UN)     ← 釋放鎖
```

設計決策：
- **成功上傳立即寫入**：確保 crash 後不會重複上傳（冪等性）
- **錯誤記錄批次寫入**：每 10 次，遺失不影響上傳/跳過判斷
- **flock + merge**：多個 process 重疊執行時不會遺失對方的寫入

## 告警送達與預算守門（PR #79 / #80）

### 為什麼需要（2026-09 復盤）

- 健康檢查與 ClickUp 通道**早就存在、也一直在發**：Token 到期 9/11–9/14 連喊四天、「上傳暫停 N 天」每天一則連發 25 天——全進了沒人訂閱、沒 @ 人的 task。盲點不是「沒偵測」，是**告警沒到達人**。
- 後端 PDF 解析成本受 **OpenAI 專案花費上限**硬性節制（上限不在任何 repo 裡）。2026-09-14 一次上傳 178 份即打爆當日額度，後續 116 份卡 pending 一整天沒人知（PROD-348）。夜間上傳原本 `MAX_UPLOADS=0` 無上限。

### 告警送達（`notify.py` + `alert_state.py`）

```
health_check / record_sync_result
    │  current = {key: (level, message)}   ← 只含非 ok
    ▼
AlertState(namespace=producer).process(current, send)
    │  plan_alerts(prev, current, now)：
    │    新出現 → new；warning→error → escalated；last_sent ≥7 天 → reminder；消失 → resolved
    ▼
send(title, body, needs_mention)   ← needs_mention = 任一 error 級 new/escalated/reminder
    │  needs_attention（error 的新增/升級/提醒/**恢復**）→ Email（實測唯一會推播到人）
    │    ＋ ClickUp 留言（紀錄）；只有 warning → 只留 ClickUp
    │  單一旗標而非 mention/email 兩個：兩者在所有情境恆等，且 @ 對本人是空操作
    │  ClickUp comment array + type:tag block（純文字 @name 不會推播）
    ▼
只有「真正會到人的通道」回報成功才 save(new_state)   ← plan → send → commit
    │  需打擾（error 新增/升級/提醒/**恢復**）→ 看 Email；只有 warning → 看 ClickUp
    │  （未設定 Email 時退回看 ClickUp，避免整條通道卡死不發）
（失敗／例外：保留舊狀態、下一輪重發同事件）
```

不變量（review 定案）：

0. **送達判準要對準真正會到人的通道**（2026-09-16 實測教訓）：原本以 ClickUp @ 為
   送達依據，但機器人用 Zhe 本人的 token 發文——ClickUp 會把自我 @ 的 tag block
   吃成空的 `{"type": "tag"}`、也不通知自己發的留言，等於**結構上不可能送達**
   （Token 到期連喊四天無人察覺即此因）。改為 error 級以 **Email 成功**為判準，
   ClickUp 降為紀錄。教訓：測試只驗「payload 組得對」不夠，必須驗「對方真的收得到」。
   **error 的「已恢復」通知同樣要走 Email**——否則承諾的恢復通知一樣到不了人
   （review P2）；warning 與 warning 恢復維持純紀錄、不打擾。
1. **producer 各自 namespace 狀態檔**——共用時任一方都會把對方的項目判成 resolved、誤發恢復通知，隔天又當新告警重發。
2. **送達才落狀態**——否則 ClickUp 失敗會被抑制 7 天。
3. **乾跑唯讀**（不帶 `--notify`）——手動檢查不可悄悄壓掉之後的告警。

### 預算守門（`budget.py`）

```
upload_pdfs.main()
    │
    ▼ gate_and_reserve(mb, n=len(pdfs), 日上限, 單價, 門檻, --yes, kind='uploaded'|'retried')
    │    1) budget_gate(n)：對「原始請求量」估算，> BUDGET_CONFIRM_USD 且無 --yes → exit 3（尚未預留）
    │       （--yes 到此為止；它**不會**放寬下面的日上限）
    │    2) mb.reserve(n)：flock 內 讀今日餘額 → daily_gate → 立刻計入可放行份數
    │         投影 = 今日已用（上傳＋重推）+ 本次；超過日上限 → 裁切為今日剩餘可容納
    │         份數（0 則擋下、台北午夜重置）；只有 --override-daily-budget REASON 能全放
    ▼ ledger = ReservationLedger(mb, reserved, day=預留日期)
    │
    ▼ 每份：download → before_upload=ledger.begin_item()（POST 前一刻）
    │         當前日期 ≠ 預留日期 → 回 day_rolled_over：不 POST、不寫 error/歷史、停止整批
    │         否則 attempted += 1（視為已消耗）→ upload_to_geobingan
    │       settle(result)：error == 'rejected'（4xx）才 release(1, day)；其餘保留
    ▼ finally ledger.close()：release(reserved − attempted, day)   ← 只退從未嘗試的
```

回應分類（`upload_to_geobingan`）：

| 回應 | 回傳 | 預算處理 |
|------|------|----------|
| 2xx；502/504；逾時/連線錯誤重試耗盡 | dict | 已消耗（可能已送達） |
| 4xx；401 換發失敗且未再送出 | `False` | 確定零成本 → 即時退款 |
| 所有 5xx（含 503 重試耗盡、401 重試後 5xx）；未知例外 | `None` | 結果不明 → 保守計入 |

不變量（八輪 review 定案）：

1. **先預留、後退還**——事後累加會在中斷時漏記；預留即計入，最壞只會多算。
2. **只退確定零成本**——5xx 可能發生在後端已建報告／已進佇列之後。
3. **跨程序鎖 + PID 暫存檔**——排程與人工重疊不可吃到同一筆餘額。
4. **單次門檻對原始請求量**——預留結果必 ≤ 原始量，退還或跨日都無法讓放行超過已確認的量（消除 TOCTOU）。
5. **退還綁定預留日期**——帳本已切新的一天則 no-op，不重建昨日、不動今日。
6. **日期守門放在 POST 前一刻**——下載可耗時數分鐘；跨日停批，剩餘留待新的一天重新預留。
7. **模型要對得上後端的真實節流**（2026-09-16 確認）——後端是**每日 US$20**，不是月上限。用月模型會在還有日額度時無謂擋下上傳。
8. **日界要對到後端閘門的日界，不是猜 provider**——後端閘門是應用層的 `DATA_FOUNDRY_DAILY_BUDGET_USD`，鍵 `data_foundry:spend:{timezone.localdate()}`、`TIME_ZONE=Asia/Taipei`，即**台北日曆日、午夜重置**（2026-09-19 slayer 確認、origin/main 讀碼核對）。#85 曾誤設 UTC，帳本比後端晚 8 小時歸零：方向保守但不對齊。教訓：日界是後端的事實，去讀後端的碼，不要從「OpenAI 應該用 UTC」推。
9. **消耗額度的每條路徑都必須先預留**——手動 `retry-parse` 與上傳共用同一份日額度。事後記帳（`--reconcile-retry`）擋不住競態：在「已送出、尚未記帳」的空窗裡，夜間上傳讀到用量偏低而照常預留，兩者合計即超上限。因此重推走 `steps/retry_parse.py`，用同一個 `DailyBudget.reserve_retry()`（同一把鎖、同一份帳本）先佔額度再送出，並沿用同一套保守結算。
12. **「查不到」不可講成「沒有」**——`retry_parse` 的查詢階段 fail-closed：HTTP 非 200、網路例外、非 JSON、缺 `parse_status` 都進失敗清單而非被跳過。有任何查詢失敗就不宣告「沒有需要重推的報告」，並回 exit 4。原本一律 `except: continue`，整批查詢掛掉時會印出成功訊息並 exit 0，操作者以為積壓清空了。
10. **日界要擋在型別上**——`day_key()` 直接拒收 naive datetime，任何 aware 時間先換算成台北再取日期。時鐘統一走 `budget.budget_now()`；不靠呼叫點自律。
11. **兩道閘不可共用一個旗標**——`--yes` 只確認「這一批很大」，日上限一律強制裁切。若 `--yes` 同時放寬日上限，任何**合法**的大批次都會順帶突破後端硬限：55 份重推估 US$16.5、必須帶 `--yes` 才過單次門檻，今日已用 US$10 時本應只放 32 份，卻會全放 55 份、投影 US$26.5。要真的超支必須另外明講 `--override-daily-budget REASON`，理由會寫進日誌，排程不帶此旗標。
12. **沒有證據 ≠ 健康**——探測只看近 24h 視窗，空視窗原本回「健康」。2026-09-22 實例：前一天 11:00 的 billing 失敗滑出視窗後，探測印「解析引擎正常（completed 0、pending 0）」並放行 15 份，帳戶其實還沒加值。改法＝`state/parser_health.json` 持久化 held；觀測到壞就記、**看見完成才解除**、看不到任何東西就沿用上次狀態。死結出口＝`drain_stuck` 每天送 1 份 canary 探路（成本上限 1 份），或人工 `--skip-parser-health`。canary 的額度**保守結算**（同 `ReservationLedger`）：202 受理與逾時／5xx 的「結果不明」都算用掉，只有全數 4xx 明確拒絕或根本沒送出才允許當日再探——否則同日重跑會重複解析。canary 的 report id 存進 `canary_ids`，探測按 id 補抓（它是幾天前建立的，24h 視窗抓不到）。探測本身失敗時不寫狀態（沒有新資訊，不可清掉 held）。
13. **送進壞掉的佇列比不送更糟**——上傳免費，但撞頂／billing 失敗的解析停在 pending/failed **不會自動恢復**（後端 skip_reason=quota 不重試、午夜重置不放行、retry-parse 端點不查預算）。所以上傳前先探解析引擎健康（`parser_health`），異常就不送；探測本身失敗＝未知，同樣不送（fail-closed）。後端的 `parse_failure_kind` 不可信（billing 被標 invalid_json），只看 parse_error 原文分類。
14. **卡住要能自癒**——`steps/drain_stuck.py` 於 launchd 08:20（台北午夜重置後）只挑**我方**近 7 天上傳的 pending/failed，排除確定性失敗（輸出超上限），先探健康再走 `retry_parse` 的預留。「我方」以檔名比對且**副檔名無關**（Drive 有些檔名沒有 .pdf）。

營運：`DAILY_BUDGET_USD` 須與後端實際日上限對齊（目前 US$20）；`state/upload_budget.json` 為本機狀態，換機用 `python3 -m geobingan_sync.budget --set N` 初始化；`.pause_upload` 可在後端解析停擺或預算未確認時暫停步驟 2。

## 錯誤處理

### 整體執行時間上限（看門狗）

2026-09-27 實際踩到：Drive 掃描遇到 **51 次 Connection reset**，每次請求各自重試，
但**整體沒有上限**，一路跑了 **734.6 分鐘（12.2 小時）** 才放棄。兩個後果都很糟：

1. 壓到隔天的排程——launchd 10:00 又起一份，兩份並跑搶同一份狀態檔。
2. 失敗通知隔天才到，等於失去告警意義。

本機沒有 GNU `timeout`（coreutils 未安裝），所以 `run_weekly_sync.sh` 自帶看門狗：
背景子程序輪詢到期限後寫下 marker、`SIGTERM` 主程序，寬限
`TIMEOUT_GRACE_SECONDS`（預設 **60**）後 `SIGKILL`。

**兩個期限管的是兩件不同的事（2026-10-12）。** 一個期限同時管兩件，就會把
「機器睡過頭」誤判成「這一輪卡住」：

| 期限 | 用什麼時鐘 | 守什麼 | 預設 |
|---|---|---|---|
| `MAX_RUNTIME_SECONDS` | **清醒時間** | 這一輪真的卡住了 | 3600（正常跑 15–17 分） |
| `MAX_WALL_SECONDS` | 牆上時鐘 | 不要壓到下一次排程 | 79200（22 小時；0 = 不設） |

10/09 實際發生：機器睡了 81.6 分鐘，醒來時牆上時鐘早就過了「開始後 60 分」，
看門狗在第一次醒來就把執行砍掉——而那一輪實際只跑了 0.4 分鐘。砍它符合當時的
政策，但那個政策把「睡過頭」當成「卡住」。這台是電池供電、不會一直插電
（Zhe 10/12 確認），實測開機 **240.94 小時裡只醒著 54.13 小時**，所以這不是邊角
情境而是常態。

清醒時鐘怎麼來：macOS 的 `CLOCK_UPTIME_RAW` 在系統睡眠期間**不前進**，而
`time.monotonic()` 在 macOS 就是它（`CLOCK_MONOTONIC` 不行，它和牆上時鐘一樣會
繼續走）。`wd_awake_now()` 取這個值；取不到時退回牆上時鐘，但**一定出聲**——
無聲降級就是把 10/09 的誤殺偷偷帶回來。測試用 `WD_AWAKE_CMD` 注入假時鐘。

`MAX_WALL_SECONDS` 的 22 小時是這樣算的：launchd 每天 10:00 起一份，22 小時後是
隔天 08:00，留 2 小時餘裕。被睡眠凍結的那一輪因此可以跨多次 DarkWake（每次喚醒窗
約 180 秒）慢慢跑完，而不是第一次醒來就被砍。

marker 內容帶成因（`TIMEOUT:awake`／`TIMEOUT:wall`），告警文字跟著分開：操作者看到
「卡住」會去查 Drive 連線，看到「睡掉執行窗」要查的是電源與喚醒排程。

邏輯放在 `lib/watchdog.sh`（`wd_start`／`wd_stop`／`wd_kill_tree`），**抽出來才測得到**：
`tests/test_watchdog.py` 透過 `tests/fixtures/watchdog_harness.sh` source 正式那一份跑真流程，
而不是在測試裡抄一份邏輯——抄的那份會和正式的走鐘，等於沒測。

五個細節都是刻意的：

- **要殺整棵子程序樹**（review P1）。`kill -TERM $$` 不會動到 python／tee，它們會變成
  orphan 繼續掃 Drive、繼續寫狀態檔，隔天照樣和新排程衝突——超時等於沒做。
  `wd_kill_tree` 先把後代收集完再一起送訊號：父死後子程序會被 reparent，
  `pgrep -P` 就再也找不到它們。
- **cleanup 不可在一開始就取消看門狗**（review P1）。取消掉的話，負責「寬限後 SIGKILL」
  的程序就不存在了，宣稱的 grace 是假的。→ 超時路徑**不取消**；正常路徑在 cleanup
  **最後**才取消，讓 cleanup 本身也受同一個期限保護。

- **寬限要夠 `cleanup` 跑完 `record_sync_result`**（要連網發告警信／ClickUp）。太短會在
  通知送出前就 SIGKILL，變成「超時了但沒人知道」，正是要避免的事。
- **寬限也用清醒時鐘**（2026-10-12）。牆上計時的話，機器在 cleanup 期間睡著，
  SIGKILL 會在醒來的那一刻立刻落下，通知根本沒機會寄出——和 10/09 同一個錯誤，
  只是換到寬限期。牆上那一側只當最後保險（`WD_GRACE_WALL_FACTOR`，預設 60 倍），
  免得睡著的機器把殭屍程序無限期留著。
- **`trap 'exit 1' TERM`**：不設的話 bash 以 128+15=143 結束，巡檢看到 143 會誤導成
  「backoff 鎖死」。
- **超時用獨立的錯誤訊息**，不可混進「未預期的錯誤」——操作者會去查錯的方向。

- **超時成因要能分辨**：`TIMEOUT:awake` 與 `TIMEOUT:wall` 的處理方向完全不同，
  混成一條訊息會讓操作者查錯方向。

`MAX_RUNTIME_SECONDS=0` 可關閉整個看門狗（人工長跑補掃時用）；`MAX_WALL_SECONDS=0`
只關牆上那一側。

> `run_friday_report.sh` 目前未加：它只有 44 行、單一 Python 呼叫，尚未出現同類問題。若日後也卡住再比照處理。

### Shell 級聯保護（v3.1+）

```
run_weekly_sync.sh
│
├── 步驟 1 失敗 → 跳過步驟 2, 3（依賴同步資料）
│                  步驟 4 仍執行（推送現有報告）
│
├── 步驟 2 失敗 → 跳過步驟 3（報告會不完整）
│                  步驟 4 仍執行
│
└── 步驟 3 失敗 → 步驟 4 仍執行
```

**步驟 4 的分支守門**：這一步 `git push origin main`，但 `git commit` 會落在工作樹
**當下所在的分支**。開發期間工作樹常停在功能分支上，兩者就對不起來——2026-09-17
當天的報告 commit 落到 `feat/daily-budget`，`push origin main` 推了個沒動的 ref
（無聲成功），main 一整天沒收到報告，PR 還被灌進 4070 行狀態檔變動。現在非 `main`
時**一律不 commit**：報告與狀態檔留在工作目錄，回到 main 的下一次執行會一併帶走
（狀態是累積式的，晚一天提交不會遺失資料）。

而且這種情況**記為失敗**（`handle_error`），走既有告警通道。只印 warning 的話
`HAS_ERROR` 仍是 0、cleanup 寫入 success、exit code 是 0、告警不會響，而排程下一次
仍在同一個功能分支上執行——會變成每天跳過發布、線上報告無限期停更卻沒人知道，
等於把「commit 到錯的分支」換成「無聲停止發布」，一樣是無聲失效。

訊息裡的變數一律寫成 `${CURRENT_BRANCH}`。launchd 的環境常沒有 UTF-8 locale，
此時 bash 會把緊接其後的全形字位元組當成變數名的一部分，分支名整個消失、告警變
亂碼，正好在最需要看懂訊息的時候看不懂。

### 上傳重試策略

| HTTP Status | 行為 | 原因 |
|-------------|------|------|
| 200/201/202 | 成功 | — |
| 401 | 刷新 Token 後重試一次 | Token 過期 |
| 502/504 | 不重試，回傳 processing | PDF 可能已送達後端 |
| 503 | 指數退避重試（5s/15s/30s） | 伺服器暫時不可用 |
| Connection timeout | 指數退避重試 | 網路層逾時 |

### Exit Code 語意

| 情境 | Exit Code | Shell 偵測 |
|------|-----------|-----------|
| 掃描失敗 / 無資料夾 / 無 PDF | 1 | `if !` 觸發 handle_error |
| 全部已上傳 / 使用者取消 | 0 | 正常結束 |
| 上傳完成（有成功有失敗） | 0 | 正常結束 |
| 未預期例外 | 1 | `if !` 觸發 handle_error |
| 預算擋下（單次門檻未確認／日額度耗盡） | 3 | 記失敗並告警 |
| 重推查詢失敗（fail-closed，查不到不當成沒有） | 4 | 記失敗並**告警** |
| 解析引擎異常，今日不放行 | 5 | `EXIT_PARSER_HELD`，設計上的正常結果 |
| 上傳暫停（`.pause_upload`） | 6 | `EXIT_PAUSED`，設計上的正常結果 |

`health_check` 的 launchd 巡檢判斷「這個 job 是否正常結束」時：

    drainstuck 正常結束碼＝{0, 5, 6}

其餘一律告警。**exit 4 不在正常集合**——它代表重推查詢失敗，列為正常就會吞掉真正的
查詢失敗（這句話被 review 抓過兩次：#93 的 PR 內一次、#110 文件一次，所以上面那行
正規敘述由 `test_docs_consistency` 與 `health_check.py` 的 jobs 定義自動比對）。

## 檔名日期解析

### 支援格式（filename_date_parser.py）

| 模式 | 範例 | 解析結果 |
|------|------|----------|
| 西元年連字號 | `2026-02-23` | 2026-02-23 |
| 西元年8碼 | `20260303` | 2026-03-03 |
| 民國年中文 | `115年03月09日` | 2026-03-09 |
| **西元年中文**（優先於民國年） | `2026年08月21日` | 2026-08-21 |
| 未來日／早於 2000 | `開挖階段1160202NO.29` | **None**（視為解析失敗） |
| 月粒度（合成月底） | `115年09月`／`監測月報202609` | 當月可收；**下個月**才算未來 |
| 民國年點分隔 | `115.03.24` | 2026-03-24 |
| 民國年7碼（分隔） | `_1150311_` | 2026-03-11 |
| 民國年7碼（嵌入） | `連雲玥恒1150331報告` | 2026-03-31 |
| 短日期+路徑年份 | `2026/...0303觀測報告` | 2026-03-03 |

設計決策：
- 無法解析日期的檔案**跳過**（不上傳），避免誤判
- 4碼短日期**必須**有路徑年份上下文，否則跳過
- cutoff 使用 `>` 不含當天（農曆新年初一之後）

## JWT Token 管理

### jwt_auth.py 架構

```python
get_valid_token(current_token, refresh_token, refresh_url)
    → (valid_token, was_refreshed, new_refresh_token)
```

- **Thread-safe**：`_token_lock` 保護整個 check-and-refresh 流程
- **自動刷新**：過期前 5 分鐘（buffer_seconds=300）觸發
- **Refresh Token 自動輪替**：API 回傳新 refresh_token 時自動寫回 .env
- **降級策略**：刷新失敗時回傳舊 Token 嘗試（可能失敗但不中斷流程）
- **雙格式支援**：API 回應 `access`/`access_token` + `refresh`/`refresh_token` 都接受
- **所有呼叫者都持久化**：upload_pdfs、match_permits、report generator 刷新時都寫回 .env

## 設定管理

### 優先順序

```
config.py (from .env)  →  環境變數  →  硬編碼預設值
```

所有設定值（`SHARED_DRIVE_ID`、`MAX_UPLOADS`、`DELAY_BETWEEN_UPLOADS`、`CLICKUP_TOKEN`、預算相關的 `COST_PER_REPORT_USD`／`DAILY_BUDGET_USD`／`BUDGET_CONFIRM_USD`；`DAYS_AGO` 為歷史遺留、未參與日期窗計算——cutoff 固定 30 天或由 `--catchup-days` 覆蓋）統一由 `config.py` 從 `.env` 載入，各腳本 import 使用，不再有本地硬編碼覆蓋。多城市配置由 `city_config.py` 從 `cities.json` 載入，空白欄位自動回退到 `.env` 預設值。

## 測試策略

| 測試檔案 | 覆蓋模組 | Cases | 依賴 |
|----------|----------|-------|------|
| `test_parse_date_from_filename.py` | filename_date_parser.py | 21 | 無 |
| `test_jwt_auth.py` | jwt_auth.py | 14 | unittest.mock |
| `test_normalize_permit.py` | permit_utils.normalize_permit | 13 | 無 |
| `test_extract_name.py` | permit_utils.extract_name_from_filename | 16 | 無 |
| `test_config.py` | config.escape_drive_query | 7 | 無 |
| `test_drive_utils.py` | drive_utils.build_folder_resolver | 8 | 無 |
| `test_report_template.py` | report_template (HTML + CSV + XSS) | 11 | tempfile |
| `test_csv_import.py` | sync_permits.load_csv_list | 8 | tempfile |
| `test_resolve_list_pdf_candidates.py`／`test_download_pdf_list_fallback.py` | 清單動態解析、候選排序與去重、**內容驗證「配得出建照號→網址」**（PR #78；2026-12-30 抓錯文件事故） | 39 | monkeypatch ＋ `tests/pdf_fixtures.py` 造的最小真 PDF |
| `test_match_step_result.py` | 步驟 2.5 的成敗落檔、版本三態、健檢「名稱比對」連 2／3 輪、摘要「比對:」那行、快照趨勢不准在資料沒更新時說「不變」，以及**正式流程真的接上了**（shell 把本輪起點注入快照）（Q-226）。含部分城市發布、發布收據的各種情境（少了綁定欄位、registry 讀不出來都不可信）（重複內容仍算發布／別人改到 registry 或還原舊檔都會讓收據對不上／版本不隨時間改變／收據被刪或中途消失）、**真正跑一次 `commit_registry_with_deaths()`** 確認正式流程會發收據、「發布完成之後才出錯」不計入連續輪數、被殺掉的那一輪健檢當下就看得到、歷史降級紀錄、週報 PDF 的卡片與兩段告警標題與 ClickUp 摘要、真正跑一次 `save_snapshot()` 看落在磁碟上的那份 JSON，在另一個行程裡**實際呼叫健檢那個函式**量它載進來什麼（不是 grep 原始碼，`dotenv` 是 health_check 既有的基線），以及「假的 python3 實際跑一次 shell 片段」證明環境變數真的傳進去（快照與週報兩行都驗） | 118 | tmp_path, monkeypatch, subprocess |
| `test_alert_state.py`／`test_notify_mention.py`／`test_health_check_dedup.py` | 告警去重/升級、送達才落狀態、namespace 分離、mention payload（PR #79） | 23 | tmp_path |
| `test_budget.py`／`test_check_parse_backlog.py`／`test_process_single_pdf_classification.py`／`test_upload_response_classification.py` | 預算守門（預留/退還/跨日/POST 前守門/8 子程序併發/重推與上傳共用日額度）、解析積壓與預算檢查、回應分類（PR #80） | 40+ | tmp_path, subprocess |
| `test_list_parse_completeness.py` | 清單 PDF 部分抽頁：空白頁／拋例外都標成不完整（其餘頁照用）、指紋不覆寫基線也不報移除、沒有基線時 fail-closed、恢復不算變更、health_check 報 error、送通知不會讓告警靜默、production 接線把完整性傳到指紋 | 12 | tmp_path |
| `test_list_fingerprint.py`／`test_folder_deaths.py` | 清單指紋（變更／靜態退回／停更／寫入 fail-closed／通知 pending 重試）、來源資料夾由活轉死（fail-closed 排序／事件去重不含日期／損毀不重置）（PR #82） | 28 | tmp_path |
| `test_email_alert.py` | Email 通道（組信 MIME／未設定／SMTP 成功失敗／error 以 Email 判送達／warning 不寄信／未設定退回 ClickUp／**error 恢復走 Email 且失敗重試**） | 9 | monkeypatch |
| **合計** | | **306** | |

設計原則：
- **測試不得寫進正式落地路徑**——`download_pdf_list(dest=…)` 供測試注入；2026-09-16 曾因測試把 `/tmp/permit_list.pdf` 覆寫成 37 bytes 假檔，導致以該檔做的人工判讀誤判某建案已從政府清單下架
- 所有測試 import 零依賴模組（`permit_utils`、`drive_utils`），不觸發 credentials 或 Google API（lazy init）
- 可在 CI（無 credentials.json）或乾淨環境執行
- Smoke tests 覆蓋報告生成端到端路徑（含 XSS escaping、file round-trip）
- `normalize_permit` 和 `extract_name_from_filename` 統一在 `permit_utils.py`，消除 test import side effects

### 正式 state 檔的兩層防線（2026-10-12）

全專案有 **29 處**指向 `./state/…` 或 `REPO_ROOT/state/…` 的路徑，分佈在 **14 個
模組**（含 `health_check.py` 與 `tools/`），其中有些還是從別的常數算出來的
（`upload_pdfs.STATE_LOCK_FILE`）。測試只要呼叫到 production 函式、由它去寫，
就會寫到**營運中的狀態檔**——相對 CWD 的路徑在正式目錄跑 pytest 時指的就是真資料。

實際事故：`tests/test_report_date_upload.py` 呼叫 `upload_pdfs.process_single_pdf()`，
成功路徑立刻 `save_state(state)`，於是把測試那筆假的「資料夾/檔名」併進 7 天上傳
帳本（`uploaded_files` 取聯集）。那份 PDF 之後永遠不會被上傳，沒有任何錯誤訊息。
當天沒出事純屬運氣：測試用的檔名剛好已經在帳本裡。整套 1,025 條全綠、帳本已被
改寫——**沒有人在對帳**才是真正的缺口。

所以不逐一列舉模組常數（列舉法漏掉下一個新常數時同樣靜默），改為擋在路徑這個
邊界上，兩層：

1. **寫入當場被擋**（`conftest._no_real_state_writes`，autouse）。三個收口：
   - 開檔：`builtins.open` 與 `io.open`（`Path.write_text`／`Path.open` 走後者）。
   - `os.replace`／`os.rename`，**來源與目的地都看**。atomic 寫入是「寫
     `.tmp.<pid>` 再 replace」，只擋開檔會整條漏掉；反方向
     `os.rename(正式檔, tmp/x.json)` 等於刪除，只看目的地同樣漏掉，而且第二層
     也不一定補得回來（搬走再搬回、mtime 與大小一致，事後對帳看不出來）。
   - `os.remove`／`os.unlink`／`os.rmdir`（`shutil.rmtree` 的最後一步）。

   讀取不擋（那是另一類問題，由各自的 per-file fixture 導向暫存路徑）。保護範圍
   在 conftest 匯入時算好一次，不跟著 `chdir` 漂。
2. **整套跑完事後對帳**（`_production_state_unchanged`，session scope）。比對
   `(mtime_ns, 大小)`，連 subprocess、`os.utime` 這類繞過 Python 檔案 API 的
   路徑也抓得到。偽陽性只有一種：測試期間排程同步真的在寫 state。

另外 `upload_pdfs` 的四個路徑常數（`STATE_FILE`、`STATE_LOCK_FILE`、
`HISTORY_FILE`、`PDF_INVENTORY_FILE`）一律導向暫存目錄。`STATE_LOCK_FILE` 是
重點：它在 import 時就由 `STATE_FILE` 算好，只換來源常數的話 flock 仍舊開在正式
目錄——衍生常數不會跟著來源變（同「cache key 要涵蓋所有 baked-in state」）。
