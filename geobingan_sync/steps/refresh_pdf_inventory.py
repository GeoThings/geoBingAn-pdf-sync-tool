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


#: 「讀不到清單版本」要和「清單確實沒有版本」分開。壓成同一個 None 的話，
#: 一次暫時性讀檔失敗就會被當成「版本變了＝中間成功發布過」而把連續次數洗掉
#: （2026-12-29 第三輪外部審查實測重現：收尾連丟 3 次、下一輪開頭歸零，
#: 這種讀檔故障若反覆發生，絕對判準可以永遠到不了門檻而清單從未更新）。
UNKNOWN_SCAN = object()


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


def _round_is_over(prev: dict) -> bool:
    """上一筆 `pending` 的那一輪，真的已經結束了嗎？

    🔴 2026-12-29 第三輪外部審查：原本「看到 pending 就當它失敗」。可是排程那
    一輪還在掃、有人又手動跑一次 CLI 的時候，後者會把**還在工作中**的前者判成
    失敗——已失敗 2 輪時這會直接寫成 3，健檢報出假的 error。
    「看到 pending」只有在**確定那個行程已經終止**時才能推出失敗，所以紀錄裡
    帶著寫它的 PID，這裡去問一下它還在不在。

    PID 不在紀錄裡（舊版寫的）就只能沿用舊行為——當它已經結束。重開機後 PID
    被別的程式重用時會誤判成「還在跑」而少算一輪，那是安全的方向（寧可晚亮）。

    🔴 2026-12-29 第四輪外部審查：`os.kill(pid, 0)` 成功**不代表那個行程還活著**
    ——已經退出、但父行程還沒 `wait()` 回收的 zombie 也會成功（以真實子行程重現）。
    掃描逾時死掉卻還沒被回收時，下一輪會以為它還在掃，不計前一輪的失敗，然後用
    自己的 PID 蓋掉唯一那筆 pending——前一輪之後就算被回收也補不回來了。所以這裡
    還要再問一次行程狀態，`Z` 就是已經結束。
    """
    import os
    pid = prev.get('pid')
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True
    if pid == os.getpid():
        return False                  # 就是自己這一輪，當然還沒結束
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True                   # 行程不在了＝那一輪沒跑完就死了
    except PermissionError:
        return False                  # 還在，只是不是我們能訊號的
    except OSError:
        return True
    return _is_zombie(pid)


def _is_zombie(pid: int) -> bool:
    """那個 PID 是不是已經退出、只是還沒被父行程回收（zombie）。

    macOS 沒有 /proc，所以問 `ps`。問不出來就回 False（當它還活著）——那是
    安全的方向：寧可晚一輪認定，也不要把還在掃描的輪次判成失敗。
    """
    import os
    import subprocess
    try:
        out = subprocess.run(['ps', '-o', 'state=', '-p', str(pid)],
                             capture_output=True, text=True, timeout=5)
    except Exception:                                               # noqa: BLE001
        return False
    state = (out.stdout or '').strip()
    if out.returncode != 0 or not state:
        # 🔴 第五輪外部審查：原本「沒有 stdout 就當它結束了」。可是本機實測
        # `ps -o state= -p <不存在的 PID>` 正是 rc=1 ＋ 空輸出，而 ps 因權限或
        # 不支援參數而失敗時**長得一模一樣**——於是查詢失敗會把還在掃描的那一輪
        # 算成失敗（注入 rc=1、stderr='operation not permitted' 已重現）。
        # 用再問一次 kill 來分辨：行程真的不在了才算結束，問不出來就保守地
        # 當它還在跑（和這支 docstring 講的一致）。
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True               # 它真的在這兩步之間消失了
        except OSError:
            pass
        return False
    # 本機實測：活著是 rc=0 ＋ 'S'，zombie 是 rc=0 ＋ 'Z'，回收後是 rc=1 ＋ 空。
    return state[0].upper() == 'Z'


def begin_round(base: str = None, now=None, inventory_path: str = None) -> dict:
    """進掃描之前**先把這一輪記成進行中**（寫前先記），跑完再用結果覆寫。

    🔴 第一輪外部審查：原本只在 `scan_and_save()` 回傳或拋例外之後才寫。可是
    看門狗（`lib/watchdog.sh`）是對整個行程樹發 SIGTERM、寬限後 SIGKILL——
    **掃描卡死被殺掉時那兩條出口一條都不會走**，計數就不會加。於是「連續 N 輪
    沒更新」這盞燈，對最該抓的那種卡死永遠不亮。

    🔴 第二輪外部審查：進行中那一輪**不可以當場就算成失敗**。原本開頭就加一，
    於是已失敗 2 輪時，第三輪才剛開始掃描、健檢就報「連續 3 輪」——那輪隨後
    成功也來不及，假告警已經寄出去了。現在開頭只記 `pending`、計數不動，那一輪
    算不算失敗由下一輪開頭回頭認定。

    🔴 第三輪外部審查：回頭認定之前要先確定上一輪**真的結束了**（見
    `_round_is_over`），否則手動重跑會把還在掃描的那一輪判成失敗。
    """
    import os
    prev = _previous(base)
    scan = published_scan(inventory_path)
    fails = _concluded_failures(prev, scan)
    # 讀不到版本時沿用前一筆記的，不可以寫成 None：下一輪會把 None 讀成
    # 「沒有版本」而誤判成版本變動，連續次數就被洗掉了（同第三輪審查第 1 項，
    # 這裡是同一個坑的另一半，是本檔新測試自己抓出來的）。
    value, known = _resolve_scan(scan, prev)
    return _write(ok=False, pending=True, fails=fails, base=base, now=now,
                  scan=value, scan_known=known, pid=os.getpid(),
                  reason='這一輪還沒跑完（行程被終止或當掉就會停在這裡）')


def _resolve_scan(scan, prev: dict):
    """把這一輪讀到的版本和前一筆記的合併成 `(要存的值, 是不是確定的)`。

    🔴 第五輪外部審查：`inventory_scan: null` 原本同時代表「確認沒有版本」和
    「問不出來」。觸發序列：升級後還沒有結果檔、既有清單 S 剛好讀不到版本 →
    連失敗兩輪 → 存成 `inventory_scan: null, consecutive_failures: 2` → 清單
    恢復可讀、**仍然是 S** → 下一輪因為 `None != S` 而歸零（實測 2 → 0）。
    期間根本沒有發布新版本。所以「確不確定」要自己佔一個欄位。
    """
    if scan is not UNKNOWN_SCAN:
        return scan, True                      # 讀到了，或確認不存在
    return prev.get('inventory_scan'), bool(prev.get('scan_known', True)) \
        and 'inventory_scan' in prev


def _previous(base: str = None) -> dict:
    from geobingan_sync import step_results
    prev = step_results.read_carryover(step_results.INVENTORY, base=base)
    return prev if isinstance(prev, dict) else {}


def _concluded_failures(prev: dict, scan) -> int:
    """到目前為止，**已經有結論**的連續失敗輪數。

    計數數的是「確認沒有發布新版本的輪次」。所以——

    * 上一筆還掛著 `pending`、而且那個行程已經結束＝那一輪沒跑完＝它也沒更新
      清單，要算進去（還在跑的不算，見 `_round_is_over`）；
    * 只有在**兩邊的版本都確定、而且不一樣**時才歸零——那代表中間有人成功
      發布過，連續斷了。讀不出版本（`UNKNOWN_SCAN`）時不歸零：那是「不知道」，
      不是「變了」。

    🔴 第二輪審查的第 1 項是少了歸零這半（成功寫了清單卻沒來得及收尾，下一輪
    從舊計數繼續加，「實際只失敗 1 輪」被報成「連續 4 輪」）；🔴 第三輪審查的
    第 1 項則是歸零條件太寬（讀檔失敗被當成版本變動，把真的連續失敗洗掉）。
    """
    fails = prev.get('consecutive_failures')
    if not isinstance(fails, int) or isinstance(fails, bool) or fails < 0:
        fails = 0
    if prev and scan is not UNKNOWN_SCAN and not prev.get('scan_known', True):
        # 🔴 第七輪外部審查：從「沒有基準」變成「讀得到版本」的那一刻，之前累積的
        # 那段**無法確認連續性**，不可以直接綁到這個版本上。被終止的那一輪也許
        # 其實已經發布成功了（無從得知），沿用舊帳就會對著一份剛更新的清單告警。
        # 丟掉那段的代價是零：版本問不出來的期間健檢本來就在報「清單不可用」，
        # 而且計數會從這一輪重新累積。
        return 0
    if prev.get('pending') and _round_is_over(prev):
        fails += 1
    if (prev and scan is not UNKNOWN_SCAN and prev.get('scan_known', True)
            and prev.get('inventory_scan') != scan):
        return 0                      # 兩邊都確定且不同＝中間成功發布過，連續斷掉
    return fails


def _write(ok: bool, reason=None, count=None, fails: int = 0, pending: bool = False,
           scan=None, scan_known: bool = True, pid: int = None,
           base: str = None, now=None) -> dict:
    from datetime import datetime as _dt
    from geobingan_sync import step_results
    stamp = now or _dt.now()
    payload = {
        'ok': bool(ok),
        'pending': bool(pending) and not ok,
        'consecutive_failures': fails,
        # UNKNOWN_SCAN 不落檔（它不是一個版本）：寫 None 會讓下一輪把它讀成
        # 「沒有版本」而誤判成版本變動，正是第三輪審查那條。呼叫端負責在讀不到
        # 時沿用開頭那次讀到的值，並用 scan_known 標明那個值確不確定。
        'inventory_scan': None if scan is UNKNOWN_SCAN else scan,
        'scan_known': bool(scan_known) and scan is not UNKNOWN_SCAN,
        'pid': pid,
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

    四條分支，刻意分開（🔴 第三輪審查的第 4 項：原本 `ok=True` 會無條件歸零，
    等於計數實際數的是「版本沒變**而且**呼叫端沒說成功」，和講好的定義不符；
    🔴 第八輪審查指出這段還寫著「三種結果」，漏列第七輪新增的第二條）：

    * 確認發布了新版本（兩邊版本都確定且不同） → 歸零
    * **還沒有基準**、但這一步說 save 成功了而且現在讀得到版本 → 歸零
      （`ok` 的意思就是這一輪的 save 成功了，此刻讀到的版本就是它寫的。
      已沿著 `scan_and_save()` → `save_pdf_inventory()` 確認過：只有原子替換
      清單成功才回 `True`，掃描例外、檢查拒寫、存檔失敗都走 `False`。）
    * 自稱成功、但版本沒動或讀不到 → 維持原值（不加也不歸零）
    * 其餘                       → 加一

    `began_with` 是 `begin_round()` 當下算出的已結論失敗輪數。沒給就當場重算，
    而且**不會把自己這一輪的 pending 再算一次**——靠紀錄裡的 PID 認得出那是
    自己寫的（🔴 第三輪審查的第 3 項：原本重算會多加一輪）。
    """
    prev = _previous(base)
    began_scan = prev.get('inventory_scan')
    began_known = bool(prev.get('scan_known', True))
    scan = published_scan(inventory_path)
    if began_with is None:
        began_with = _concluded_failures(prev, scan)

    confirmed = scan is not UNKNOWN_SCAN and began_known and scan != began_scan
    # 🔴 第七輪外部審查：沒有基準可比的時候，原本連「這一步自己說存成功了、而且
    # 現在讀得到版本」都不歸零——於是一個**真的發布了新版本**的輪次會被寫成
    # 「連續 2 輪沒更新」，健檢對著一份剛更新的清單報假告警。`ok` 的意思就是這一輪
    # 的 save 成功了，所以此刻讀到的版本就是它寫的，採信它。
    unverifiable_success = ok and scan is not UNKNOWN_SCAN and not began_known
    if confirmed or unverifiable_success:
        fails = 0
    elif ok:
        fails = began_with            # 自稱成功卻沒有確認到新版本：不加也不歸零
    else:
        fails = began_with + 1
    value, known = _resolve_scan(scan, prev)
    return _write(ok=ok, reason=reason, count=count, fails=fails,
                  scan=value, scan_known=known, base=base, now=now)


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
