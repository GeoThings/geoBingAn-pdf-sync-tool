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


def published_scan(path: str = None):
    """清單目前的「版本」——就是它自己的 `last_scan` 字串，讀不到回 None。

    用它當版本比對的依據，而不是比兩個檔案的寫入時間先後：牆鐘會因為校時、
    時區、不同行程而互相矛盾，而 `last_scan` 是**產生端自己寫的同一個值**，
    兩邊看到的是同一個事實。
    """
    import json
    from geobingan_sync import drive_inventory
    try:
        with open(path or drive_inventory.PDF_INVENTORY_FILE, encoding='utf-8') as f:
            return json.load(f).get('last_scan') or None
    except Exception:                                               # noqa: BLE001
        return None


def begin_round(base: str = None, now=None, inventory_path: str = None) -> dict:
    """進掃描之前**先把這一輪記成進行中**（寫前先記），跑完再用結果覆寫。

    🔴 2026-12-29 第一輪外部審查（Codex）抓到的：原本只在 `scan_and_save()`
    回傳或拋例外之後才寫。可是看門狗（`lib/watchdog.sh`）是對整個行程樹發
    SIGTERM、寬限後 SIGKILL——**掃描卡死被殺掉時，那兩條出口一條都不會走**，
    計數就不會加。於是「連續 N 輪沒更新」這盞燈，對最該抓的那種卡死永遠不亮。

    🔴 第二輪審查又抓到：進行中那一輪**不可以當場就算成失敗**。原本開頭就加一，
    於是已經失敗 2 輪時，第三輪才剛開始掃描、健檢就報「連續 3 輪」——那輪隨後
    成功也來不及，假告警已經寄出去了。現在開頭只記「進行中」（`pending`），
    計數不動；**那一輪算不算失敗，由下一輪開頭回頭認定**（上一筆還掛著
    `pending` ＝它沒跑完 ＝ 那輪沒更新清單）。代價是被殺掉的那一輪晚一輪才
    計入，仍遠好過永遠不計。
    """
    prev = _previous(base)
    scan = published_scan(inventory_path)
    fails = _concluded_failures(prev, scan)
    return _write(ok=False, pending=True, fails=fails, scan=scan, base=base, now=now,
                  reason='這一輪還沒跑完（行程被終止或當掉就會停在這裡）')


def _previous(base: str = None) -> dict:
    from geobingan_sync import step_results
    prev = step_results.read_carryover(step_results.INVENTORY, base=base)
    return prev if isinstance(prev, dict) else {}


def _concluded_failures(prev: dict, scan) -> int:
    """到目前為止，**已經有結論**的連續失敗輪數。

    規則只有一條：計數數的是「`last_scan` 沒有前進的輪次」。所以——

    * 上一筆還掛著 `pending`＝那一輪沒跑完＝它也沒更新清單，要算進去；
    * 但只要清單的版本和上一筆記下的**不一樣**，就代表中間有人成功發布過，
      連續就斷了，一律歸零。

    🔴 第二輪審查的第 1 項就是少了後面這半：成功寫了清單卻沒來得及收尾時，
    下一輪會從舊計數繼續加，於是「實際只失敗 1 輪」被報成「連續 4 輪」。
    版本比對讓計數自己癒合——不管中間掉了幾筆帳，清單一動就重來。
    """
    fails = prev.get('consecutive_failures')
    if not isinstance(fails, int) or isinstance(fails, bool) or fails < 0:
        fails = 0
    if prev.get('pending'):
        fails += 1
    if prev and prev.get('inventory_scan') != scan:
        return 0                      # 中間有成功發布過，連續斷掉
    return fails


def _write(ok: bool, reason=None, count=None, fails: int = 0, pending: bool = False,
           scan=None, base: str = None, now=None) -> dict:
    from datetime import datetime as _dt
    from geobingan_sync import step_results
    stamp = now or _dt.now()
    payload = {
        'ok': bool(ok),
        'pending': bool(pending) and not ok,
        'consecutive_failures': fails,
        'inventory_scan': scan,
        'count': count,
        'reason': None if ok else _short_reason(reason or '原因未記錄'),
    }
    try:
        step_results.write(step_results.INVENTORY, payload, now=stamp, base=base)
    except Exception as e:                                          # noqa: BLE001
        # 寫不進去不該把掃描成功的那一輪變成當掉，但也不可以無聲：這一輪的
        # 計數沒更新，健檢的絕對判準就會停在原地。
        print(f"⚠️  步驟 1.5 的結果沒寫成資料（{type(e).__name__}: {e}）"
              f"——健檢的「雲端硬碟清單」這輪不會更新連續失敗次數")
    return payload


def record_result(ok: bool, reason=None, count=None, began_with: int = None,
                  base: str = None, now=None, inventory_path: str = None) -> dict:
    """收尾：把這一輪的結論寫下來。**判準是「清單這一輪有沒有前進」。**

    不是看 `ok`，而是看 `last_scan` 跟這一輪開頭讀到的是不是同一個值——
    那正是這盞燈要量的東西。掃描丟例外但清單其實已經寫出去了的情況下，
    這一輪不算失敗；反過來，回傳成功卻沒有新版本也不會被算成成功。

    `began_with` 是 `begin_round()` 當下算出的已結論失敗輪數；沒給就當場重算
    （直接呼叫這支的測試、或未來新增的呼叫點都還是對的）。
    """
    scan = published_scan(inventory_path)
    if began_with is None:
        began_with = _concluded_failures(_previous(base), scan)
    # 「這一輪有沒有更新清單」＝版本變了，或這一步自己說成功了。
    # 兩個條件都成立才算失敗，是刻意偏寬：這是安全網的計數，門檻又只有 2，
    # 寧可晚一輪亮，也不要把成功的輪次算成失敗而誤報。
    published = scan is not None and scan != _previous(base).get('inventory_scan')
    fails = 0 if (published or ok) else began_with + 1
    return _write(ok=ok, reason=reason, count=count, fails=fails, scan=scan,
                  base=base, now=now)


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
