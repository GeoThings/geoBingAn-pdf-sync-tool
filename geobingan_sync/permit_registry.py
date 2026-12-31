"""`state/permit_registry.json` 的讀取面：版本與筆數。**只用標準庫。**

為什麼獨立成一個模組（2026-12-31，Q-226）：這兩個函式**產生端（步驟 2.5）和
消費端（健檢）都要用**，而且必須是同一份——判準抄成兩份，驗證端和消費端就會
慢慢對不起來，那是本專案吃過虧的老毛病（見 `tests` 裡的驗證器案例、
`step_results` 檔頭的三個 grep 計數）。

不放在 `steps/match_permits.py` 裡的理由很實際：那支在模組層就
`import requests`、`from google.oauth2 import service_account`、
`from geobingan_sync.config import ...`（需要 `dotenv`）。健檢是整個系統的安全網，
**不該為了讀一個 JSON 而去相依 Google 用戶端與 .env**——那等於讓安全網跟著最重
的那條線一起倒。這裡只有 `json`。
"""
import json

from geobingan_sync import step_round

REGISTRY_FILE = './state/permit_registry.json'

#: 「讀不到版本」要和「確實還沒有版本」分開，理由與步驟 1.5 的 `UNKNOWN_SCAN`
#: 一字不差：壓成同一個 `None`，一次暫時性讀檔失敗就會被當成「版本變了＝中間
#: 成功比對過」而把連續失敗次數洗掉（2026-12-29 第三輪外部審查實測重現）。
#: 哨兵直接用 `step_round` 那一個，兩邊的 `is` 比對才會成立。
UNKNOWN_VERSION = step_round.UNKNOWN_VERSION


def _load(path: str = None):
    """回 `(data, 狀態)`。狀態是 'ok' / 'absent' / 'unreadable'。"""
    target = path or REGISTRY_FILE
    try:
        with open(target, encoding='utf-8') as f:
            data = json.load(f)
    except (FileNotFoundError, NotADirectoryError):
        return None, 'absent'
    except Exception:                                               # noqa: BLE001
        return None, 'unreadable'
    if not isinstance(data, dict):
        return None, 'unreadable'
    return data, 'ok'


def version(path: str = None):
    """registry 目前的「版本」——全部 entry 裡最新的那個 `updated_at`。

    回傳三種值，**三種必須分得開**（同 `refresh_pdf_inventory.published_scan`）：
      * 字串              ＝ 目前的版本
      * `None`            ＝ 確認還沒有版本（檔案不存在，或裡面一筆建案都沒有）
      * `UNKNOWN_VERSION` ＝ 問不出版本（壞掉、權限、不是 dict，或有 entry 卻
        一個可用的 `updated_at` 都沒有——那是舊格式或半套資料，不是「沒有版本」）

    為什麼拿 `max(updated_at)` 當版本：`build_registry()` 對**每一筆**走訪到的
    建案都寫一次 `entry['updated_at'] = datetime.now().isoformat()`
    （`steps/match_permits.py` 第 861 行），所以這個值就是「registry 上次被重建的
    時間」，而且是**產生端寫下來的同一個事實**，兩邊看到的是同一個值。

    不拿檔案 mtime：mtime 會因為別的程式碰同一個檔、校時、備份還原而改變，那不是
    「有沒有重新比對過」的證據（同 `published_scan` 那段「不比寫入時間先後」）。

    `{}`（檔案在、但一筆都沒有）刻意算「確認沒有版本」而不是「問不出來」：
    registry 是用 `_atomic_write_json()` 原子替換的，所以讀到空 dict 代表真的空，
    不會是寫到一半的半成品。
    """
    data, state = _load(path)
    if state == 'absent':
        return None                   # 確認還沒有版本
    if state == 'unreadable':
        return UNKNOWN_VERSION
    if not data:
        return None                   # 確認是空的
    stamps = [e.get('updated_at') for e in data.values() if isinstance(e, dict)]
    stamps = [s for s in stamps if isinstance(s, str) and s.strip()]
    return max(stamps) if stamps else UNKNOWN_VERSION


def stats(path: str = None) -> dict:
    """摘要與健檢要的兩個數字。讀不出來一律 `None`（**未取得 ≠ 0**）。

    「0 筆」和「沒量到」摺成同一個值，就是 `step_results` 檔頭那三個 grep 計數
    的翻版：119 輪 `total_synced_pdfs` 一直是 0，而實際新增 2,499 份。
    """
    data, state = _load(path)
    if state != 'ok':
        return {'permits': None, 'named': None}
    entries = [e for e in data.values() if isinstance(e, dict)]
    return {'permits': len(data),
            'named': sum(1 for e in entries if e.get('name'))}
