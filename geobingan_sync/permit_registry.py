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
import os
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


def receipt_path(registry_path: str = None) -> str:
    """發布收據的路徑——**和 registry 同一個目錄**。

    刻意由 registry 路徑推導，不另外吃一個設定：測試或別的環境把 registry 指到
    別處時，收據會自動跟著過去，不會有一邊讀 tmp、一邊讀正式 `state/` 的錯位。
    """
    base = registry_path or REGISTRY_FILE
    root = base[:-5] if base.endswith('.json') else base
    return f'{root}_receipt.json'


def write_receipt(registry_path: str = None, permits=None, now=None, run=None):
    """寫下這一次的發布收據。**由產生端在原子提交 registry 之後立刻寫。**

    這是「步驟 2.5 這一輪到底有沒有重新發布過」的唯一證據。前兩版的錨點都是從
    registry 的內容反推的，兩版都被外部審查打掉（🔴 第一、二、三輪）：

    * `max(updated_at)`：被一筆未來的戳記釘死，之後每次成功重建版本都不動。
    * 「排除未來戳記」：版本變成時間的函數，等到那筆戳記的時刻過去就看起來
      「發布了新版本」，健檢在沒有任何重建發生的情況下轉綠（假平安）。
    * 內容指紋：仍然是拿「內容相同」當「沒有發布過」。一次什麼都沒走訪到的成功
      重建會被當成沒發布；反過來，別的工具（例如
      `tools/cleanup_stale_folders.py --apply`）改到 registry 就會被當成發布過，
      把真的連續失敗洗掉。

    收據由發布那一刻的產生端寫下，所以它記的就是發布這件事本身——這正是本專案
    「計數由產生端寫、不要從產物反推」那條規則（見 `step_results` 檔頭）。

    `seq` 從前一張收據累加；收據被刪掉時從 1 重新算。重新算只會讓「版本沒有前進」
    （計數維持原值、不歸零），不會製造假平安。
    """
    path = receipt_path(registry_path)
    prev, state = _load(path)
    seq = 0
    if state == 'ok' and isinstance(prev.get('seq'), int) \
            and not isinstance(prev.get('seq'), bool) and prev['seq'] > 0:
        seq = prev['seq']
    data = {
        'seq': seq + 1,
        'published_at': (now or datetime.now()).isoformat(),
        # 收據要**綁在它所認證的那份 registry 上**（🔴 第四輪外部審查的第 3 項）：
        # 否則還原一份舊 registry、留著新收據，或把別的環境的收據複製過來，都會讓
        # 舊資料頂著一個當期的發布紀錄亮綠燈。摘要只用來驗證綁定，不拿來當「有沒有
        # 發布過」的判準——那是前一版（內容指紋）踩過的坑。
        'registry_digest': digest(registry_path),
        'pid': os.getpid(),
        # 哪一輪發布的（shell 注入的本輪起點）。只作記錄，判準不看它——它在手動
        # 執行時本來就沒有。
        'run': run if run is not None else (os.environ.get('SYNC_RUN_STARTED')
                                           or None),
        'permits': permits,
    }
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
    return data


def digest(path: str = None):
    """registry 內容的摘要。**只用來把收據綁在產物上**，不當發布判準。"""
    data, state = _load(path)
    if state != 'ok':
        return None
    try:
        blob = json.dumps(data, sort_keys=True, ensure_ascii=False,
                          separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError):                                 # noqa: BLE001
        return None
    return hashlib.sha256(blob).hexdigest()[:16]


def version(path: str = None):
    """registry 目前的「版本」——**發布收據的身分**（`seq` ＋ 發布時刻）。

    回傳三種值，**三種必須分得開**（同 `refresh_pdf_inventory.published_scan`）：
      * 字串              ＝ 目前這一版的身分
      * `None`            ＝ 還沒有任何發布紀錄（收據不存在：新機器、新分支，
        或這套收據上線後步驟 2.5 還沒成功過一次）
      * `UNKNOWN_VERSION` ＝ 有收據但讀不出來（壞掉、權限、欄位不對）

    只比相等不比大小：時鐘往回跳也只會讓兩張收據的字串不同，不會讓「舊的看起來
    比較新」。`seq` 讓同一微秒內的兩次發布也分得開。

    為什麼不從 registry 內容反推——見 `write_receipt` 的註解（三版錨點的歷史）。
    """
    data, state = _load(receipt_path(path))
    if state == 'absent':
        return None                   # 還沒有任何發布紀錄
    if state == 'unreadable':
        return UNKNOWN_VERSION
    seq, at = data.get('seq'), data.get('published_at')
    if not isinstance(seq, int) or isinstance(seq, bool) \
            or not isinstance(at, str) or not at.strip():
        return UNKNOWN_VERSION        # 收據在、但內容不可用
    # 綁定檢查：收據認證的是哪一份 registry。對不上就是「證據不可信」，不是
    # 「沒有發布過」也不是「發布過」——回 UNKNOWN，讓判準在它恢復一致之前不作數
    # （🔴 第四輪外部審查的第 3 項）。還原舊 registry、複製別處的收據，以及別的
    # 工具改到 registry，都會落在這裡。
    # 🔴 第五輪外部審查的第 2 項：**綁定不能是選配。**原本寫成「有 digest 才
    # 驗」，於是少了這個欄位、欄位是空字串或不是字串的收據會整個繞過檢查，拿到
    # 一個看起來有效的發布身分——正好是綁定要擋的那些情況（還原舊 registry、
    # 複製別處的收據、別的工具改到 registry）。沒有可驗的綁定就不是可用的證據。
    stamped = data.get('registry_digest')
    if not isinstance(stamped, str) or not stamped:
        return UNKNOWN_VERSION        # 收據沒有綁定 → 不可信
    if digest(path) != stamped:       # registry 讀不出來時 digest() 回 None
        return UNKNOWN_VERSION
    return f'{seq}@{at.strip()}'


def sequence(path: str = None):
    """收據的 `seq`（發布序號）或 `None`。

    **只用來數「這一輪發布了幾次」**：序號是由發布的人自己累加的，所以兩個時間點
    的差就是這段期間的發布次數，不受「版本字串當下可不可信」影響（🔴 第五輪外部
    審查的第 1 項——拿版本字串前後比對會把「UNKNOWN → 原本那份收據」誤判成發布）。

    三態要分開：**收據還不存在回 `0`**（還沒發布過；第一次執行就是這樣，回
    `None` 的話那一輪的發布會數不到——方向和第四輪第 5 項同一種錯），**收據在但
    讀不出來回 `None`**（問不出來，不可以當成 0 而把後來的序號整碗算成這輪發的）。
    """
    data, state = _load(receipt_path(path))
    if state == 'absent':
        return 0          # 還沒有收據＝還沒發布過；序號從 1 起算，所以 0 安全
    if state != 'ok':
        return None       # 收據在、但讀不出來 → 問不出來，不可以當成 0
    seq = data.get('seq')
    if not isinstance(seq, int) or isinstance(seq, bool):
        return None
    return seq


def last_rebuilt(path: str = None, now=None):
    """最近一次發布的時間。**只用來給人看，不當證據**（回 `datetime` 或 `None`）。

    判燈用的是 `version()`；這個值只進健檢訊息裡那句「registry YYYY-MM-DD 重建」。
    讀的是收據自己寫的 `published_at`（一個值，不是掃全部 entry 取 max）。

    🔴 第三輪外部審查的第 8 項：解析要連範圍錯誤一起接住，`now` 帶時區也不能
    讓它拋例外——這個值只是裝飾，不可以反過來把健檢變成一則例外錯誤。
    """
    data, state = _load(receipt_path(path))
    if state != 'ok':
        return None
    stamp = data.get('published_at')
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        when = datetime.fromisoformat(stamp.strip())
    except (ValueError, TypeError, OverflowError, OSError):         # noqa: BLE001
        return None
    cutoff = now or datetime.now()
    try:
        if when.tzinfo is not None:
            when = when.astimezone().replace(tzinfo=None)
        if cutoff.tzinfo is not None:
            cutoff = cutoff.astimezone().replace(tzinfo=None)
        if when > cutoff:
            return None               # 未來：不可能是「上次發布的時間」
    except (OverflowError, OSError, ValueError, TypeError):         # noqa: BLE001
        return None
    return when


def stats(path: str = None) -> dict:
    """摘要與健檢要的兩個數字。讀不出來一律 `None`（**未取得 ≠ 0**）。

    「0 筆」和「沒量到」摺成同一個值，就是 `step_results` 檔頭那三個 grep 計數
    的翻版：119 輪 `total_synced_pdfs` 一直是 0，而實際新增 2,499 份。
    """
    data, state = _load(path)
    if state != 'ok':
        return {'permits': None, 'named': None}
    # 🔴 第三輪外部審查的第 3 項：`{"p": null}` 這種內容原本會回「1 筆、0 筆有
    # 名稱」，健檢亮綠燈，而下游 `.get()` 在那個 None 上會炸。有 entry 不是 dict
    # 就代表整份內容不可用——回 None（**未取得 ≠ 0**），健檢那邊會轉成 error。
    if any(not isinstance(e, dict) for e in data.values()):
        return {'permits': None, 'named': None}
    return {'permits': len(data),
            'named': sum(1 for e in data.values() if e.get('name'))}
