"""
狀態追蹤模組 - 記錄同步執行狀態

功能：
- 記錄每次執行結果
- 追蹤成功/失敗次數
- 統計上傳數量
- 保存執行歷史

使用方式：
    from geobingan_sync.sync_status import SyncStatus

    status = SyncStatus()
    status.start_run()

    # ... 執行同步 ...

    status.end_run(
        status='success',
        synced_pdfs=100,
        uploaded_pdfs=50,
        failed_uploads=2
    )
"""

import errno
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

T = TypeVar('T')


def _retry_on_edeadlk(operation: Callable[[], T], *, retries: int = 5, delay: float = 2.0) -> T:
    """重試包裝器，避開 macOS 剛喚醒時的暫時性 OSError errno 11 (EDEADLK)。

    觀察：launchd 在 wake 後立即觸發時，state/ 下的檔案 open() 偶發
    "Resource deadlock avoided"（4/21、4/27 重現過）。系統穩定後幾秒內恢復。
    """
    last_exc: Optional[OSError] = None
    for attempt in range(retries):
        try:
            return operation()
        except OSError as e:
            if e.errno != errno.EDEADLK:
                raise
            last_exc = e
            if attempt < retries - 1:
                print(f"  ⚠️  state 檔案遇 EDEADLK，{delay:.0f}s 後重試 [{attempt+1}/{retries-1}]")
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc


#: `end_run(inventory=...)` 沒傳與傳 None 是兩件不同的事，所以要哨兵值：
#: 傳 None＝「步驟 1.5 這輪沒寫下結果」，沒傳＝「呼叫端根本沒接這條線」。
#: 摺成同一種就等於把「沒接線」偽裝成「步驟沒回報」——同一頁的老毛病
#: （未取得 ≠ 0）往上一層的版本。兩種都照印，摘要不會因此少一行。
_INVENTORY_NOT_GIVEN = object()


def format_inventory_line(inventory=_INVENTORY_NOT_GIVEN) -> str:
    """執行摘要裡「清單」那一行（`pdf-sync/Z-1228-1`）。

    為什麼摘要要有這一行：2026-12-24 步驟 1.5 逾時那輪，摘要照樣只印
    「狀態: ✅ 成功」——1.5 刻意不拖垮整輪（PR #130），於是它的成敗在摘要裡
    **沒有任何欄位**，要翻日誌第 1026 行才看得到。降級設計沒有錯，錯的是
    降級之後摘要跟著失聲。
    """
    if inventory is _INVENTORY_NOT_GIVEN:
        return '清單: 未取得（呼叫端沒有提供步驟 1.5 的結果）'
    if not isinstance(inventory, dict):
        # 兩種成因都會落到這裡：步驟 1.5 沒寫，或讀取端沒拿到本輪起點
        # （`SYNC_RUN_STARTED` 缺值時一律視為未取得）。分不出來就不要挑一個講死
        # ——猜錯會讓看摘要的人去查錯的地方。另一個成因在上面幾行會自己出聲。
        return '清單: 未取得（步驟 1.5 這輪沒有寫下結果，或本輪起點不明）'
    if inventory.get('ok'):
        count = inventory.get('count')
        return f'清單: ✅ {count:,} 筆' if isinstance(count, int) else '清單: ✅ 已更新（筆數未取得）'
    reason = inventory.get('reason') or '原因未記錄'
    fails = inventory.get('consecutive_failures')
    streak = f'，連續 {fails} 輪' if isinstance(fails, int) and fails > 1 else ''
    return f'清單: ❌ 未更新（{reason}）{streak}'


#: 和 `_INVENTORY_NOT_GIVEN` 同一個理由：沒傳與傳 None 是兩件不同的事。
_MATCH_NOT_GIVEN = object()


def format_match_line(match=_MATCH_NOT_GIVEN) -> str:
    """執行摘要裡「比對」那一行（Q-226）。

    為什麼摘要要有這一行：2026-12-31 10:00 那輪步驟 2.5 因 `riskmap.today` 兩次
    ReadTimeout 失敗，摘要照樣只印「狀態: ✅ 成功」——2.5 刻意不拖垮整輪
    （`run_weekly_sync.sh:378–380`），於是它的成敗在摘要裡**沒有任何欄位**，
    要翻日誌第 1217 行才看得到。降級設計沒有錯，錯的是降級之後摘要跟著失聲，
    和 2026-12-24 步驟 1.5 那次一模一樣（`pdf-sync/Z-1228-1`）。
    """
    if match is _MATCH_NOT_GIVEN:
        return '比對: 未取得（呼叫端沒有提供步驟 2.5 的結果）'
    if not isinstance(match, dict):
        return '比對: 未取得（步驟 2.5 這輪沒有寫下結果，或本輪起點不明）'
    # 🔴 第四輪外部審查的第 6 項：「做完了」和「確認發布過了」是兩件事，摘要
    # 原本把它們當成同一件。兩個方向都會出事：
    #   * registry 換上去了、但發布收據寫不出來 → `ok=True`、`republished=False`。
    #     摘要印「✅ registry …」，而健檢那邊的連續次數**維持不動**（沒有確認到
    #     新版本），於是一則警告可以跨過好幾輪成功的重建一直掛著，而每一輪的摘要
    #     都說一切正常。
    #   * 全部城市都發布完了、之後寫 URL 404 CSV 才失敗 → `ok=False`、
    #     `republished=True`。印「❌ 未更新」是錯的，registry 明明是新的。
    republished = match.get('republished')
    permits, named = match.get('permits'), match.get('named')
    if isinstance(permits, int) and isinstance(named, int):
        counts = f'registry {permits:,} 筆、{named:,} 筆有名稱'
    elif isinstance(permits, int):
        counts = f'registry {permits:,} 筆（有名稱筆數未取得）'
    else:
        counts = 'registry 筆數未取得'
    if match.get('ok'):
        if republished:
            return f'比對: ✅ {counts}'
        return (f'比對: ⚠️ 已重建（{counts}），但沒有確認到新的發布紀錄'
                '——健檢的「名稱比對」這輪不會解除既有的連續計數')
    reason = match.get('reason') or '原因未記錄'
    fails = match.get('consecutive_failures')
    streak = f'，連續 {fails} 輪' if isinstance(fails, int) and fails > 1 else ''
    if republished:
        return (f'比對: ⚠️ registry 已更新（{counts}），'
                f'但這一步在發布完成之後出錯（{reason}）')
    return f'比對: ❌ 未更新（{reason}）{streak}'


class SyncStatus:
    """同步狀態追蹤器"""

    def __init__(self, state_dir: Optional[str] = None):
        """
        初始化狀態追蹤器

        Args:
            state_dir: 狀態檔案目錄，預設為 ./state
        """
        if state_dir:
            self.state_dir = Path(state_dir)
        else:
            from geobingan_sync import REPO_ROOT
            self.state_dir = REPO_ROOT / 'state'

        self.state_dir.mkdir(exist_ok=True)
        self.status_file = self.state_dir / 'sync_status.json'
        self._start_time_file = self.state_dir / '.sync_start_time'
        self.data = self._load_status()
        self._start_time: Optional[datetime] = None

    def _load_status(self) -> Dict[str, Any]:
        """載入狀態檔案"""
        if self.status_file.exists():
            try:
                def _read():
                    with open(self.status_file, 'r', encoding='utf-8') as f:
                        return json.load(f)
                return _retry_on_edeadlk(_read)
            except (json.JSONDecodeError, IOError) as e:
                print(f"⚠️  狀態檔案載入失敗，使用預設空狀態（先前 history 將不可見）: {e}")

        # 預設結構
        return {
            "last_run": None,
            "last_status": None,
            "stats": {
                "total_runs": 0,
                "success_count": 0,
                "failure_count": 0,
                "total_synced_pdfs": 0,
                "total_uploaded_pdfs": 0,
                "total_failed_uploads": 0
            },
            "history": []
        }

    def _save_status(self):
        """儲存狀態檔案"""
        def _write():
            with open(self.status_file, 'w', encoding='utf-8') as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
        _retry_on_edeadlk(_write)

    def weekday_summary(self, weekdays=None):
        """只看排程日的輪次結果（預設週一至週五）。"""
        return weekday_summary(self.data.get('history'), weekdays=weekdays)

    def start_run(self):
        """標記執行開始（會保存到檔案以支援跨 process）"""
        self._start_time = datetime.now()
        # 保存到檔案以支援跨 process
        def _write():
            with open(self._start_time_file, 'w') as f:
                f.write(self._start_time.isoformat())
        _retry_on_edeadlk(_write)
        print(f"📝 同步開始於 {self._start_time.strftime('%Y-%m-%d %H:%M:%S')}")

    def end_run(self,
                status: str = 'success',
                synced_pdfs: Optional[int] = 0,
                uploaded_pdfs: Optional[int] = 0,
                failed_uploads: Optional[int] = 0,
                error_message: Optional[str] = None,
                duration_seconds: Optional[int] = None,
                inventory=_INVENTORY_NOT_GIVEN,
                match=_MATCH_NOT_GIVEN):
        """
        標記執行結束並記錄結果

        Args:
            status: 執行狀態 ('success', 'failure', 'partial')
            synced_pdfs: 同步的 PDF 數量
            uploaded_pdfs: 上傳的 PDF 數量
            failed_uploads: 上傳失敗的數量
            error_message: 錯誤訊息（如果失敗）
            duration_seconds: 執行秒數（可由 shell 傳入，否則從檔案計算）
            inventory: 步驟 1.5（雲端硬碟清單）本輪的結果 dict；None＝步驟沒寫下
                結果。只進摘要那一行，不進 stats——它不是整輪的成敗
            match: 步驟 2.5（建案名稱比對）本輪的結果 dict；None＝步驟沒寫下
                結果。同樣只進摘要那一行，不進 stats
        """
        end_time = datetime.now()

        # 優先使用傳入的 duration，否則從檔案計算
        if duration_seconds is None:
            duration_seconds = 0
            # 嘗試從檔案讀取 start_time
            if self._start_time_file.exists():
                try:
                    with open(self._start_time_file, 'r') as f:
                        start_iso = f.read().strip()
                        self._start_time = datetime.fromisoformat(start_iso)
                        duration_seconds = (end_time - self._start_time).total_seconds()
                    # 清理暫存檔
                    self._start_time_file.unlink()
                except Exception:
                    pass
            elif self._start_time:
                duration_seconds = (end_time - self._start_time).total_seconds()

        # 更新最後執行資訊
        self.data["last_run"] = end_time.isoformat()
        self.data["last_status"] = status

        # 更新統計
        stats = self.data["stats"]
        stats["total_runs"] += 1
        if status == 'success':
            stats["success_count"] += 1
        else:
            stats["failure_count"] += 1
        # None＝本輪沒量到。當成 0 加進累計，等於把量測失敗寫成「確實是 0」，
        # 累計數字就永遠偏低而且沒人看得出來（2026-09-30 的教訓：119 次執行的
        # total_synced_pdfs 都是 0，因為 shell 的 grep 樣式早就不匹配了）。
        unavailable = [k for k, v in (('synced', synced_pdfs), ('uploaded', uploaded_pdfs),
                                     ('failed', failed_uploads)) if v is None]
        if synced_pdfs is not None:
            stats["total_synced_pdfs"] += synced_pdfs
        if uploaded_pdfs is not None:
            stats["total_uploaded_pdfs"] += uploaded_pdfs
        if failed_uploads is not None:
            stats["total_failed_uploads"] += failed_uploads
        if unavailable:
            stats["counts_unavailable_runs"] = stats.get("counts_unavailable_runs", 0) + 1

        # 添加歷史記錄
        history_entry = {
            "date": end_time.strftime('%Y-%m-%d'),
            "time": end_time.strftime('%H:%M:%S'),
            "status": status,
            "synced": synced_pdfs,
            "uploaded": uploaded_pdfs,
            "failed": failed_uploads,
            "duration_seconds": round(duration_seconds)
        }
        if unavailable:
            # 留在歷史裡，之後看趨勢時才知道那幾格的 null 是「沒量到」而非 0
            history_entry["counts_unavailable"] = unavailable
        if error_message:
            history_entry["error"] = error_message

        # 🔴 第一輪外部審查（Q-226）：**降級本身要留在歷史裡。**
        # `state/step_result_*.json` 每輪覆寫，所以下一輪一跑完，「那天整輪 ✅
        # 成功、但步驟 2.5 其實掛了」就再也查不出來——2026-12-31 那次是翻 22 週的
        # log 才還原的。這裡只記成敗與原因，不動 `status` 也不進 `stats`：降級是
        # 刻意的，整輪仍然算成功。同 `counts_unavailable` 的作法：留在歷史裡，
        # 之後看趨勢時才知道那一格是什麼。
        degraded = {}
        for name, result, not_given in (
                ('inventory', inventory, _INVENTORY_NOT_GIVEN),
                ('match', match, _MATCH_NOT_GIVEN)):
            if result is not_given:
                continue              # 呼叫端沒提供這一步的結果：無從記錄
            if result is None:
                degraded[name] = {'unwritten': True}
            elif isinstance(result, dict) and not result.get('ok'):
                degraded[name] = {
                    'reason': result.get('reason'),
                    'consecutive_failures': result.get('consecutive_failures'),
                    # 發布完成之後才出錯時產物是新的，歷史裡要分得出來
                    'republished': bool(result.get('republished')),
                }
            elif isinstance(result, dict) and name == 'match' \
                    and not result.get('republished'):
                # 做完了、但沒有確認到新的發布紀錄（例如收據寫不出來）。整輪仍算
                # 成功，但這件事要留在歷史裡——健檢的連續計數不會因為這一輪解除。
                degraded[name] = {'reason': '沒有確認到新的發布紀錄',
                                  'republished': False}
        if degraded:
            history_entry["degraded_steps"] = degraded

        self.data["history"].append(history_entry)

        # 保留最近 100 筆歷史
        if len(self.data["history"]) > 100:
            self.data["history"] = self.data["history"][-100:]

        self._save_status()

        # 輸出摘要
        duration_minutes = duration_seconds / 60
        print(f"\n{'='*50}")
        print(f"📊 執行摘要")
        print(f"{'='*50}")
        print(f"狀態: {'✅ 成功' if status == 'success' else '❌ 失敗' if status == 'failure' else '⚠️ 部分完成'}")
        def _n(v):
            return '未取得' if v is None else v
        print(f"同步 PDF: {_n(synced_pdfs)}")
        print(f"上傳 PDF: {_n(uploaded_pdfs)}")
        print(f"上傳失敗: {_n(failed_uploads)}")
        print(format_inventory_line(inventory))
        print(format_match_line(match))
        if unavailable:
            print(f"⚠️ 以下計數本輪未取得（結果檔缺失或非本輪）: {'、'.join(unavailable)}")
        print(f"執行時間: {duration_minutes:.1f} 分鐘")
        if error_message:
            print(f"錯誤訊息: {error_message}")
        print(f"{'='*50}\n")

        return {
            "status": status,
            "synced": synced_pdfs,
            "uploaded": uploaded_pdfs,
            "failed": failed_uploads,
            "duration_minutes": duration_minutes
        }

    def get_last_run_info(self) -> Optional[Dict[str, Any]]:
        """取得最後一次執行資訊"""
        if self.data["history"]:
            return self.data["history"][-1]
        return None

    def get_stats(self) -> Dict[str, Any]:
        """取得統計資訊"""
        return self.data["stats"]

    def get_recent_history(self, count: int = 10) -> List[Dict[str, Any]]:
        """取得最近的執行歷史"""
        return self.data["history"][-count:]

    def get_success_rate(self) -> float:
        """計算成功率"""
        stats = self.data["stats"]
        total = stats["total_runs"]
        if total == 0:
            return 0.0
        return (stats["success_count"] / total) * 100

    def print_summary(self):
        """印出狀態摘要"""
        stats = self.data["stats"]
        success_rate = self.get_success_rate()

        print(f"\n{'='*50}")
        print(f"📈 同步狀態總覽")
        print(f"{'='*50}")
        print(f"總執行次數: {stats['total_runs']}")
        print(f"成功次數: {stats['success_count']}")
        print(f"失敗次數: {stats['failure_count']}")
        print(f"成功率: {success_rate:.1f}%")
        print(f"總同步 PDF: {stats['total_synced_pdfs']}")
        print(f"總上傳 PDF: {stats['total_uploaded_pdfs']}")
        print(f"總上傳失敗: {stats['total_failed_uploads']}")

        if self.data["last_run"]:
            print(f"\n最後執行: {self.data['last_run']}")
            print(f"最後狀態: {self.data['last_status']}")

        print(f"{'='*50}\n")


if __name__ == '__main__':
    # 測試狀態追蹤
    print("測試狀態追蹤模組...")

    status = SyncStatus()
    status.print_summary()

    # 模擬一次執行
    print("\n模擬執行...")
    status.start_run()

    import time
    time.sleep(1)

    result = status.end_run(
        status='success',
        synced_pdfs=100,
        uploaded_pdfs=50,
        failed_uploads=2
    )

    print(f"\n執行結果: {result}")
    status.print_summary()

    print("\n最近歷史:")
    for entry in status.get_recent_history(5):
        print(f"  {entry['date']} - {entry['status']} - 同步:{entry['synced']} 上傳:{entry['uploaded']}")


def weekday_summary(history, weekdays=None):
    """只看排程日（預設週一至週五）的輪次結果，回 {'runs','success','other'}。

    為什麼要分開算：2026-10-19 之前週末也排程，而週末那幾輪多半是在機器睡著的
    狀態下跑的——10/17、10/18 各跑 539／587 分鐘卻只同步到 9／10 份，兩輪都以
    失敗收尾。混在一起算會讓排程日的成功率看起來比實際差。

    **既有紀錄一個都不改寫**：這裡只是換一個切法重新計算，history 原封不動。
    日期讀不出來的那幾筆直接跳過（不猜、也不算進分母）。
    """
    from geobingan_sync import schedule
    wd = schedule.SYNC_WEEKDAYS if weekdays is None else weekdays
    runs = success = 0
    for item in history or []:
        try:
            day = datetime.strptime(str((item or {}).get('date')), '%Y-%m-%d').date()
        except (TypeError, ValueError):
            continue
        if day.isoweekday() not in wd:
            continue
        runs += 1
        if (item or {}).get('status') == 'success':
            success += 1
    return {'runs': runs, 'success': success, 'other': runs - success}
