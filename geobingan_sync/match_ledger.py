"""步驟 2.5 的輪次帳本——**唯一一份實例**。只用標準庫。

為什麼要有這個模組（🔴 第四輪外部審查的第 9 項）：帳本的判定原本有四個地方各自
決定「連續失敗算幾輪」——`conclude()`、`concluded_failures()`、健檢的
`_match_failure_streak()`、快照的 `_registry_fresh_this_round()`。前三者各自實作
同一套規則，於是出現「產生端算 2 輪、健檢算 1 輪」這種各說各話（被看門狗殺掉的
那一輪，健檢在下一輪開始之前完全看不到；如果沒有下一輪，那則告警永遠不會出現）。

現在帳本實例住在這裡，產生端與健檢都 import 同一個物件、呼叫同一個函式。健檢只
讀不寫（`concluded_failures` 不會動到任何檔案）。

放這裡而不是放 `steps/match_permits.py`：那支在模組層就 import requests、
google.oauth2 與需要 dotenv 的 config，而健檢是整個系統的安全網，不該為了算一個
數字就相依那些東西（同 `permit_registry` 檔頭的理由）。
"""
from geobingan_sync import permit_registry, step_results, step_round

#: 步驟 2.5 的帳本。`zero_requires_ok=True`：它的產物由多次寫入組成（逐城市各存
#: 一次檔），所以「版本前進了」不足以證明這一輪完成了（🔴 第一輪外部審查）。
LEDGER = step_round.RoundLedger(
    step=step_results.MATCH,
    version_field='registry_version',
    known_field='version_known',
    read_version=permit_registry.version,
    label='步驟 2.5',
    lamp='名稱比對',
    zero_requires_ok=True)
