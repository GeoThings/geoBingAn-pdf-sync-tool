#!/bin/bash
#
# geoBingAn PDF 週期同步執行腳本
# 用途：每週執行 PDF 同步和上傳流程
#
# 執行順序：
# 1. sync_permits.py - 從台北市政府網站同步最新建案 PDF 到 Google Drive
# 1.5 refresh_pdf_inventory.py - 重新整理雲端硬碟 PDF 清單 + 月度趨勢（不依賴 v2）
# 2. upload_pdfs.py - 上傳最近 7 天更新的 PDF 到 geoBingAn Backend
# 3. generate_permit_tracking_report.py - 生成建照監測追蹤報告
# 4. 更新線上報告 - 推送到 GitHub 自動更新線上版本
#
# 功能：
# - 自動狀態追蹤 (state/sync_status.json)
# - 失敗通知 (LINE Notify / macOS)
# - 完成摘要通知
#

# 關鍵步驟失敗即中止
set -e
set -o pipefail

# 切換到腳本所在目錄
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
cd "$SCRIPT_DIR"

# ── macOS：執行期間不准系統睡回去 ──────────────────────────────────────────
# pmset 的排程喚醒給的是 **DarkWake**（日誌明寫 window cap time=180 secs），
# 維護窗結束系統就睡回去；沒有 power assertion 的話整個 process 被凍結在原地。
#
# 2026-10-06 實測：牆上 63.5 分鐘的執行裡機器睡了 **49.2 分鐘**（6 段，最長
# 17 分），實際清醒只有 14.3 分鐘。掃描共享雲端的 HTTP 請求被凍 17 分鐘後
# socket 早就斷了，回報 "The read operation timed out"——那不是 Drive 慢，
# 是機器睡著。同一天看門狗也沒觸發，因為 `sleep` 不在睡眠期間前進。
#
# `-i` 擋 idle sleep，電池供電也有效（`-s` 只在插電時有效，這台是電池供電）。
# 找不到 caffeinate 不中止同步，但一定要出聲——這個缺口原本就是無聲的。
if [ "$(uname)" = "Darwin" ] && [ -z "${WEEKLYSYNC_CAFFEINATED:-}" ]; then
    if command -v caffeinate >/dev/null 2>&1; then
        export WEEKLYSYNC_CAFFEINATED=1
        exec caffeinate -i "$SCRIPT_DIR/$(basename "${BASH_SOURCE[0]}")" "$@"
    fi
    echo "⚠️  找不到 caffeinate：執行期間機器可能睡回去，同步會被凍結" >&2
fi

# 日誌目錄
LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR"

# Diagnostic trigger marker — 永遠寫入、不依賴後續 setup 成功
# 4 月某次 launchd 跑 weeklysync 失敗 (EX_CONFIG 78) → 進 backoff 鎖死 4 週、5/25 才發現
# PPID 區分觸發來源：launchd spawn 的 PPID 是 user-level launchd（通常低 PID，非 1）、手動跑是 user shell 高 PID
# 鏡像 PR #49 對 run_friday_report.sh 的處理（兩個 job plist 結構相同）
echo "[$(date '+%F %T')] === run_weekly_sync.sh triggered (PID=$$, PPID=$PPID) ===" >> "$LOG_DIR/weeklysync_trigger.log"

# 日誌檔案（使用日期時間命名）
LOG_FILE="$LOG_DIR/weekly_sync_$(date +%Y%m%d_%H%M%S).log"

# ── 整體執行時間上限（看門狗）────────────────────────────────────────────
# 2026-09-27 實際踩到：Drive 掃描遇到 51 次 Connection reset，每次請求各自重試，
# 但**整體沒有上限**，一路跑了 734.6 分鐘（12.2 小時）才放棄。後果：
#   1. 壓到隔天的排程（launchd 10:00 又起一份，兩份並跑搶同一份狀態檔）
#   2. 失敗通知隔天才到，等於失去告警意義
# 本機沒有 GNU timeout（coreutils 未安裝），所以自己看門。邏輯在 lib/watchdog.sh
# （抽出來才測得到；兩個 review P1 的理由也寫在那裡）。
# 兩個期限管的是兩件不同的事（2026-10-12）。一個期限同時管兩件，就會把
# 「機器睡過頭」誤判成「這一輪卡住」——10/09 實際發生：機器睡了 81.6 分鐘，
# 醒來時牆上時鐘早就過了「開始後 60 分」，看門狗在第一次醒來就把執行砍掉，
# 而那一輪實際只跑了 0.4 分鐘。這台是電池供電、不會一直插電（Zhe 10/12 確認），
# 實測開機 240.94 小時裡只醒著 54.13 小時，所以這不是邊角情境。
MAX_RUNTIME_SECONDS="${MAX_RUNTIME_SECONDS:-3600}"     # 清醒 60 分（正常 15–17 分）
# 牆上時間上限：守的是「不要壓到下一次排程」。launchd 每天 10:00 起一份，
# 22 小時後是隔天 08:00，留 2 小時餘裕。被睡眠凍結的那一輪因此可以跨多次
# DarkWake 慢慢跑完（每次喚醒窗約 180 秒），而不是第一次醒來就被砍。
MAX_WALL_SECONDS="${MAX_WALL_SECONDS:-79200}"          # 22 小時；0 = 不設
TIMEOUT_GRACE_SECONDS="${TIMEOUT_GRACE_SECONDS:-60}"   # SIGTERM 到 SIGKILL 的寬限（清醒計時）
TIMEOUT_MARKER="$LOG_DIR/.weeklysync_timeout.$$"
WAS_TIMEOUT=0
# shellcheck source=lib/watchdog.sh
source "$SCRIPT_DIR/lib/watchdog.sh"

# v2（riskmap.today）可用性的判斷。只放判斷、不做副作用，測試會 source 同一份。
# shellcheck source=lib/v2_gate.sh
. "$SCRIPT_DIR/lib/v2_gate.sh"
V2_SKIPPED=0

# 狀態變數
# 計數不再從日誌 grep（2026-09-30：三個樣式都靜默失準，見 geobingan_sync/step_results.py）。
# 各步驟把數字寫進 state/step_result_*.json，record_sync_result 讀資料。
# 這裡只傳「本輪何時開始」讓它判斷結果檔是本輪的，以及上傳是否被跳過。
UPLOAD_SKIPPED=""
HAS_ERROR=0
ERROR_MESSAGE=""
START_TIME=$(date +%s)
# ISO 格式的開始時間：record_sync_result 用它判斷結果檔是本輪寫的還是上一輪殘留。
# 沿用舊檔會把昨天的數字報成今天的，比報「未取得」更糟。
RUN_STARTED_ISO=$(date -Iseconds 2>/dev/null || date +%Y-%m-%dT%H:%M:%S)

# 今天是週幾（ISO: 1=Mon..7=Sun）— commit message 標籤 + 步驟 5 是否產 PDF 都用這個
# WEEKDAY 取值若失敗（極罕）會是空字串、後續比較 "1" 為 false、保守視為非週一（skip PDF + Daily label）
WEEKDAY=$(date +%u)
if [ "$WEEKDAY" = "1" ]; then
    COMMIT_LABEL="Weekly sync"
else
    COMMIT_LABEL="Daily sync"
fi

# 清理函數（在腳本結束時執行）
cleanup() {
    local exit_code=$?

    # 計算執行時間
    END_TIME=$(date +%s)
    DURATION_SECONDS=$((END_TIME - START_TIME))

    # 如果有未捕獲的錯誤
    # 超時要講清楚是超時，不可混進「未預期的錯誤」——操作者會去查錯的方向
    if [ -f "$TIMEOUT_MARKER" ]; then
        # marker 內容是 TIMEOUT:awake／TIMEOUT:wall。兩種成因的處理方向完全不同，
        # 告警文字要分開——操作者看到「卡住」會去查 Drive 連線，看到「睡掉執行窗」
        # 要查的是電源與喚醒排程。
        TIMEOUT_BY="$(cat "$TIMEOUT_MARKER" 2>/dev/null)"
        rm -f "$TIMEOUT_MARKER"
        WAS_TIMEOUT=1
        HAS_ERROR=1
        case "$TIMEOUT_BY" in
            *wall*)
                ERROR_MESSAGE="牆上時間超過 ${MAX_WALL_SECONDS}s 被終止（多為機器睡掉整個執行窗；清醒時間可能還沒用完）"
                ;;
            *)
                ERROR_MESSAGE="清醒執行時間超過 ${MAX_RUNTIME_SECONDS}s 上限被終止（正常 15–17 分；多為 Drive 連線重置後無上限重試）"
                ;;
        esac
    elif [ $exit_code -ne 0 ] && [ $HAS_ERROR -eq 0 ]; then
        HAS_ERROR=1
        ERROR_MESSAGE="未預期的錯誤 (exit code: $exit_code)"
    fi

    # 決定狀態（走 lib/v2_gate.sh 的 sync_final_status，不在這裡自己再寫一份）
    local STATUS
    STATUS="$(sync_final_status "$HAS_ERROR" "${V2_SKIPPED:-0}")"
    # partial 也要說得出原因，否則健檢只能顯示「partial」卻講不出為什麼
    if [ "$STATUS" = "partial" ] && [ -z "$ERROR_MESSAGE" ]; then
        ERROR_MESSAGE="${V2_SKIP_REASON:-需要 v2 的步驟被跳過}"
    fi

    # 使用環境變數傳遞給 Python，避免字串注入問題
    export SYNC_STATUS="$STATUS"
    export SYNC_RUN_STARTED="${RUN_STARTED_ISO}"
    export SYNC_UPLOAD_SKIPPED="${UPLOAD_SKIPPED}"
    export SYNC_DURATION_SECONDS="$DURATION_SECONDS"
    export SYNC_ERROR_MESSAGE="$ERROR_MESSAGE"

    echo "" | tee -a "$LOG_FILE"
    echo "📝 記錄執行結果..." | tee -a "$LOG_FILE"

    # 使用獨立的 Python 腳本處理通知和狀態記錄
    python3 -m geobingan_sync.steps.record_sync_result 2>&1 | tee -a "$LOG_FILE" || true

    # 完成訊息
    echo "" | tee -a "$LOG_FILE"
    echo "========================================" | tee -a "$LOG_FILE"
    DURATION_MINUTES=$(echo "scale=1; $DURATION_SECONDS / 60" | bc)
    # 看門狗在這裡才取消，而且只在**非超時**路徑取消（review P1-2）：
    #  - 取消得太早 → cleanup／通知卡住時沒人殺它，宣稱的 grace 是假的
    #  - 超時路徑不取消 → 讓 wd 的 grace→SIGKILL 真的生效
    #  - 正常路徑放最後 → cleanup 本身也受同一個期限保護
    if [ "${WAS_TIMEOUT}" -eq 0 ]; then
        wd_stop
    fi

    if [ $HAS_ERROR -eq 0 ]; then
        echo "✅ 週期同步執行完成 - $(date)" | tee -a "$LOG_FILE"
    else
        echo "⚠️ 週期同步執行完成（有錯誤） - $(date)" | tee -a "$LOG_FILE"
        echo "錯誤訊息: $ERROR_MESSAGE" | tee -a "$LOG_FILE"
    fi
    echo "執行時間: ${DURATION_MINUTES} 分鐘" | tee -a "$LOG_FILE"
    echo "========================================" | tee -a "$LOG_FILE"
    echo "" | tee -a "$LOG_FILE"

    # 清理超過 30 天的舊日誌
    find "$LOG_DIR" -name "weekly_sync_*.log" -mtime +30 -delete 2>/dev/null || true

    exit $HAS_ERROR
}

# 註冊清理函數
trap cleanup EXIT

# 錯誤處理函數
handle_error() {
    local step="$1"
    local message="$2"
    HAS_ERROR=1
    ERROR_MESSAGE="$step: $message"
    echo "❌ 錯誤: $ERROR_MESSAGE" | tee -a "$LOG_FILE"
}

echo "========================================" | tee -a "$LOG_FILE"
echo "🚀 開始執行週期同步 - $(date)" | tee -a "$LOG_FILE"
echo "   ⏱️  執行時間上限 ${MAX_RUNTIME_SECONDS}s（清醒計時）／牆上 ${MAX_WALL_SECONDS}s" \
    | tee -a "$LOG_FILE"
echo "========================================" | tee -a "$LOG_FILE"
# SIGTERM 時走正常的 cleanup 並回確定的結束碼。
# 不設的話 bash 會以 128+15=143 結束，巡檢看到 143 會誤導成「backoff 鎖死」。
trap 'exit 1' TERM
wd_start

# 啟動虛擬環境（關鍵步驟，失敗會觸發 set -e 退出）
if [ ! -f "$SCRIPT_DIR/venv/bin/activate" ]; then
    handle_error "初始化" "找不到虛擬環境"
    exit 1
fi
source "$SCRIPT_DIR/venv/bin/activate"

# 預編譯 .pyc（避免 Python 升級後首次執行 import 極慢，跳過 venv）
python3 -m compileall -q -x 'venv|__pycache__|\.git' "$SCRIPT_DIR" 2>/dev/null || true

# 記錄開始執行
python3 -c "
from geobingan_sync.sync_status import SyncStatus
status = SyncStatus()
status.start_run()
" 2>&1 | tee -a "$LOG_FILE"

# 檢查 Refresh Token 有效期
echo "" | tee -a "$LOG_FILE"
echo "🔑 檢查 Token 有效期..." | tee -a "$LOG_FILE"
# 暫時關閉 errexit 以取得 Python exit code（非零不代表腳本錯誤）
set +e
# 判讀在 geobingan_sync/steps/check_refresh_token.py，不寫在這裡：
# inline python 測不到，而原本那段在 exp 不是數字時會拋 TypeError、以 exit 1
# 結束，於是「讀不出來」被下面的 elif 當成「快過期」放行 v2（#125 review P2）。
# exit code：0=ok 1=快過期 2=已過期 3=讀不出來。
TOKEN_CHECK=$(python3 -m geobingan_sync.steps.check_refresh_token 2>&1)
TOKEN_EXIT=$?
set -e

TOKEN_STATE="$(v2_token_state "$TOKEN_EXIT")"
if ! v2_usable "$TOKEN_STATE"; then
    V2_SKIPPED=1
    V2_USABLE=0
else
    V2_USABLE=1
fi

if [ $TOKEN_EXIT -eq 2 ]; then
    DAYS=$(echo "$TOKEN_CHECK" | grep -o '[0-9.]*')
    echo "❌ Refresh Token 已過期 ${DAYS} 天，請登入 riskmap.today 更新" | tee -a "$LOG_FILE"
    # **不在這裡直接發通知。** 原本這段直接呼叫 send_notification(mention=True)，
    # 繞過告警狀態機——v2 關站後每一輪都會走到這裡，等於每天 @ 一次，正好抵銷
    # 「partial 走 warning、不 @、七天提醒一次」的政策（#125 review P3）。
    # 這件事有兩個地方會報，都有去重：本輪會記成 partial 並帶原因（走 sync 的
    # 告警狀態機），健檢的「JWT Token」項也會報。
    echo "   🔔 告警交給狀態機：本輪記 partial 並帶原因；健檢的 JWT Token 項另有一條" \
        | tee -a "$LOG_FILE"
    # **不 exit。** 步驟 1（台北市網站 → Google 雲端硬碟）用 Google 服務帳號憑證，
    # 不需要 riskmap 的 token；而新版 riskmap.taipei 的資料源就是那個雲端硬碟，
    # 所以它是唯一不能停的一步。原本這裡 exit 1 等於讓一個步驟 1 用不到的憑證，
    # 擋掉最重要的那一步（ClickUp z956jf7zrd）。
    echo "   ⏭️  跳過需要 v2 的步驟（2 上傳、2.5 名稱比對、3 追蹤報告）：${V2_SKIP_REASON}" \
        | tee -a "$LOG_FILE"
    echo "   ➡️  步驟 1（台北市 → 雲端硬碟）照常執行；本輪會記成 partial" | tee -a "$LOG_FILE"
elif [ $TOKEN_EXIT -eq 1 ]; then
    DAYS=$(echo "$TOKEN_CHECK" | grep -o '[0-9.]*')
    echo "⚠️  Refresh Token 將在 ${DAYS} 天後過期，請儘快更新" | tee -a "$LOG_FILE"
    python3 -c "
from geobingan_sync.notify import send_notification
send_notification('⚠️ geoBingAn Token 即將過期', 'Refresh Token 將在 ${DAYS} 天後過期，請登入 riskmap.today 更新 .env 中的 Token', use_clickup=True)
" 2>&1 | tee -a "$LOG_FILE" || true
    echo "   繼續執行同步流程..." | tee -a "$LOG_FILE"
elif [ $TOKEN_EXIT -eq 3 ]; then
    # 讀不出來不等於還能用，也不等於已過期。對 v2 fail-closed，步驟 1 照跑。
    echo "❌ Refresh Token 判讀失敗：${TOKEN_CHECK}" | tee -a "$LOG_FILE"
    echo "   ⏭️  跳過需要 v2 的步驟；步驟 1 照常執行，本輪記 partial" | tee -a "$LOG_FILE"
else
    DAYS=$(echo "$TOKEN_CHECK" | grep -o '[0-9.]*')
    echo "✅ Refresh Token 有效期剩餘 ${DAYS} 天" | tee -a "$LOG_FILE"
fi

# 網路就緒檢查：阻塞等 DNS resolver ready 再開跑，根治 launchd post-wake DNS race (#59)
# 即使逾時也只記警告、不 abort（交由步驟 1 既有錯誤處理）
echo "" | tee -a "$LOG_FILE"
set +e
python3 -m geobingan_sync.steps.network_ready 2>&1 | tee -a "$LOG_FILE"
set -e

# 步驟 1: 同步 PDF 從台北市政府到 Google Drive
STEP1_FAILED=0
echo "" | tee -a "$LOG_FILE"
echo "📥 步驟 1/4: 同步 PDF 從台北市政府網站..." | tee -a "$LOG_FILE"
echo "----------------------------------------" | tee -a "$LOG_FILE"
if ! python3 -m geobingan_sync.steps.sync_permits 2>&1 | tee -a "$LOG_FILE"; then
    handle_error "步驟1" "同步 PDF 失敗"
    STEP1_FAILED=1
fi

# 步驟 1.5: 重新整理雲端硬碟 PDF 清單 + 月度監測趨勢
#
# 刻意放在這裡：**步驟 1 之後、v2 閘門之前，而且不吃 $V2_SKIPPED、也不吃
# $STEP1_FAILED**。這一步量的是「雲端硬碟裡現在有什麼」，只要 Google 服務帳號
# 憑證，一行 v2 都用不到。
#
# 原本它長在步驟 2（上傳）的 main() 裡，於是 2026-10-02 `.pause_upload` 一加，
# 清單就凍結了 74 天，然後在 12/07 發出「2026-11 監測報告下滑 100%（0 份）」的
# 假警報——同一期間雲端硬碟每個平日都有 40 份以上新報告寫入（ClickUp z956jf7zrd，
# slayer 12/13 追蹤）。把它掛在任何會被關掉的步驟底下，都會再發生一次。
#
# 不讓它擋住整輪：掃描失敗只出聲，不設錯誤旗標——報告本身已經進到雲端硬碟了，
# 一次 Drive 抖動不該把整輪記成失敗。
#
# 🔴 2026-12-29 更正（pdf-sync/Z-1228-1）：這裡原本接著寫「持續失敗由健檢的
# 『清單庫存新鮮度』接手，那一項讀 inventory 的 last_scan，所以這個缺口不會再是
# 無聲的」——**連假期間那句是錯的**。那一項當時唯一的判準是相對的（last_scan 比
# 同步的 last_run），兩邊一起停就凍結；2026-12-24 的逾時連過四輪健檢都還是綠燈。
# 現在這一步會把成敗寫進 state/step_result_inventory.json（連續失敗次數由它累加），
# 健檢多一條絕對判準（連 2 輪 ⚠️、連 3 輪 ❌），執行摘要也多一行「清單」。
echo "" | tee -a "$LOG_FILE"
echo "🗂️  步驟 1.5: 重新整理雲端硬碟 PDF 清單..." | tee -a "$LOG_FILE"
echo "----------------------------------------" | tee -a "$LOG_FILE"
if ! python3 -m geobingan_sync.steps.refresh_pdf_inventory --notify 2>&1 | tee -a "$LOG_FILE"; then
    echo "⚠️  步驟 1.5 未完成：清單這輪沒有更新（成敗已寫進 state/step_result_inventory.json；\
健檢連 2 輪 ⚠️、連 3 輪 ❌，執行摘要的「清單」那行也會寫出來）" \
        | tee -a "$LOG_FILE"
fi

# 如果步驟 1 失敗，跳過後續依賴步驟
if [ $STEP1_FAILED -ne 0 ]; then
    echo "⚠️  步驟 1 失敗，跳過步驟 2-3（依賴同步資料）" | tee -a "$LOG_FILE"
else

# （原「清除 PDF 快取」區塊已移除：掃描快取機制已拆除，
#   且在 inventory 建立前清空 legacy cache 會毀掉月度告警的 fallback 資料源）

# 步驟 2: 上傳最近 7 天的 PDF 到 geoBingAn Backend
# 可用 .pause_upload 旗標檔暫停上傳（例如後端 AI 停用期間，避免堆積 parse 失敗的報告）。
# 恢復方式：rm .pause_upload。同步其餘步驟（1 / 2.5 / 3 / 4 / 5）照常執行。
STEP2_FAILED=0
if [ $V2_SKIPPED -ne 0 ]; then
    UPLOAD_SKIPPED="v2_unusable"
    echo "" | tee -a "$LOG_FILE"
    echo "⏭️  步驟 2/4: 跳過上傳（${V2_SKIP_REASON}）" | tee -a "$LOG_FILE"
elif [ -f "$SCRIPT_DIR/.pause_upload" ]; then
    echo "" | tee -a "$LOG_FILE"
    echo "⏸️  步驟 2/4: 上傳已暫停（偵測到 .pause_upload 旗標，恢復：rm .pause_upload）" | tee -a "$LOG_FILE"
    sed 's/^/   /' "$SCRIPT_DIR/.pause_upload" 2>/dev/null | tee -a "$LOG_FILE" || true
    # 跳過是「確定沒上傳」，不是「沒量到」——要讓摘要報 0 而不是未取得
    UPLOAD_SKIPPED="paused"
else
    echo "" | tee -a "$LOG_FILE"
    echo "📤 步驟 2/4: 上傳最近 7 天的 PDF 到 Backend..." | tee -a "$LOG_FILE"
    echo "----------------------------------------" | tee -a "$LOG_FILE"
    if python3 -m geobingan_sync.steps.upload_pdfs 2>&1 | tee -a "$LOG_FILE"; then
        :
    else
        # PIPESTATUS[0] 是 python 的結束碼（pipefail 下 $? 也是，但這裡明確取）。
        # 5＝EXIT_PARSER_HELD，解析引擎探測擋下（帳戶沒餘額／worker 停擺）：要告警
        # 但訊息要講清楚，不能跟「上傳失敗」混在一起，否則操作者會去查上傳而不是後端。
        UPLOAD_RC=${PIPESTATUS[0]}
        if [ "${UPLOAD_RC}" -eq 5 ]; then
            handle_error "步驟2" "解析引擎異常，今日上傳已暫停（見上方探測結果；後端修復後會自動恢復）"
        else
            handle_error "步驟2" "上傳 PDF 失敗（exit ${UPLOAD_RC}）"
        fi
        STEP2_FAILED=1
    fi
fi

# 步驟 2.5: 建案名稱交叉比對
echo "" | tee -a "$LOG_FILE"
if [ $V2_SKIPPED -ne 0 ]; then
    echo "⏭️  步驟 2.5: 跳過名稱交叉比對（${V2_SKIP_REASON}），沿用現有 registry" \
        | tee -a "$LOG_FILE"
else
echo "🔍 步驟 2.5: 建案名稱交叉比對..." | tee -a "$LOG_FILE"
echo "----------------------------------------" | tee -a "$LOG_FILE"
if ! python3 -m geobingan_sync.steps.match_permits 2>&1 | tee -a "$LOG_FILE"; then
    echo "⚠️  名稱比對失敗，使用現有 registry 繼續" | tee -a "$LOG_FILE"
fi
fi  # end V2_SKIPPED check (步驟 2.5)

# 儲存快照 + 偵測新建案
echo "" | tee -a "$LOG_FILE"
echo "📸 儲存快照 + 偵測新建案..." | tee -a "$LOG_FILE"
if [ $V2_SKIPPED -ne 0 ]; then
    # 快照讀的 permit_system_mapping.json 與 permit_registry.json **只由步驟 2.5
    # 與步驟 3 更新**，而這一輪它們都被跳過了。照寫下去會產生一份日期是今天、
    # 內容卻沒量到的快照，而趨勢是拿前後兩份快照相減——結果會顯示「建案 +0、
    # AI +0」，而「+0」和「沒量到」在那個輸出裡分不出來（#125 review P1）。
    # 未取得 ≠ 0，所以這一輪不寫快照。
    echo "⏭️  跳過快照（${V2_SKIP_REASON}）：mapping／registry 這輪沒更新，" \
        | tee -a "$LOG_FILE"
    echo "   寫下去會變成一份「今天的」快照卻是舊資料，趨勢會假報 +0" \
        | tee -a "$LOG_FILE"
else
    # SYNC_RUN_STARTED 只注入這一行，不全域 export（Q-226）：快照要靠它判斷
    # 「步驟 2.5 這一輪有沒有重建 registry」，否則趨勢那段會繼續把「資料沒更新」
    # 印成「不變」。而全域 export 會連帶改到 sync_permits 的
    # `sync_errors.record_error(run=...)`／`finalize_run(run=...)`——那是
    # 114建字第0040號「連續 N 輪」那本帳（Q-195），不在這支的範圍。
    SYNC_RUN_STARTED="${RUN_STARTED_ISO}" \
        python3 -m geobingan_sync.steps.weekly_snapshot --notify 2>&1 | tee -a "$LOG_FILE" || true
fi

# 步驟 3: 生成建照監測追蹤報告
# 如果步驟 2 失敗，跳過報告生成（會使用不完整的資料）
if [ $V2_SKIPPED -ne 0 ]; then
    echo "" | tee -a "$LOG_FILE"
    echo "⏭️  步驟 3: 跳過追蹤報告（${V2_SKIP_REASON}）" | tee -a "$LOG_FILE"
    echo "   這一步要帶 token 去分頁抓 v2 的 reports API，沒有 v2 就產不出報告。" \
        | tee -a "$LOG_FILE"
    echo "   既有的線上報告保留不動——舊報告比錯報告好。" | tee -a "$LOG_FILE"
elif [ $STEP2_FAILED -ne 0 ]; then
    echo "" | tee -a "$LOG_FILE"
    echo "⚠️  步驟 2 失敗，跳過步驟 3（報告會使用不完整的資料）" | tee -a "$LOG_FILE"
else
echo "" | tee -a "$LOG_FILE"
echo "📊 步驟 3/6: 生成建照監測追蹤報告..." | tee -a "$LOG_FILE"
echo "----------------------------------------" | tee -a "$LOG_FILE"
if ! python3 -m geobingan_sync.steps.generate_permit_tracking_report 2>&1 | tee -a "$LOG_FILE"; then
    handle_error "步驟3" "生成報告失敗"
fi
fi  # end STEP2_FAILED check

fi  # end STEP1_FAILED check

# 步驟 4: 更新線上報告到 GitHub
echo "" | tee -a "$LOG_FILE"
echo "🌐 步驟 4/4: 更新線上報告到 GitHub..." | tee -a "$LOG_FILE"
echo "----------------------------------------" | tee -a "$LOG_FILE"

# 複製報告到 docs 目錄
if [ -f "$SCRIPT_DIR/state/permit_tracking_report.html" ]; then
    if ! cp "$SCRIPT_DIR/state/permit_tracking_report.html" "$SCRIPT_DIR/docs/index.html"; then
        handle_error "步驟4" "複製報告失敗"
    else
        echo "✅ 已複製報告到 docs/index.html" | tee -a "$LOG_FILE"
    fi
else
    echo "⚠️ 找不到報告檔案，跳過複製" | tee -a "$LOG_FILE"
fi

# 提交並推送到 GitHub（檢查報告或上傳歷史是否有變更）
cd "$SCRIPT_DIR"

# 分支守門：本步驟固定 push 到 main，但 commit 會落在工作樹「當下所在的分支」。
# 開發期間工作樹常停在功能分支上（2026-09-17 就把當天的報告 commit 到
# feat/daily-budget，main 一整天沒收到報告、PR 還被灌進 4070 行狀態檔變動）。
# 因此非 main 時一律不 commit：檔案留在工作目錄不動，下一次在 main 上執行會一併帶走。
#
# 而且**必須記成失敗**（review P1）。只印 warning 的話 HAS_ERROR 仍是 0：cleanup
# 會寫入 success、exit code 是 0、既有告警不會響，而 launchd 下一次仍在同一個功能
# 分支上執行。結果會是每天都跳過發布、線上報告無限期停更，卻沒有任何人知道——等於
# 把「commit 到錯的分支」換成「無聲停止發布」，同樣是無聲失效。
# 注意：下面一律用 ${CURRENT_BRANCH} 大括號形式。launchd 的環境常沒有 UTF-8 locale，
# 此時 bash 會把緊接在後的全形字（如「（」）的位元組當成變數名的一部分，分支名會
# 整個消失、告警訊息變亂碼——正好在最需要看懂訊息的時候看不懂。
CURRENT_BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)"
if [ "$CURRENT_BRANCH" != "main" ]; then
    echo "⚠️  工作樹目前在分支 ${CURRENT_BRANCH}（非 main），跳過 commit/push。" | tee -a "$LOG_FILE"
    echo "    報告與狀態檔已更新在工作目錄，回到 main 後的下一次執行會一併提交。" | tee -a "$LOG_FILE"
    echo "    解法：cd $SCRIPT_DIR && git checkout main" | tee -a "$LOG_FILE"
    handle_error "步驟4" "工作樹在 ${CURRENT_BRANCH}（非 main），未發布線上報告；請切回 main"
elif ! git add docs/index.html state/permit_tracking_report.html state/permit_tracking.csv state/upload_history_all.json state/permit_registry.json 2>/dev/null; then
    echo "ℹ️  沒有可提交的報告檔案，跳過推送" | tee -a "$LOG_FILE"
elif git diff --cached --quiet 2>/dev/null; then
    echo "ℹ️  無任何變更，跳過推送" | tee -a "$LOG_FILE"
else
    if git commit -m "$COMMIT_LABEL report update ($(date +%Y-%m-%d))" 2>&1 | tee -a "$LOG_FILE"; then
        if git push origin main 2>&1 | tee -a "$LOG_FILE"; then
            echo "✅ 已推送到 GitHub" | tee -a "$LOG_FILE"
            echo "🔗 線上報告: https://htmlpreview.github.io/?https://github.com/GeoThings/geoBingAn-pdf-sync-tool/blob/main/docs/index.html" | tee -a "$LOG_FILE"
        else
            handle_error "步驟4" "推送到 GitHub 失敗"
        fi
    else
        handle_error "步驟4" "Git commit 失敗"
    fi
fi

# 步驟 5: 產生 sync 週報 PDF 並上傳到 ClickUp（只週一執行）
# 週二-週日：跳過 PDF 步驟、避免 ClickUp 每天都有重複附件
# 週五另有 fridayreport launchd job 產 summary 週報 (--type summary)
echo "" | tee -a "$LOG_FILE"
if [ "$WEEKDAY" = "1" ] && [ $V2_SKIPPED -ne 0 ]; then
    # 週報的數字同樣來自 mapping／registry，而且會**自動上傳 ClickUp**。
    # 用沒更新的資料產一份「10/26–11/02」的週報送出去，比不送更糟
    # ——收到的人沒有辦法看出那份報告的資料其實停在關站前（#125 review P1）。
    echo "⏭️  步驟 5/5: 跳過 sync 週報 PDF（${V2_SKIP_REASON}）" | tee -a "$LOG_FILE"
    echo "   數字來源（mapping／registry）這輪沒更新，產出來會是標著本週日期的舊資料。" \
        | tee -a "$LOG_FILE"
    echo "   要恢復週報得先決定新的資料來源（見 ClickUp z956jf7zrd）。" | tee -a "$LOG_FILE"
elif [ "$WEEKDAY" = "1" ]; then
    echo "📄 步驟 5/5: 產生 sync 週報 PDF（週一例行）..." | tee -a "$LOG_FILE"
    echo "----------------------------------------" | tee -a "$LOG_FILE"
    # 本輪起點也要給這一支：它內部會再呼叫一次 save_snapshot()，沒有邊界的話
    # 會把前面那次記下來的 registry_fresh 覆寫成「不知道」（🔴 第二輪外部審查的
    # 第 5 項）。同樣只注入這一個命令，不全域 export——理由見快照那一行的註解。
    if SYNC_RUN_STARTED="${RUN_STARTED_ISO}" \
        python3 -m geobingan_sync.steps.generate_weekly_report --type sync --upload 2>&1 | tee -a "$LOG_FILE"; then
        echo "✅ 週報已上傳到 ClickUp" | tee -a "$LOG_FILE"
    else
        echo "⚠️  週報產生或上傳失敗（不影響同步結果）" | tee -a "$LOG_FILE"
    fi
else
    echo "ℹ️  步驟 5/5: 跳過 sync 週報 PDF（非週一、避免每日重複附件）" | tee -a "$LOG_FILE"
fi

# cleanup 會在 EXIT trap 中執行
