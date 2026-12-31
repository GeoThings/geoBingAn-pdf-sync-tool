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

from geobingan_sync import step_results, step_round

#: 原因字串會直接進健檢告警與執行摘要，所以不讓整段 traceback 或換行跑進去。
_REASON_MAX = 160


def _short_reason(text) -> str:
    return step_round.short_reason(text, _REASON_MAX)


#: 「讀不到清單版本」要和「清單確實沒有版本」分開。壓成同一個 None 的話，
#: 一次暫時性讀檔失敗就會被當成「版本變了＝中間成功發布過」而把連續次數洗掉
#: （2026-12-29 第三輪外部審查實測重現：收尾連丟 3 次、下一輪開頭歸零，
#: 這種讀檔故障若反覆發生，絕對判準可以永遠到不了門檻而清單從未更新）。
UNKNOWN_SCAN = step_round.UNKNOWN_VERSION


def published_scan(path: str = None):
    """清單目前的「版本」——它自己的 `last_scan` 字串。

    回傳三種值，**三種必須分得開**：
      * 字串      ＝ 目前發布中的版本
      * `None`    ＝ 確認不存在（`FileNotFoundError`，還沒有任何版本）
      * `UNKNOWN_SCAN` ＝ 問不出版本（壞掉、權限、半寫入、`last_scan` 缺值／
        `null`／空字串／不是字串，以及任何其他存取失敗）

    🔴 第五輪外部審查：原本先用 `os.path.exists()` 分流，可是 `exists()` 遇到
    `stat` 的 `PermissionError`／部分 I/O 錯誤也回 `False`——那會被當成「確認
    不存在」而走進歸零那條（實測注入 `stat → PermissionError`，既有版本 S 的
    失敗計數 2 當場被歸零）。改成直接開檔，**只有確認不存在的例外才是 `None`**，
    順便也消掉 exists→open 之間的 TOCTOU。

    🔴 2026-12-29 第四輪外部審查：原本寫 `.get('last_scan') or None`，於是
    `{}`、`last_scan: null`、空字串全被壓成 `None`——那違反這裡自己的三態設計。
    實測序列：原版本 S 已失敗 2 輪 → 清單暫時變成 `{}` → 本輪掃描失敗 → 清單
    恢復成 S → 再失敗一次，兩次收尾的計數都是 1（期間根本沒有發布過新版本，
    應該要累計）。非字串值也不可以直接當版本用。

    用版本比對而不是比兩個檔案的寫入時間先後：牆鐘會因校時、時區、不同行程而
    互相矛盾，而 `last_scan` 是**產生端寫的同一個值**，兩邊看到的是同一個事實。
    """
    import json
    from geobingan_sync import drive_inventory
    target = path or drive_inventory.PDF_INVENTORY_FILE
    try:
        with open(target, encoding='utf-8') as f:
            data = json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return None                   # 確認不存在
    except Exception:                                               # noqa: BLE001
        return UNKNOWN_SCAN           # 其餘存取失敗一律是「問不出來」
    scan = data.get('last_scan') if isinstance(data, dict) else None
    return scan if isinstance(scan, str) and scan.strip() else UNKNOWN_SCAN


#: 這一步的輪次帳本。pending 回頭認定、版本確定才歸零這些規則全部住在
#: `geobingan_sync.step_round`，步驟 2.5 用的是**同一份**——那七輪外部審查打出來
#: 的規則複製第二份就一定會漂開，而且漂掉不會有人知道（Q-226，2026-12-31）。
#:
#: 欄位名維持 `inventory_scan`／`scan_known`：結果檔已經在正式環境裡（2026-12-31
#: 10:07 首次產生），改名等於讓新版讀不到舊帳、連續次數在升級那一刻悄悄歸零。
_LEDGER = step_round.RoundLedger(
    step=step_results.INVENTORY,
    version_field='inventory_scan', known_field='scan_known',
    read_version=published_scan,
    label='步驟 1.5', lamp='雲端硬碟清單', reason_max=_REASON_MAX)


#: 既有測試直接呼叫這兩個名字，而且打的是 `subprocess.run`／`os.kill` 本身，
#: 所以指過去之後它們驗的仍是真行為（見 tests/test_inventory_step_result.py）。
_round_is_over = step_round.round_is_over
_is_zombie = step_round.is_zombie


def _previous(base: str = None) -> dict:
    return _LEDGER.previous(base)


def _resolve_scan(scan, prev: dict):
    return _LEDGER.resolve_version(scan, prev)


def _concluded_failures(prev: dict, scan) -> int:
    return _LEDGER.concluded_failures(prev, scan)


def _write(ok: bool, reason=None, count=None, fails: int = 0, pending: bool = False,
           scan=None, scan_known: bool = True, pid: int = None,
           base: str = None, now=None) -> dict:
    return _LEDGER.write(ok=ok, reason=reason, fails=fails, pending=pending,
                           version=scan, version_known=scan_known, pid=pid,
                           extra={'count': count}, base=base, now=now)


def begin_round(base: str = None, now=None, inventory_path: str = None) -> dict:
    """進掃描之前**先把這一輪記成進行中**（寫前先記）；規則見 `step_round.RoundLedger.begin`。"""
    return _LEDGER.begin(base=base, now=now, version_source=inventory_path,
                           extra={'count': None},
                           reason='這一輪還沒跑完（行程被終止或當掉就會停在這裡）')


def record_result(ok: bool, reason=None, count=None, began_with: int = None,
                  base: str = None, now=None, inventory_path: str = None) -> dict:
    """收尾：把這一輪的結論寫下來；四條分支見 `step_round.RoundLedger.conclude`。

    這裡的「版本」是清單自己的 `last_scan`（`published_scan`），所以 `ok` 的意思
    是這一輪的 save 成功了——已沿著 `scan_and_save()` → `save_pdf_inventory()`
    確認過：只有原子替換清單成功才回 `True`。
    """
    return _LEDGER.conclude(ok=ok, reason=reason, began_with=began_with,
                              extra={'count': count}, base=base, now=now,
                              version_source=inventory_path)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='重新整理雲端硬碟 PDF 清單 + 月度趨勢檢查')
    parser.add_argument('--notify', action='store_true', help='月度趨勢異常時發送通知')
    parser.add_argument('--allow-empty-drive', action='append', metavar='DRIVE_ID',
                        default=[],
                        help='允許指名的硬碟掃到 0 筆（剛啟用、還沒有報告的城市）；'
                             '可重複。現有清單裡還有它的資料時不會放行。')
    args = parser.parse_args(argv)

    from geobingan_sync.drive_inventory import scan_and_save

    # 寫前先記：掃描卡死被看門狗殺掉時，這筆 pending 紀錄會讓下一輪開頭把這輪算進去。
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
        fail = record_result(False, reason=f'{type(e).__name__}: {e}', began_with=carried)
        print(f"❌ 雲端硬碟掃描失敗: {type(e).__name__}: {e}")
        print(f"   清單這輪沒有更新（連續 {fail.get('consecutive_failures')} 輪）；"
              f"健檢的「雲端硬碟清單」連 2 輪轉 ⚠️、連 3 輪轉 ❌。")
        return 1
    print(f"✅ 雲端硬碟 PDF 共 {len(pdfs)} 筆")
    if not saved:
        # 清單沒更新就不要拿它算趨勢：舊清單算出來的「下滑」就是 12/07 那則假警報。
        fail = record_result(False, count=len(pdfs), began_with=carried,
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
