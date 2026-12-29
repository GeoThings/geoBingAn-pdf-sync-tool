#!/usr/bin/env python3
"""步驟 1.5：重新整理雲端硬碟 PDF 清單，並檢查月度監測趨勢。**不依賴 v2。**

用法：
  python3 -m geobingan_sync.steps.refresh_pdf_inventory            # 只掃描、不通知
  python3 -m geobingan_sync.steps.refresh_pdf_inventory --notify   # 趨勢異常時發通知

為什麼獨立成一步（2026-12-14，ClickUp z956jf7zrd）：

掃描與月度趨勢**原本都掛在 v2 的步驟底下**——掃描長在 `steps/upload_pdfs.py`
的 `main()` 裡（步驟 2），趨勢檢查長在 `steps/weekly_snapshot.py` 的 `main()`
裡（在 `refuse_if_v2_unusable('週報快照')` 這道閘門的後面）。於是：

  * 2026-10-02 加上 `.pause_upload` → 掃描停了，`state/pdf_inventory.json`
    凍結在 2026-10-01 12:09，整整 74 天。
  * 清單裡 2026-10、2026-11 都是 0 → 12/07 那輪發出「2026-11 監測報告下滑
    100%（0 份）」，而同一期間雲端硬碟每個平日都有 40 份以上新報告寫入。
  * 2026-12-14 token 過期之後，連 `weekly_snapshot` 都被閘門擋下，於是這項
    檢查連「錯的答案」都不再給——變成沒有人在看。

這兩件事量的都是**雲端硬碟裡有什麼**，一行 v2 都用不到：掃描只要 Google 服務
帳號憑證，趨勢只要那份清單。它們會跟著 v2 停，純粹是因為住錯地方。

所以這一步放在步驟 1（市府網站 → 雲端硬碟）之後、**v2 閘門之前**，而且不吃
`V2_SKIPPED`。v2 關站那天這一步不會有任何反應。

這一步的成敗怎麼被看見（2026-12-29 補，`pdf-sync/Z-1228-1`）：

三條出口（成功／掃描例外／`saved=False`）各寫一筆
`state/step_result_inventory.json`，**連續失敗次數由這裡累加**，健檢只讀不數。
在那之前它的失敗只存在於日誌裡：整輪不會轉紅（刻意的），執行摘要也沒有它的
欄位，唯一盯著它的健檢判準又是相對的（`last_scan` 比同步的 `last_run`）——
連假期間 `last_run` 不前進，落差就凍結。2026-12-24 的 Drive 逾時就是這樣過了
四輪健檢都還是綠燈的。
"""
import argparse
import sys

#: 原因字串會直接進健檢告警與執行摘要，所以不讓整段 traceback 或換行跑進去。
_REASON_MAX = 160


def _short_reason(text) -> str:
    one_line = ' '.join(str(text).split())
    if len(one_line) > _REASON_MAX:
        return one_line[:_REASON_MAX - 1] + '…'
    return one_line


def begin_round(base: str = None, now=None) -> dict:
    """進掃描之前**先把這一輪記成失敗**（寫前先記），跑完再用真正的結果覆寫。

    🔴 2026-12-29 第一輪外部審查（Codex）抓到的：原本只在 `scan_and_save()`
    回傳或拋例外之後才寫。可是看門狗（`lib/watchdog.sh`）是對整個行程樹發
    SIGTERM、寬限後 SIGKILL——**掃描卡死被殺掉時，那兩條出口一條都不會走**，
    計數就不會加。於是「連續 N 輪沒更新」這盞燈，對最該抓的那種卡死永遠不亮。

    寫前先記之後，行程在中間被殺掉，留下的就是這筆悲觀紀錄——而那正是事實：
    這一輪沒有更新清單。SIGKILL 也擋不掉，因為紀錄在被殺之前就落檔了。

    代價：掃描進行中，檔案裡的計數已經含這一輪（`pending: True`）。健檢 08:00
    與同步 10:00 不重疊，而且就算在掃描途中去看，「最近一輪還沒更新清單」本來
    就是真的，不是誤報。
    """
    return record_result(False, pending=True, bump_from_disk=True, base=base, now=now,
                         reason='這一輪還沒跑完（行程被終止或當掉就會停在這裡）')


def record_result(ok: bool, reason=None, count=None, fails=None, pending=False,
                  bump_from_disk=True, base: str = None, now=None) -> dict:
    """把這一步的成敗寫成資料；**連續失敗次數由產生端累加**，不讓消費端去數。

    `fails` 給收尾用：`begin_round()` 已經替這一輪加過一次，收尾時把它帶進來
    就不會再加第二次（失敗一輪只算一輪）。成功一律歸零，與 `fails` 無關。

    為什麼不讓健檢數（同 `step_results` 那層的理由）：消費端要數，就只能從
    日誌人話裡撈，而人話會改、漂掉不會有人知道。何況健檢一天只跑一次、同步
    一天可能跑不只一輪，「健檢看到幾次」本來就不等於「跑了幾輪」。

    **成功一次就歸零**：門檻取 2 的前提是一次性抖動不該留下痕跡；不歸零的話
    第一次失敗會永遠卡在計數裡，第二次抖動就誤報成「連續 2 輪」。

    前一輪的值用 `read_carryover` 讀（刻意不帶本輪邊界）——拿本輪邊界去濾跨輪
    計數，每輪都會從 0 開始，燈就永遠不會亮。讀不到前一份就從 0 起算。
    """
    from geobingan_sync import step_results
    prev = step_results.read_carryover(step_results.INVENTORY, base=base) or {}
    prev_fails = prev.get('consecutive_failures')
    if not isinstance(prev_fails, int) or isinstance(prev_fails, bool) or prev_fails < 0:
        prev_fails = 0

    if ok:
        fail_count = 0
    elif fails is not None:                     # 收尾：這一輪開頭已經加過了
        fail_count = fails
    elif bump_from_disk:
        fail_count = prev_fails + 1
    else:
        fail_count = prev_fails

    payload = {
        'ok': bool(ok),
        'pending': bool(pending) and not ok,
        'consecutive_failures': fail_count,
        'count': count,
        'reason': None if ok else _short_reason(reason or '原因未記錄'),
    }
    # 最近一次成功的時間要留著：失敗那幾輪才講得出「從哪天開始沒更新」。
    # 時間戳自己算一次，兩個欄位共用，免得為了補 last_success_at 再寫一次檔。
    from datetime import datetime as _dt
    stamp = now or _dt.now()
    payload['last_success_at'] = (stamp.isoformat() if ok
                                  else prev.get('last_success_at'))
    try:
        step_results.write(step_results.INVENTORY, payload, now=stamp, base=base)
    except Exception as e:                                          # noqa: BLE001
        # 寫不進去不該把掃描成功的那一輪變成當掉，但也不可以無聲：這一輪的
        # 計數沒更新，健檢的絕對判準就會停在原地。
        print(f"⚠️  步驟 1.5 的結果沒寫成資料（{type(e).__name__}: {e}）"
              f"——健檢的「雲端硬碟清單」這輪不會更新連續失敗次數")
    return payload


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='重新整理雲端硬碟 PDF 清單 + 月度趨勢檢查')
    parser.add_argument('--notify', action='store_true', help='月度趨勢異常時發送通知')
    parser.add_argument('--allow-empty-drive', action='append', metavar='DRIVE_ID',
                        default=[],
                        help='允許指名的硬碟掃到 0 筆（剛啟用、還沒有報告的城市）；'
                             '可重複。現有清單裡還有它的資料時不會放行。')
    args = parser.parse_args(argv)

    from geobingan_sync.drive_inventory import scan_and_save

    # 寫前先記：掃描卡死被看門狗殺掉時，這筆悲觀紀錄就是這一輪的結論。
    carried = begin_round().get('consecutive_failures')

    try:
        pdfs, saved = scan_and_save(allow_empty_drives=args.allow_empty_drive)
    except Exception as e:                                          # noqa: BLE001
        # 不吐 traceback、也不中止整輪：報告本身已經由步驟 1 進到雲端硬碟了。
        #
        # 🔴 2026-12-29 更正（`pdf-sync/Z-1228-1`）：這裡原本寫「持續失敗由健檢的
        # 『雲端硬碟清單』接手（它比對 last_scan 與同步的 last_run），所以這個缺口
        # 不是無聲的」——**在連假期間那句話是錯的**。那一項的判準是相對的，
        # `last_run` 不前進時落差就凍結；2026-12-24 的逾時實算到 12/25、12/26、
        # 12/28、12/29 四輪健檢全是 ok。程式碼裡宣稱「有人在盯」的註解，正是下一個
        # 人不再去查的原因。現在改成：成敗寫成資料（下面 record_result），健檢多一條
        # 不依賴 last_run 的絕對判準。
        fail = record_result(False, reason=f'{type(e).__name__}: {e}', fails=carried)
        print(f"❌ 雲端硬碟掃描失敗: {type(e).__name__}: {e}")
        print(f"   清單這輪沒有更新（連續 {fail.get('consecutive_failures')} 輪）；"
              f"健檢的「雲端硬碟清單」連 2 輪轉 ⚠️、連 3 輪轉 ❌。")
        return 1
    print(f"✅ 雲端硬碟 PDF 共 {len(pdfs)} 筆")
    if not saved:
        # 清單沒更新就不要拿它算趨勢：舊清單算出來的「下滑」就是 12/07 那則假警報。
        fail = record_result(False, count=len(pdfs), fails=carried,
                             reason='掃描完成但清單沒有存檔（存檔前的檢查沒過）')
        print(f"⚠️  清單這輪沒有更新，跳過月度趨勢檢查（未取得 ≠ 0）"
              f"；連續 {fail.get('consecutive_failures')} 輪")
        return 1
    record_result(True, count=len(pdfs))

    # 趨勢檢查的實作留在 weekly_snapshot（常數、分月邏輯、候選工地分析都在那裡），
    # 這裡只負責「在不受 v2 影響的地方呼叫它」。匯入不會觸發那支的 v2 閘門——
    # 閘門在它的 main() 裡，不在模組層。
    from geobingan_sync.steps.weekly_snapshot import check_monthly_activity_trend
    check_monthly_activity_trend(notify=args.notify)
    return 0


if __name__ == '__main__':
    sys.exit(main())
