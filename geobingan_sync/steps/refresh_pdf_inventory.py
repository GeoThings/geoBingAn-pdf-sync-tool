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
"""
import argparse
import sys


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='重新整理雲端硬碟 PDF 清單 + 月度趨勢檢查')
    parser.add_argument('--notify', action='store_true', help='月度趨勢異常時發送通知')
    parser.add_argument('--allow-empty-drive', action='append', metavar='DRIVE_ID',
                        default=[],
                        help='允許指名的硬碟掃到 0 筆（剛啟用、還沒有報告的城市）；'
                             '可重複。現有清單裡還有它的資料時不會放行。')
    args = parser.parse_args(argv)

    from geobingan_sync.drive_inventory import scan_and_save

    try:
        pdfs, saved = scan_and_save(allow_empty_drives=args.allow_empty_drive)
    except Exception as e:                                          # noqa: BLE001
        # 不吐 traceback、也不中止整輪：報告本身已經由步驟 1 進到雲端硬碟了。
        # 持續失敗由健檢的「雲端硬碟清單」接手（它比對 last_scan 與同步的
        # last_run），所以這個缺口不是無聲的。
        print(f"❌ 雲端硬碟掃描失敗: {type(e).__name__}: {e}")
        print("   清單這輪沒有更新；連續幾輪都這樣，健檢的「雲端硬碟清單」會亮。")
        return 1
    print(f"✅ 雲端硬碟 PDF 共 {len(pdfs)} 筆")
    if not saved:
        # 清單沒更新就不要拿它算趨勢：舊清單算出來的「下滑」就是 12/07 那則假警報。
        print("⚠️  清單這輪沒有更新，跳過月度趨勢檢查（未取得 ≠ 0）")
        return 1

    # 趨勢檢查的實作留在 weekly_snapshot（常數、分月邏輯、候選工地分析都在那裡），
    # 這裡只負責「在不受 v2 影響的地方呼叫它」。匯入不會觸發那支的 v2 閘門——
    # 閘門在它的 main() 裡，不在模組層。
    from geobingan_sync.steps.weekly_snapshot import check_monthly_activity_trend
    check_monthly_activity_trend(notify=args.notify)
    return 0


if __name__ == '__main__':
    sys.exit(main())
