"""geoBingAn PDF sync 共用模組 package。"""
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def numeric_setting(name: str, default: str, cast=int, blank_warning: str = ''):
    """讀一個數值設定。**這支永遠不會讓匯入失敗。**

    🔴 2026-12-21 外部審查（Codex 第五輪）抓到：原本是
    `float(os.environ.get('DAILY_BUDGET_USD', '20'))`——而 `os.environ.get` 只有在
    變數**不存在**時才給預設值。`.env` 裡留著一行 `DAILY_BUDGET_USD=`（v2 退場後
    最自然的動作）拿到的是 `''`，`float('')` 當場 `ValueError`，而匯入
    `config` 的人幾乎都只接 `ImportError`（`drive_inventory` 三處、`notify` 一處），
    所以這個**只屬於 v2** 的設定會連帶打死步驟 1.5 的雲端硬碟掃描，以及整條
    email 告警通道——正好是這支 PR 要根治的那個故障，從另一個洞進來。
    跟同一支 PR 已經修掉的兩條（相對路徑的金鑰、空字串的 `SHARED_DRIVE_ID`）
    是同一個毛病：**空字串不是答案**。

    放在 package `__init__` 而不是 `config` 裡，是因為 `notify` 的 fallback 分支
    要在「config 匯不進來」時也能用同一份規則；`config` 會因為缺 `dotenv` 而
    `ImportError`，這支只靠標準庫。規則只有一份，不是兩份。

    規則：
      - 沒設定、空字串、純空白 → 當成**沒設定**，用預設值；預設安靜。
        例外是 `blank_warning`：**預設值本身就是最寬鬆的那個值**的設定（目前只有
        `MAX_UPLOADS`，0＝不限上傳）清空時要出聲。2026-12-21 第六輪外部審查抓到：
        在這支之前，清空 `MAX_UPLOADS` 會讓 config 匯入當場炸掉＝步驟 2 不上傳
        （以當機的方式 fail-closed）；改成頂替預設值之後變成**無聲取消上限**
        （fail-open），方向正好相反。
      - 設了但不是數字 → 印警告到 stderr，然後用預設值，**不讓匯入失敗**。
        這是刻意的取捨：讓匯入失敗會一併打死告警通道與清單掃描，比用錯一個
        v2 門檻值更糟。用錯的門檻值每輪都會印在 log 裡（「日上限 US$…」），
        匯入失敗則是整條靜默。
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        if blank_warning and raw is not None:
            print(f"⚠️  設定 {name} 留空：{blank_warning}", file=sys.stderr)
        raw = default
    try:
        return cast(raw)
    except (TypeError, ValueError):
        print(f"⚠️  設定 {name} 的值不是數字（{raw!r}），改用預設值 {default}",
              file=sys.stderr)
        return cast(default)


def bool_setting(name: str, default: bool) -> bool:
    """讀一個布林設定。**空字串不是答案。**

    🔴 2026-12-21 第六輪外部審查抓到：`numeric_setting` 把數值收斂成一份規則了，
    布林卻還是 `config.py` 與 `notify.py` 各抄一份 `os.environ.get(..., 'true').lower()
    == 'true'`。那個寫法的毛病跟數值那條一樣：`.env` 留一行 `ENABLE_MACOS_NOTIFY=`
    拿到 `''`，`''.lower() == 'true'` 是 **False**——而「沒設定」是 True。
    也就是清空一行就**無聲關掉**一條通知通道。

    判定維持原樣（只認 `'true'`，不認 `1`／`yes`／`on`），這支只修空值那一格；
    擴大接受的字面值是另一件事，不在這支 PR 的範圍。
    """
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() == 'true'
