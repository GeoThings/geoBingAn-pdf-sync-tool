#!/usr/bin/env python3
"""
週報快照管理

每次同步完成後儲存快照，供週報趨勢分析使用。
也負責偵測新建案並發送通知。

用法：
  python3 -m geobingan_sync.steps.weekly_snapshot              # 儲存快照 + 偵測新建案
  python3 -m geobingan_sync.steps.weekly_snapshot --notify      # 有新建案時發送通知
  python3 -m geobingan_sync.steps.weekly_snapshot --diff        # 顯示與上次快照的差異
"""

import json
import os
import sys
import argparse

from geobingan_sync.v2_guard import cli_exit_code, refuse_if_v2_unusable
from datetime import datetime
from pathlib import Path

SNAPSHOT_DIR = './state/weekly_snapshots'
STATE_DIR = './state'
DRIVE_CACHE_FILE = './state/uploaded_to_geobingan_7days.json'  # legacy fallback
# 路徑向產生端要，不在這裡抄一份（#126：同一個值抄好幾份，之後各自漂走）。
from geobingan_sync.drive_inventory import PDF_INVENTORY_FILE  # noqa: E402


def _load_pdf_inventory() -> list:
    """讀取全 Drive PDF 清單：優先新版 inventory，fallback legacy state cache。"""
    if os.path.exists(PDF_INVENTORY_FILE):
        try:
            with open(PDF_INVENTORY_FILE, 'r', encoding='utf-8') as f:
                payload = json.load(f)
            # 不可用就回空，不要把壞掉的內容餵進分月函式（它會直接炸掉），
            # 也不要靜靜濾掉壞的那幾筆——那會變成「少算幾份」的假下滑。
            # 亮燈是健檢「雲端硬碟清單」那一項的事，這裡只負責不製造假數字。
            from geobingan_sync.drive_inventory import inventory_problem
            problem = inventory_problem(payload)
            if problem:
                print(f"⚠️  PDF 清單不可用（{problem}）——這一輪不算月度趨勢")
                return []
            return payload['pdfs']
        except (json.JSONDecodeError, IOError):
            pass
    # legacy 旁路同樣要驗（理由見 analyze_decline.load_pdfs）：壞掉的內容餵進
    # 分月函式會炸，而缺欄位的內容會被每個月都算成 0 → 假的下滑。
    if os.path.exists(DRIVE_CACHE_FILE):
        try:
            with open(DRIVE_CACHE_FILE, 'r', encoding='utf-8') as f:
                legacy = json.load(f)
            from geobingan_sync.drive_inventory import inventory_problem
            # legacy 檔本身可能是 `[]`／`null`／`{"cache": [1]}`——驗證**之前**就 .get()
            # 會丟 AttributeError（2026-12-14 第四輪外部審查，minor）。
            cache = legacy.get('cache') if isinstance(legacy, dict) else None
            cached = {'pdfs': cache.get('pdfs') if isinstance(cache, dict) else None}
            problem = inventory_problem(cached)
            if problem:
                print(f"⚠️  legacy 快取不可用（{problem}）——這一輪不算月度趨勢")
                return []
            return cached['pdfs']
        except (json.JSONDecodeError, IOError):
            pass
    return []
MONTHLY_ALERT_STATE = './state/monthly_activity_alert.json'

# 月度活動告警門檻：當月報告數 < 前 3 月平均 × 此倍率 → 警告
MONTHLY_DROP_THRESHOLD = 0.3
# 前 3 月平均低於此值就不警告（樣本太小）
MONTHLY_MIN_BASELINE = 10


def _registry_fresh_this_round():
    """這一輪的步驟 2.5 有沒有真的重建 registry。回 True／False／None（不知道）。

    為什麼快照要記這件事（Q-226）：快照裡的 `named_permits`、`api_matched`、
    `alerts_confirmed` 三個數字**全部來自 registry**（步驟 2.5 寫的），其餘
    `total_permits`／`total_pdfs`／`total_ai` 來自 `permit_system_mapping.json`。

    🔴 第三輪外部審查的第 9 項（既有問題，刻意不在這支處理）：mapping 是**步驟
    3** 寫的，而快照跑在步驟 3 之前（`run_weekly_sync.sh:383` vs `:406`），所以
    那三個數字其實慢一輪——這支 PR 只負責讓 registry 那一側說實話，mapping 那一側
    的新鮮度要另外追（已登記成待辦）。`alerts_confirmed` 同時吃兩邊（registry 的
    `live_alerts` ＋ mapping 的 `system_count`），所以它歸在 registry 這一側。
    2026-12-31 10:00 那輪步驟 2.5 失敗、registry 停在 12/29，於是趨勢那段印出
    「名稱覆蓋：→ 不變」「監測警戒：→ 不變」——那個「不變」是**資料沒更新**造成
    的，不是現實沒變。讀的人會當成一切正常，那比不印還糟。

    回四種值，**「不知道」不可以沿用原本的印法**（🔴 第一輪外部審查，Q-226：
    原本 `None` 走一般箭頭，於是「有本輪起點、但步驟 2.5 連結果都沒寫下來」
    ——例如模組匯入就失敗、根本沒進 `begin_round()`——照樣會印出「名稱覆蓋：
    → 不變」，正是這支 PR 在修的那個假安心。更糟的是我原本還寫了一筆測試去
    保護那個印法）：

      * `True`         ＝ 這一輪重建過
      * `False`        ＝ 這一輪步驟 2.5 回報失敗
      * `'unwritten'`  ＝ 有本輪起點，但這一輪沒有結果可讀（異常）
      * `None`         ＝ 沒有本輪起點（直接跑 CLI），無從判斷
    """
    from geobingan_sync import step_results
    not_before = step_results.parse_run_started(
        os.environ.get('SYNC_RUN_STARTED', ''))
    if not_before is None:
        return None                   # 沒有本輪起點
    data = step_results.read(step_results.MATCH, not_before=not_before)
    if not isinstance(data, dict):
        return 'unwritten'            # 有起點卻沒有結果：那本身就不正常
    # 🔴 第三輪外部審查的第 2 項：讀帳本**記下來的判定**，不要自己從 `ok` 再推
    # 一次。只看 `ok` 的話，一次「自稱成功、但確認不到重新發布」的輪次會讓帳本
    # 維持連續失敗、快照卻說這輪是新的——兩個出口互相矛盾。
    # （`step_result_match.json` 是這支 PR 才有的檔，沒有舊版相容問題。）
    if not data.get('republished'):
        return False
    # 發布過了——但**現在這份 registry 還是它發布的那一版嗎**？步驟 2.5 收尾之後、
    # 快照跑之前被還原或被別的工具改掉，`republished` 仍然是 True，而這份快照量
    # 到的已經不是它認證的那份資料了（🔴 第五輪外部審查的第 3 項）。
    now_v, was = _registry_version(), data.get('registry_version')
    if not isinstance(now_v, str) or not isinstance(was, str) or now_v != was:
        return 'superseded'
    return True


def _registry_version():
    """目前的發布收據身分（只用來標記這份快照量的是哪一版）。"""
    from geobingan_sync import permit_registry
    v = permit_registry.version()
    return v if isinstance(v, str) else None


def save_snapshot():
    """儲存本週快照"""
    with open(f'{STATE_DIR}/permit_system_mapping.json', 'r', encoding='utf-8') as f:
        mapping = json.load(f)
    with open(f'{STATE_DIR}/permit_registry.json', 'r', encoding='utf-8') as f:
        registry = json.load(f)

    # 彙整統計
    statuses = {}
    for d in mapping.values():
        s = d.get('status', '')
        statuses[s] = statuses.get(s, 0) + 1

    alerts_confirmed = 0
    for p, info in registry.items():
        la = info.get('live_alerts', {})
        if la and la.get('total', 0) > 0 and mapping.get(p, {}).get('system_count', 0) > 0:
            alerts_confirmed += 1

    snapshot = {
        'date': datetime.now().strftime('%Y-%m-%d'),
        'total_permits': len(mapping),
        'total_pdfs': sum(d.get('drive_count', 0) for d in mapping.values()),
        'total_ai': sum(d.get('system_count', 0) for d in mapping.values()),
        'named_permits': sum(1 for e in registry.values() if e.get('name')),
        'api_matched': sum(1 for e in registry.values() if e.get('api_match')),
        'alerts_confirmed': alerts_confirmed,
        # 下面三個數字的資料源（registry）這一輪有沒有重建；None＝不知道。
        # 趨勢那段靠它決定「不變」能不能講（Q-226）。
        'registry_fresh': _registry_fresh_this_round(),
        # 這份快照是對哪一版 registry 量的（🔴 第四輪外部審查的第 8 項）：報表
        # 沿用快照時要能確認「現在這份 registry 還是當時那一版」，否則一份早上
        # 量到的 `registry_fresh: True` 會被拿去背書下午才換上去的資料。
        'registry_version': _registry_version(),
        'statuses': statuses,
        'permits': sorted(mapping.keys()),
    }

    os.makedirs(SNAPSHOT_DIR, exist_ok=True)
    filename = f'{SNAPSHOT_DIR}/{snapshot["date"]}.json'
    with open(filename, 'w', encoding='utf-8') as f:
        json.dump(snapshot, f, indent=2, ensure_ascii=False)

    print(f"📸 快照已儲存: {filename}")
    return snapshot


def snapshot_for_report():
    """報表用：今天已經有快照就沿用，沒有才存一份。

    🔴 第三輪外部審查的第 6 項：週報與週五摘要都會呼叫 `save_snapshot()`，而
    週五下午那支（`run_friday_report.sh`）沒有本輪起點，於是它會把早上記下來的
    `registry_fresh` 覆寫成「不知道」——那一天**已知的失敗狀態就此消失**。

    報表是把已經量好的東西呈現出來，不是一次新的量測；把本輪起點塞給它也不對
    （那會把下午的執行說成一輪新的量測）。所以這裡沿用。
    """
    today = datetime.now().strftime('%Y-%m-%d')
    path = Path(SNAPSHOT_DIR) / f'{today}.json'
    if path.exists():
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                # 這份快照量的還是現在這一版 registry 嗎？不是的話，它記的
                # `registry_fresh` 不能拿來背書現在的資料（🔴 第四輪第 8 項）。
                now_v = _registry_version()
                was = data.get('registry_version')
                # 兩端都要是**真的身分**才算對得上：`None == None`（兩次都問不出
                # 版本）不是「同一版」（🔴 第五輪外部審查的第 3 項）。
                if data.get('registry_fresh') is True and not (
                        isinstance(now_v, str) and isinstance(was, str)
                        and now_v == was):
                    data = dict(data, registry_fresh='superseded')
                    print(f"⚠️  今天的快照量的是另一版 registry（{was} → {now_v}）"
                          f"——趨勢與警戒數字會標成「未取得」")
                print(f"📸 沿用今天已存的快照: {path}")
                return data
        except Exception as e:                                      # noqa: BLE001
            print(f"⚠️  今天的快照讀不出來（{type(e).__name__}: {e}）——重新存一份")
    return save_snapshot()


def get_previous_snapshot():
    """取得最近一次的快照"""
    if not os.path.exists(SNAPSHOT_DIR):
        return None
    files = sorted(Path(SNAPSHOT_DIR).glob('*.json'), reverse=True)
    # 跳過今天的
    today = datetime.now().strftime('%Y-%m-%d')
    for f in files:
        if f.stem != today:
            with open(f, 'r', encoding='utf-8') as fp:
                return json.load(fp)
    return None


def compute_diff(current, previous):
    """計算兩次快照的差異"""
    if not previous:
        return None

    curr_permits = set(current.get('permits', []))
    prev_permits = set(previous.get('permits', []))

    diff = {
        'period': f"{previous['date']} → {current['date']}",
        'new_permits': sorted(curr_permits - prev_permits),
        'removed_permits': sorted(prev_permits - curr_permits),
        'total_change': current['total_permits'] - previous['total_permits'],
        'pdfs_change': current['total_pdfs'] - previous['total_pdfs'],
        'ai_change': current['total_ai'] - previous['total_ai'],
        'named_change': current['named_permits'] - previous['named_permits'],
        'alerts_change': current['alerts_confirmed'] - previous['alerts_confirmed'],
        'registry_fresh': current.get('registry_fresh'),
        # 🔴 第三輪外部審查的第 7 項：**兩端都要可用**。昨天那份快照如果是用
        # 沒重建的 registry 算出來的，今天就算成功重建，相減出來的也不是
        # 「昨天到今天的變化」。基準端的狀態要一起帶著走。
        'prev_registry_fresh': previous.get('registry_fresh'),
    }
    return diff


def format_diff(diff):
    """格式化差異報告"""
    if not diff:
        return "（無前次快照可比較）"

    def arrow(n):
        if n > 0: return f'↑{n}'
        if n < 0: return f'↓{abs(n)}'
        return '→ 不變'

    # 來自 registry（步驟 2.5）的那兩行，在 registry 這輪沒重建時不可以說「不變」
    # ——那個「不變」是資料沒更新造成的假安心（Q-226）。其餘三行來自 mapping
    # （步驟 1），不受步驟 2.5 影響，照常印。
    def registry_arrow(n):
        state = diff.get('registry_fresh')
        if state is True and diff.get('prev_registry_fresh') is not True:
            # 這一端是新的、基準那一端不是：相減的結果不是真正的變化量。
            return '未更新（上一輪的基準不是用重建過的 registry 算的）'
        if state is False:
            return '未更新（步驟 2.5 這輪沒重建 registry，數字沿用上一輪）'
        if state is True:
            return arrow(n)
        # 不知道就說不知道：這兩個數字全部來自 registry，而這一輪有沒有重建過
        # 問不出來時，「不變」是沒有根據的（🔴 第一輪外部審查，Q-226）。
        if state == 'unwritten':
            return '更新狀態未取得（步驟 2.5 這輪沒寫下結果，數字可能沿用上一輪）'
        if state == 'superseded':
            return '更新狀態未取得（這份快照量的不是現在這一版 registry）'
        return '更新狀態未取得（沒有本輪起點，無法判斷 registry 有沒有重建）'

    lines = [
        f"📊 趨勢分析（{diff['period']}）",
        f"  建案數：{arrow(diff['total_change'])}",
        f"  雲端報告：{arrow(diff['pdfs_change'])}",
        f"  AI 分析：{arrow(diff['ai_change'])}",
        f"  名稱覆蓋：{registry_arrow(diff['named_change'])}",
        f"  監測警戒：{registry_arrow(diff['alerts_change'])}",
    ]

    if diff['new_permits']:
        lines.append(f"\n🆕 新增建案（{len(diff['new_permits'])} 個）：")
        for p in diff['new_permits'][:10]:
            lines.append(f"  • {p}")
        if len(diff['new_permits']) > 10:
            lines.append(f"  ...及其他 {len(diff['new_permits'])-10} 個")

    return '\n'.join(lines)


def notify_new_permits(diff):
    """新建案通知"""
    if not diff or not diff['new_permits']:
        return

    count = len(diff['new_permits'])
    permits_text = '\n'.join(f'• {p}' for p in diff['new_permits'][:20])
    message = f"🆕 偵測到 {count} 個新建案\n\n{permits_text}"

    # LINE Notify
    try:
        from geobingan_sync.notify import send_notification
        send_notification(f'🆕 geoBingAn 新增 {count} 個建案', message)
        print(f"  通知已發送（{count} 個新建案）")
    except Exception as e:
        print(f"  通知發送失敗: {e}")

    # ClickUp comment
    try:
        import requests
        from geobingan_sync.config import CLICKUP_TOKEN as clickup_token
        if not clickup_token:
            return
        requests.post(
            'https://api.clickup.com/api/v2/task/86ex8u782/comment',
            headers={'Authorization': clickup_token, 'Content-Type': 'application/json'},
            json={'comment_text': message},
            timeout=10
        )
    except Exception as e:
        print(f"  ⚠️ ClickUp 通知失敗: {e}")


def _bin_pdfs_by_report_month(pdfs):
    """從檔名解析報告日期，依年月計數。"""
    from collections import Counter
    from geobingan_sync.filename_date_parser import parse_date_from_filename
    by_month = Counter()
    for p in pdfs:
        dt = parse_date_from_filename(p.get('name', ''))
        if dt:
            by_month[(dt.year, dt.month)] += 1
    return by_month


def _months_back(y: int, m: int, n: int):
    """回推 n 個月。"""
    m -= n
    while m < 1:
        m += 12
        y -= 1
    return y, m


def check_monthly_activity_trend(notify: bool = False):
    """偵測上一個月的監測報告數是否異常下滑。

    動機：2026-04 觀察到工地監測 PDF 數從 3 月 55 暴跌到 11，雖然個別小變化看不出來，
    但月度匯總一目瞭然。完工退場、法規變動、合規鬆動都可能造成此類訊號。

    **呼叫端是 `steps/refresh_pdf_inventory`，不是這支的 `main()`**（2026-12-14）：
    這裡量的是雲端硬碟裡有什麼，和 v2 無關；而 `main()` 前面那道
    `refuse_if_v2_unusable('週報快照')` 是為了快照的 mapping／registry 而設的。
    掛在閘門後面的代價：v2 一不可用，這項檢查就跟著消失，沒有人在看。
    它讀的清單也必須是**這一輪剛掃過**的——拿凍結的清單算趨勢，算出來的
    「下滑 100%」就是 12/07 那則假警報（理由見 `drive_inventory` 的模組說明）。
    """
    pdfs = _load_pdf_inventory()
    if not pdfs:
        return

    by_month = _bin_pdfs_by_report_month(pdfs)
    today = datetime.now()
    last_y, last_m = _months_back(today.year, today.month, 1)
    last_label = f'{last_y}-{last_m:02d}'
    last_count = by_month.get((last_y, last_m), 0)

    prior_keys = [_months_back(last_y, last_m, n) for n in range(1, 4)]
    prior_counts = [by_month.get(k, 0) for k in prior_keys]
    prior_avg = sum(prior_counts) / len(prior_counts)

    print(f"\n📊 月度監測報告：{last_label} = {last_count}，前 3 月平均 = {prior_avg:.1f}")

    if prior_avg < MONTHLY_MIN_BASELINE:
        return  # 樣本太小不警告
    if last_count >= MONTHLY_DROP_THRESHOLD * prior_avg:
        return  # 在正常範圍

    # 同一個月只警告一次
    state = {}
    if os.path.exists(MONTHLY_ALERT_STATE):
        try:
            with open(MONTHLY_ALERT_STATE, 'r', encoding='utf-8') as f:
                state = json.load(f)
        except (json.JSONDecodeError, IOError):
            pass
    if state.get('last_alerted_month') == last_label:
        return

    drop_pct = (1 - last_count / prior_avg) * 100
    prior_detail = ', '.join(
        f'{y}-{m:02d}={by_month.get((y, m), 0)}'
        for y, m in reversed(prior_keys)
    )
    msg = (
        f"{last_label} 監測報告數 {last_count}，前 3 月平均 {prior_avg:.0f}（下滑 {drop_pct:.0f}%）。\n"
        f"前 3 月：{prior_detail}\n"
        f"可能原因：工地完工退場、法規執行面變動、合規鬆動、新建案資料源切換。"
    )

    # 自動帶上候選工地（前月活躍、本月歸零），讓告警一觸發就有可調查的對象
    try:
        from geobingan_sync.analyze_decline import find_decline_candidates, format_candidates, load_pdfs
        analyzer_pdfs = load_pdfs()
        if analyzer_pdfs:
            candidates = find_decline_candidates(analyzer_pdfs, last_y, last_m, top=5)
            msg += '\n\n' + format_candidates(candidates, last_label)
    except Exception as e:
        msg += f'\n\n（候選工地分析失敗: {e}）'

    print(f"\n⚠️  月度監測活動異常下滑\n{msg}")

    # 🔴 2026-12-14 兩輪審查都抓到：底下這段原本寫在 `if notify:` **外面**，
    # 於是有兩種方式會把這個月的告警靜靜吞掉：
    #   1. 乾跑（不帶 --notify）沒發通知，卻寫了 `last_alerted_month`；下一輪帶
    #      `--notify` 時「同一個月只警告一次」就直接 return，通知呼叫 0 次。
    #      而健檢給的修復指示正好是跑不帶 --notify 的那條命令——照著做就吞掉。
    #   2. 帶了 --notify 但通道失敗（例外被吃掉）時，狀態照樣落地，不會重試。
    # README 寫的是「不帶 --notify 的乾跑為唯讀，不會悄悄把問題標成『已看過』」，
    # 而且 alert_state 早就是 **plan → send → commit**；這裡跟著同一條規矩走。
    if not notify:
        print("  （乾跑）唯讀：沒有發送，也不記「已告警」——帶 --notify 那輪仍會送")
        return

    delivered = False
    try:
        from geobingan_sync.notify import send_notification
        results = dict(send_notification(
            f'⚠️ {last_label} 監測報告下滑 {drop_pct:.0f}%',
            msg,
            use_clickup=True,
        ))
        # 送達與否看 **ClickUp**：macOS 通知在這台機器上本來就常失敗（osascript
        # 回非零），拿它當依據會把「沒送出去」記成「已送出」。
        delivered = bool(results.get('ClickUp'))
    except Exception as e:
        print(f"  通知發送失敗: {e}")

    if not delivered:
        print("  告警沒有送達，狀態不落地——下一輪會再產生同一則重試")
        return

    state['last_alerted_month'] = last_label
    try:
        with open(MONTHLY_ALERT_STATE, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except IOError as e:
        print(f"  ⚠️ 無法寫入告警狀態: {e}")


def main():
    # 邊界守門，理由同週報：快照讀的 mapping／registry 這輪沒更新，
    # 寫下去會變成「今天的」快照卻是舊資料，趨勢會假報 +0。
    skip = refuse_if_v2_unusable('週報快照')
    if skip is not None:
        return skip

    parser = argparse.ArgumentParser(description='週報快照管理')
    parser.add_argument('--notify', action='store_true', help='新建案時發送通知')
    parser.add_argument('--diff', action='store_true', help='顯示與上次快照的差異')
    args = parser.parse_args()

    # 儲存快照
    current = save_snapshot()

    # 取得前次快照並比較
    previous = get_previous_snapshot()
    diff = compute_diff(current, previous)

    if diff:
        print(format_diff(diff))
    else:
        print("（首次快照，無前次資料可比較）")

    # 通知新建案
    if args.notify and diff and diff['new_permits']:
        notify_new_permits(diff)

    # 回傳 diff 供週報使用
    # 回結束碼，不回資料：這是 CLI 入口，而 sys.exit() 拿到 dict 會把它
    # 印出來並以 exit 1 結束。沒有任何呼叫端在用這個 diff；要 diff 的人
    # 直接用 compute_diff()。
    return 0


if __name__ == '__main__':
    sys.exit(cli_exit_code(main()))
