#!/usr/bin/env python3
"""
記錄同步執行結果並發送通知

此腳本從環境變數讀取執行結果，避免 shell 變數注入問題。

環境變數：
- SYNC_STATUS: 執行狀態 (success/failure)
- SYNC_RUN_STARTED: 本輪開始時間（ISO 或 epoch）；用來判定結果檔是本輪的還是上一輪殘留
- SYNC_UPLOAD_SKIPPED: 上傳步驟被跳過的原因（例如 paused）；有值代表「確定沒上傳」
- SYNC_DURATION_SECONDS: 執行秒數
- SYNC_ERROR_MESSAGE: 錯誤訊息（失敗時）

數量不再由 shell grep 日誌反推（2026-09-30：三個計數器都靜默失準），改由各步驟
寫進 state/step_result_*.json。讀不到就是 None＝**未取得**，不是 0。

步驟 1.5（雲端硬碟清單）的結果也從同一個地方讀，印進執行摘要的「清單」那一行
（`pdf-sync/Z-1228-1`）——它刻意不拖垮整輪，所以在那之前摘要裡沒有它的位置。
"""

import os
import sys

# 確保可以 import 同目錄的模組
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from geobingan_sync.sync_status import SyncStatus
from geobingan_sync.notify import send_success, send_notification
from geobingan_sync.alert_state import AlertState
from datetime import datetime

SYNC_ALERT_KEY = '同步執行'


def read_counts(run_started: str = '', upload_skipped: str = '', base: str = None):
    """從各步驟寫出的結果檔取數量。拿不到回 None（未取得），**不回 0**。

    「沒量到」與「量到是 0」必須分得開。回 0 就是把量測失敗偽裝成正常結果，
    那正是舊版 grep 計數的毛病：119 次執行都報 0，沒人發現樣式早就不匹配。

    上傳步驟被跳過（例如 .pause_upload）時是**確定沒上傳**，回 0 才對——
    那是量到的 0，不是沒量到。
    """
    from geobingan_sync import step_results
    not_before = step_results.parse_run_started(run_started)
    if not_before is None:
        # 同一個 fail-open 也在讀取端：沒有本輪起點就無法判斷結果檔是不是本輪的，
        # 沿用等於把上一輪的數字報成今天的——照本模組自己的話，「錯的數字看起來
        # 像對的」比「未取得」更糟。所以一律回未取得。
        print('⚠️ 未取得本輪開始時間（SYNC_RUN_STARTED），無法確認結果檔屬於本輪，'
              '計數一律視為未取得')
        return None, None, None
    sync = step_results.read(step_results.SYNC, not_before=not_before, base=base)
    synced = sync.get('synced') if isinstance(sync, dict) else None

    if upload_skipped:
        return synced, 0, 0
    up = step_results.read(step_results.UPLOAD, not_before=not_before, base=base)
    if not isinstance(up, dict):
        return synced, None, None
    return synced, up.get('uploaded'), up.get('failed')


def read_inventory(run_started: str = '', base: str = None):
    """步驟 1.5 **這一輪**的結果；拿不到回 None（未取得）。

    這裡要帶本輪邊界，健檢那邊刻意不帶——同一個檔案、兩種讀法，兩種都對：

    - 摘要講的是「這一輪」，沿用上一輪那筆 ✅ 會把今天沒更新報成更新了。
    - 健檢要的是跨輪的連續失敗次數，拿本輪邊界去濾它，每輪都會從 0 重算
      （見 `step_results.read_carryover`）。

    用錯方向兩邊都不會爆，只會靜靜地給錯答案，所以這段話寫在這裡。
    """
    from geobingan_sync import step_results
    not_before = step_results.parse_run_started(run_started)
    if not_before is None:
        return None
    data = step_results.read(step_results.INVENTORY, not_before=not_before, base=base)
    return data if isinstance(data, dict) else None


def read_match(run_started: str = '', base: str = None):
    """步驟 2.5 **這一輪**的結果；拿不到回 None（未取得）。

    帶本輪邊界的理由與 `read_inventory` 一字不差：摘要講的是「這一輪」，沿用上一輪
    那筆 ✅ 會把今天沒更新報成更新了；健檢要的是跨輪的連續失敗次數，所以那邊刻意
    不帶邊界（見 `step_results.read_carryover`）。用錯方向兩邊都不會爆，只會靜靜地
    給錯答案。
    """
    from geobingan_sync import step_results
    not_before = step_results.parse_run_started(run_started)
    if not_before is None:
        return None
    data = step_results.read(step_results.MATCH, not_before=not_before, base=base)
    return data if isinstance(data, dict) else None


def error_message_for(status: str, error_message: str):
    """failure 與 partial 都要留下原因。

    原本只有 failure 會留，partial 的原因被丟掉——10/19 那輪「中斷後補跑」的
    說明是人工補寫進去的。v2（riskmap.today）關站後每輪都會是 partial，原因
    若不落檔，健檢就只能說「partial」卻講不出為什麼。
    """
    return error_message if status in ('failure', 'partial') else None


def main():
    # 從環境變數讀取（安全，不會有注入問題）
    status = os.environ.get('SYNC_STATUS', 'success')
    duration_seconds = int(os.environ.get('SYNC_DURATION_SECONDS', '0'))
    error_message = os.environ.get('SYNC_ERROR_MESSAGE', '')
    run_started = os.environ.get('SYNC_RUN_STARTED', '')
    synced_count, uploaded_count, failed_count = read_counts(
        run_started=run_started,
        upload_skipped=os.environ.get('SYNC_UPLOAD_SKIPPED', ''))
    inventory = read_inventory(run_started=run_started)
    match = read_match(run_started=run_started)

    # 記錄執行結果
    sync_status = SyncStatus()
    result = sync_status.end_run(
        status=status,
        synced_pdfs=synced_count,
        uploaded_pdfs=uploaded_count,
        failed_uploads=failed_count,
        error_message=error_message_for(status, error_message),
        duration_seconds=duration_seconds,
        inventory=inventory,
        match=match
    )

    # 發送通知
    duration_minutes = duration_seconds / 60.0
    if status == 'success':
        send_success(
            synced=synced_count,
            uploaded=uploaded_count,
            failed=failed_count,
            duration_minutes=duration_minutes
        )

    # 失敗/恢復經 AlertState：連日失敗不洗版、恢復時發一則 ✅（9/1 磁碟滿沒人知的補洞）
    notify_sync_outcome(status, error_message)

    return 0 if status == 'success' else 1


def notify_sync_outcome(status: str, error_message: str, alert_state=None, now=None, send=None):
    """同步失敗→ClickUp 並 @；持續失敗每 7 天提醒；恢復→✅。可注入依賴供測試。

    獨立 namespace='sync'（不與 health_check 共用狀態）；plan→send→commit，
    ClickUp 未送達就不落狀態、下輪重試。
    """
    alert_state = alert_state or AlertState(namespace='sync')
    now = now or datetime.now()
    # partial 是「步驟 1 成功、需要 v2 的步驟被跳過」這種**已知**狀態，不是失敗。
    # 走 warning 級：仍然進 ClickUp 與告警狀態（看得見、7 天提醒一次），但不 @人
    # 也不寄 email——needs_attention 只看 error 級。真正的失敗照舊走 error。
    if status == 'success':
        current = {}
    elif status == 'partial':
        current = {SYNC_ALERT_KEY: ('warning', error_message or '部分完成（需要 v2 的步驟被跳過）')}
    else:
        current = {SYNC_ALERT_KEY: ('error', error_message or '執行失敗')}
    if send is None:
        send = _clickup_send
    events, _delivered = alert_state.process(current, send=send, now=now)
    return events


def _clickup_send(title, body, needs_attention):
    """同步失敗與其恢復都算 error 級，一律寄 Email（唯一會推播到人）並以其為送達判準。"""
    from geobingan_sync.config import ALERT_EMAIL_TO, ALERT_SMTP_PASSWORD
    results = send_notification(title, body, use_clickup=True, mention=needs_attention,
                                use_email=needs_attention)
    got = dict(results or [])
    if needs_attention and ALERT_EMAIL_TO and ALERT_SMTP_PASSWORD:
        return bool(got.get('Email'))
    return bool(got.get('ClickUp'))


if __name__ == '__main__':
    sys.exit(main())
