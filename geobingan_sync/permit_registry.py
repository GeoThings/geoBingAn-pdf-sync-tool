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
import hashlib
import json
from datetime import datetime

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
    """registry 目前的「版本」——**內容指紋**（整份 registry 的 sha256 前 16 碼）。

    回傳三種值，**三種必須分得開**（同 `refresh_pdf_inventory.published_scan`）：
      * 字串              ＝ 目前的版本
      * `None`            ＝ 確認還沒有版本（檔案不存在，或裡面一筆建案都沒有）
      * `UNKNOWN_VERSION` ＝ 問不出版本（壞掉、權限、不是 dict，或算不出指紋）

    為什麼是內容指紋，不是 `max(updated_at)`（🔴 第一、二輪外部審查各打掉一版）：

    * 第一版拿 `max(updated_at)`。`build_registry()` 只刷新**這一輪走訪到的**
      建案，沒走訪到的保留原值，所以只要有一筆留存的 entry 帶著比較晚的戳記
      （時鐘曾經跑太快就會這樣），`max()` 就被它釘死——之後每一次**成功**的重建
      版本都不動，健檢會對著一份剛重建好的 registry 報「連續 N 輪沒更新」。
    * 第二版改成「排除未來的戳記」。這更糟：版本變成**時間的函數**。registry
      一個字都沒動，10:00 讀到 V1、11:00 就讀到那筆 10:30 的戳記——光是等時間過去
      就看起來「發布了新版本」，於是一筆記著 V1 的失敗帳突然對不上，健檢在沒有
      任何重建發生的情況下轉綠。這正是「假告警比漏報更傷」的反面：**假平安**。
    * 內容指紋只取決於落在磁碟上的位元組：registry 沒動就不會變，動了就會變，
      不受時鐘、時區、校時、mtime、未來戳記影響。`build_registry()` 每次成功都會
      刷新走訪到的每一筆的 `updated_at`，所以成功的重建一定改到內容。

    已知的限制：一次**什麼都沒走訪到**的成功重建（來源全空）內容不會變，看起來
    像「沒有發布新版本」。那時走的是「自稱成功卻沒確認到新版本」那條——不加也不
    歸零——所以不會製造假告警，只是不會替既有的連續次數解套。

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
    try:
        blob = json.dumps(data, sort_keys=True, ensure_ascii=False,
                          separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError):                                 # noqa: BLE001
        return UNKNOWN_VERSION        # 算不出指紋＝問不出版本，不可以當成沒有
    return hashlib.sha256(blob).hexdigest()[:16]


def last_rebuilt(path: str = None, now=None):
    """最近一次重建的時間。**只用來給人看，不當證據**（回 `datetime` 或 `None`）。

    判燈用的是 `version()` 的內容指紋；這個值只進健檢訊息裡那句「registry
    YYYY-MM-DD 重建」。所以這裡可以放心解析時間字串——解析不出來就跳過，不會
    因此影響任何計數。

    🔴 第二輪外部審查的第 4 項：字面比大小會收下不合法與其實在未來的值
    （`2026-12-31T09:99:99` 不合法；`2026-12-31T09:00:00-08:00` 在
    `2026-12-31T10:00:00+08:00` 的字面比較下看起來比較早，實際上晚了 15 小時）。
    所以這裡真的 `fromisoformat()` 解析、把帶時區的正規化成本機時間，再排除未來。
    """
    data, state = _load(path)
    if state != 'ok' or not data:
        return None
    cutoff = now or datetime.now()
    best = None
    for entry in data.values():
        if not isinstance(entry, dict):
            continue
        stamp = entry.get('updated_at')
        if not isinstance(stamp, str) or not stamp.strip():
            continue
        try:
            when = datetime.fromisoformat(stamp.strip())
        except ValueError:
            continue                  # 不合法的字串：跳過，不讓它冒充版本
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
        if when > cutoff:
            continue                  # 未來的戳記不可能是「上次重建的時間」
        if best is None or when > best:
            best = when
    return best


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
