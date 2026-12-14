#!/usr/bin/env python3
"""全 Drive PDF 清單（inventory）的掃描與落盤。**只碰 Google Drive，不碰 v2。**

為什麼這些函式住在這裡，而不是住在上傳那一支（2026-12-14）：

`state/pdf_inventory.json` 是月度監測趨勢告警（`weekly_snapshot.
check_monthly_activity_trend`）與衰退分析（`analyze_decline`）唯一的資料源，
但寫它的程式碼原本長在 `steps/upload_pdfs.py` 的 `main()` 裡——而上傳是 v2
（riskmap.today）的步驟。2026-10-02 `.pause_upload` 一加上去，掃描就跟著停了，
清單從此凍結在 **2026-10-01 12:09**。

後果不是「少一份檔案」，是**假訊號**：清單裡 2026-10、2026-11 兩個月都是 0，
於是 12/07 那輪照 (8月691＋9月478＋10月0)/3≈390 的基準，發出「2026-11 監測報告
下滑 100%（0 份）」——而同一期間雲端硬碟每個平日都有新報告寫入。這是這個 repo
的老毛病第三次：**未取得 ≠ 0**（前兩次見 `step_results.py`、`#125` review P1）。

掃描本身從頭到尾只要 Google 服務帳號憑證，一行 v2 都用不到。它會停，純粹是因為
被放在一個會被 v2 關掉的 `main()` 裡。所以把它搬到這裡：**沒有 v2 的匯入、沒有
v2 的設定、也拿不到 v2 的 token**，v2 關站那天這份清單不會有任何反應。

`shared_drive_id` 一律由呼叫端明寫傳進來，不讀模組全域：`upload_pdfs.main()`
會用 `global SHARED_DRIVE_ID` 把它覆寫成 city 的值，搬家後若兩邊各讀各的全域，
多城市會靜默掃到錯的 drive（同 `#126`「同一個數字抄好幾份」的形狀）。
"""
import json
import os
from datetime import datetime
from typing import Dict, List

from geobingan_sync import REPO_ROOT

SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

#: **google 套件刻意不在模組層匯入。** 健檢（`health_check.py`）只為了拿
#: `PDF_INVENTORY_FILE` 就會匯入這支，而健檢是最後一道防線——Google API client
#: 任何一個 import 壞掉都不該讓整支健檢起不來，連唯一還能動手的「JWT Token」
#: 那盞燈都沒有。所以 `get_drive_service()` 要用的時候才匯入。


def service_account_file() -> str:
    """Google 服務帳號金鑰的位置。**呼叫時才解析，不在匯入時定案。**

    🔴 2026-12-14 外部審查抓到：原本在模組層就讀 `os.environ['GOOGLE_CREDENTIALS']`，
    而 `.env` 是 `geobingan_sync.config` 匯入時才載入的。新步驟先匯入這支、後來
    才間接碰到 config，於是**只寫在 `.env` 裡**的自訂金鑰路徑會被忽略，指回
    repo 根目錄的 `credentials.json` 然後 exit 1；而舊的上傳入口先載 config，
    所以同一台機器上步驟 2 正常、步驟 1.5 死掉。正式 `.env` 目前設的值剛好等於
    預設路徑，所以這是潛伏的，不是已經壞掉的。
    """
    try:
        from geobingan_sync.config import GOOGLE_CREDENTIALS as configured
    except ImportError:
        configured = ''
    path = configured or os.environ.get('GOOGLE_CREDENTIALS') or 'credentials.json'
    # **相對路徑一律接到 repo 根目錄，不接到當下的工作目錄。**
    # 複審 N1 抓到：`config.GOOGLE_CREDENTIALS` 的預設是 `'./credentials.json'`，
    # 永遠非空，所以原本寫的 `... or str(REPO_ROOT / ...)` 後兩段其實是死碼，而
    # 預設路徑從「絕對」悄悄變成「相對 CWD」。排程那條路徑 `run_weekly_sync.sh`
    # 有 `cd "$SCRIPT_DIR"` 所以看不出來，但從別的目錄手動跑就會找不到金鑰
    # ——而且錯誤訊息會指著一個相對路徑，看不出它到底找去哪裡。
    return path if os.path.isabs(path) else str(REPO_ROOT / path)

#: 全 Drive 掃描結果的獨立 snapshot（每輪寫一次）。
PDF_INVENTORY_FILE = './state/pdf_inventory.json'


#: 沒有任何設定時的硬碟 ID（沿用 upload_pdfs 原本寫死的那一個）。
FALLBACK_SHARED_DRIVE_ID = '0AIvp1h-6BZ1oUk9PVA'


def default_shared_drive_id() -> str:
    """預設的共享雲端硬碟 ID。順序：config → 環境變數 → 寫死的那一個。

    **空字串要當成「沒設定」**，不是當成答案。原本（upload_pdfs）只接
    `ImportError`，於是 `.env` 不在時 `config.SHARED_DRIVE_ID` 會是 `''`，
    一路傳到 Drive API 變成 `driveId=`，換回一個看不出原因的 403
    （`driveId parameter must be specified...`）。2026-12-14 在 worktree 實際踩到。
    """
    try:
        from geobingan_sync.config import SHARED_DRIVE_ID as configured
    except ImportError:
        configured = ''
    return configured or os.environ.get('SHARED_DRIVE_ID') or FALLBACK_SHARED_DRIVE_ID


def save_pdf_inventory(all_pdfs: list, path: str = None) -> bool:
    """寫出全 Drive PDF 清單 snapshot（atomic）。回傳是否成功。

    月度趨勢告警（weekly_snapshot）與 decline 分析（analyze_decline）
    以此為正式資料來源；每 run 掃描完成後寫一次。
    寫入失敗不中斷上傳流程，但會回報 False——load_state 只在 inventory
    檔存在時才移除 legacy cache，故失敗時 fallback 資料源不會被毀。
    """
    path = path or PDF_INVENTORY_FILE
    tmp = f"{path}.tmp.{os.getpid()}"
    payload = {
        'last_scan': datetime.now().isoformat(),
        'pdfs': all_pdfs,
    }
    try:
        # makedirs 也要在 try 裡：docstring 承諾「寫入失敗回報 False、不中斷流程」，
        # 而 `os.makedirs('')`（傳進沒有目錄成分的檔名時）會丟 FileNotFoundError
        # ——承諾就在這裡跳票（2026-12-14 外部審查）。
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, path)
        print(f"📦 已更新 PDF inventory（{len(all_pdfs)} 筆）: {path}")
        return True
    except Exception as e:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        print(f"⚠️  PDF inventory 寫入失敗（不影響上傳流程；legacy fallback 將保留）: {e}")
        return False


def get_drive_service():
    """初始化 Google Drive API（Service Account）。

    金鑰路徑與 google 套件都在這裡才解析／匯入，理由見 `service_account_file()`
    與模組上方的註解。找不到金鑰時丟例外而不是 `sys.exit(1)`：呼叫端要能把它
    印成一行看得懂的訊息、讓整輪繼續，而不是被一個函式庫層的函式拖著一起死。
    """
    from google.oauth2 import service_account
    from googleapiclient.discovery import build

    key_file = service_account_file()
    print("🔑 初始化 Google Drive API (Service Account)", flush=True)

    if not os.path.exists(key_file):
        raise FileNotFoundError(f'找不到 Service Account 金鑰: {key_file}')

    credentials = service_account.Credentials.from_service_account_file(
        key_file, scopes=SCOPES)

    service = build('drive', 'v3', credentials=credentials)
    print(f"✅ 已初始化 ({credentials.service_account_email})", flush=True)
    return service


def list_all_folders(service, shared_drive_id: str) -> List[Dict]:
    """
    列出 Shared Drive 中所有資料夾（完整翻頁）。

    必須翻頁：單次呼叫上限 1000，Drive 資料夾數已超過——
    曾因未翻頁截斷資料夾列表，導致 758 個資料夾內的 PDF 被靜默漏傳（#65）。
    翻頁與 429/5xx 重試統一走 drive_utils.paginate_files_list（#67）。
    """
    from geobingan_sync.drive_utils import paginate_files_list
    return paginate_files_list(
        service,
        q="mimeType = 'application/vnd.google-apps.folder' and trashed = false",
        corpora='drive',
        driveId=shared_drive_id,
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        fields='files(id, name, modifiedTime)'
    )


def list_all_pdfs_with_folder_info(service, folders: List[Dict],
                                   shared_drive_id: str) -> List[Dict]:
    """
    列出 Shared Drive 中所有 PDF，並附加資料夾資訊。

    使用單一 Drive 查詢掃描整個 Shared Drive 的 PDF（分頁），
    再用 folder lookup table 對應資料夾名稱。
    比逐資料夾查詢（1000 次 API 呼叫）快 10-20 倍。

    （原有的 24h state 快取機制已移除：讀取閘門依賴的 last_scan 從未被
    live 路徑寫入、快取永遠不命中，卻讓每次 save_state 白白序列化 ~3MB。）

    Returns:
        List of dict with keys: id, name, size, modifiedTime, folder_id, folder_name
    """
    # 建立 folder_id → folder_name 的查找表
    from googleapiclient.errors import HttpError

    folder_lookup = {f['id']: f['name'] for f in folders}

    # 單一查詢掃描整個 Shared Drive 的所有 PDF（分頁處理）
    print(f"🔍 掃描 Shared Drive 中的所有 PDF...")
    all_pdfs = []
    unmatched_count = 0
    unmatched_samples = []
    root_level_count = 0
    page_token = None
    page_count = 0

    while True:
        try:
            # 型別或副檔名任一符合就撈回來，本機再用 _is_pdf 定案。
            # 只靠 mimeType 會漏掉被標成 application/octet-stream 的真 PDF
            # （#116 review P1）；2026-10-12 實測 `name contains '.pdf'` 在共享
            # 硬碟上可用，而且幾乎不會多撈（json／text 不以 .pdf 結尾）。
            query = ("(mimeType = 'application/pdf' or name contains '.pdf') "
                     "and trashed = false")
            results = service.files().list(
                q=query,
                corpora='drive',
                driveId=shared_drive_id,
                includeItemsFromAllDrives=True,
                supportsAllDrives=True,
                pageSize=1000,
                pageToken=page_token,
                # mimeType 一定要取：本機判定靠 (檔名, mimeType) 重新推導
                # 「副檔名與型別矛盾」。不取的話矛盾訊號在掃描這一步就消失，
                # 一個 .pdf 名字的圖片會被當成正常 PDF 送去解析（#116 review 第二輪）。
                fields=('nextPageToken, files(id, name, mimeType, size, '
                        'modifiedTime, parents)')
            ).execute()

            pdfs = results.get('files', [])
            page_count += 1
            print(f"  第 {page_count} 頁: {len(pdfs)} 個 PDF")

            for pdf in pdfs:
                # 從 parents 找到對應的資料夾名稱
                parents = pdf.get('parents', [])
                folder_id = parents[0] if parents else None
                folder_name = folder_lookup.get(folder_id, '')

                if folder_name:
                    pdf['folder_id'] = folder_id
                    pdf['folder_name'] = folder_name
                    pdf.pop('parents', None)
                    all_pdfs.append(pdf)
                elif folder_id == shared_drive_id:
                    # Shared Drive 根目錄的 PDF：非建案資料、一向不上傳。
                    # 與 unmatched 分開計數，避免每次執行都觸發告警造成狼來了。
                    root_level_count += 1
                else:
                    # parent 對不到資料夾表 = 掃描結果會缺這份 PDF。
                    # 曾因資料夾列表被 1000 上限截斷而靜默漏傳整批建案，必須顯式告警。
                    unmatched_count += 1
                    if len(unmatched_samples) < 5:
                        unmatched_samples.append(pdf.get('name', '(unnamed)'))

            page_token = results.get('nextPageToken')
            if not page_token:
                break

        except HttpError as e:
            print(f"  ❌ 批次掃描第 {page_count + 1} 頁失敗: {e}")
            print(f"  ⚠️  丟棄部分結果，改為逐資料夾完整掃描...")
            # 批次掃描中斷，無法確定哪些資料夾完整掃到，
            # 全部丟棄改用逐資料夾查詢確保完整性。
            # unmatched 計數描述的是已丟棄的批次結果，一併重設避免誤報；
            # 逐資料夾查詢只掃已知資料夾，無 unmatched 概念。
            all_pdfs = []
            unmatched_count = 0
            unmatched_samples = []
            root_level_count = 0
            failed_folders = []
            for idx, folder in enumerate(folders, 1):
                if idx % 50 == 0:
                    print(f"    回退進度: {idx}/{len(folders)} 個資料夾...")
                try:
                    # 完整翻頁（#67）：單一建案資料夾 >1000 份 PDF 時不可截斷
                    from geobingan_sync.drive_utils import paginate_files_list
                    fallback_query = (
                        f"'{folder['id']}' in parents and "
                        f"(mimeType = 'application/pdf' or name contains '.pdf') "
                        f"and trashed = false"
                    )
                    for pdf in paginate_files_list(
                        service,
                        q=fallback_query,
                        includeItemsFromAllDrives=True,
                        supportsAllDrives=True,
                        fields='files(id, name, mimeType, size, modifiedTime)'
                    ):
                        pdf['folder_id'] = folder['id']
                        pdf['folder_name'] = folder['name']
                        all_pdfs.append(pdf)
                except HttpError as folder_err:
                    # 先記錄、掃完其餘資料夾再 raise：一次呈現完整失敗清單，
                    # 但絕不把部分結果當完整掃描回傳/寫快取（fail-closed）
                    failed_folders.append(folder['name'])
                    print(f"    ❌ 資料夾掃描失敗（重試已耗盡）: {folder['name']}: {folder_err}")
            if failed_folders:
                raise RuntimeError(
                    f"fallback 掃描有 {len(failed_folders)} 個資料夾持久失敗，"
                    f"結果不完整、放棄本次掃描: {', '.join(failed_folders[:10])}"
                )
            break

    if unmatched_count > 0:
        print(f"⚠️  {unmatched_count} 個 PDF 的 parent 資料夾不在資料夾列表中，已跳過"
              f"（若數量偏高，檢查資料夾掃描是否完整）")
        print(f"    範例: {', '.join(unmatched_samples)}")
    if root_level_count > 0:
        print(f"ℹ️  {root_level_count} 個 PDF 位於 Shared Drive 根目錄（非建案資料，照舊不上傳）")

    return all_pdfs


def inventory_problem(payload) -> str:
    """這份 inventory 能不能拿來分析？不能的話回傳理由，能的話回空字串。

    判準放在**產生端**，三個讀取端（健檢的「雲端硬碟清單」、月度趨勢、衰退分析）
    共用同一份，不各寫一套——各寫一套就會在不同時間點對「什麼叫可用」改變主意。

    🔴 2026-12-14 第二輪外部審查：原本只驗到最外層（`pdfs` 是不是 list、是不是
    空的），於是 `pdfs: [null]` 會讓健檢回「ok、1 筆」，而同一份內容送進分月函式
    立刻 `AttributeError: 'NoneType' object has no attribute 'get'`。
    **趨勢根本跑不起來，健檢卻說一切正常**——假綠燈的教科書形狀。
    """
    if not isinstance(payload, dict):
        return f'最外層是 {type(payload).__name__}，不是物件'
    pdfs = payload.get('pdfs')
    if not isinstance(pdfs, list):
        return f'pdfs 是 {type(pdfs).__name__}，不是清單'
    if not pdfs:
        return '清單是空的（0 筆）——雲端硬碟不會真的一份報告都沒有'
    for i, item in enumerate(pdfs):
        if not isinstance(item, dict):
            return f'第 {i} 筆是 {type(item).__name__}，不是物件（分析端會直接炸掉）'
        # 🔴 只驗「是不是 dict」不夠（2026-12-14 第三輪外部審查）。
        # `{"name": null}` 會讓日期 parser 對 None 呼叫 `.replace()` 直接炸掉
        # ——注意這和「缺 name」不一樣：缺 key 時 `.get('name','')` 回空字串、
        # 只是被靜靜跳過；key 在而值是 None 時回的就是 None。
        # 而 `{}` 這種沒有欄位的紀錄會被每個月都算成 0，變成假的下滑。
        # 所以按**消費端實際會用的欄位**驗：分月靠 name，候選分析靠 folder_name。
        name = item.get('name')
        if not isinstance(name, str) or not name:
            return (f'第 {i} 筆的 name 是 {type(name).__name__}'
                    f'{"（空字串）" if name == "" else ""}，分月函式要用它')
        folder = item.get('folder_name')
        if not isinstance(folder, str):
            return f'第 {i} 筆的 folder_name 是 {type(folder).__name__}，候選分析要用它'
        # 消費端還會拿這兩個欄位去**分組**和**切片**，型別不對就是 TypeError：
        # `drive_id` 進 `(drive_id, folder_name)` 這個 dict 鍵（list 不可雜湊）、
        # `modifiedTime[:10]` 取日期（數字不能切片）。兩者都可以缺，但在的話要是字串。
        # （2026-12-14 第四輪外部審查的故障注入；兩份正式清單都沒有這種值。）
        drive_id = item.get('drive_id')
        if drive_id is not None and not isinstance(drive_id, str):
            return f'第 {i} 筆的 drive_id 是 {type(drive_id).__name__}，分組會炸'
        modified = item.get('modifiedTime')
        if modified is not None and not isinstance(modified, str):
            return f'第 {i} 筆的 modifiedTime 是 {type(modified).__name__}，取日期會炸'
    return ''


def enabled_drive_ids() -> List[str]:
    """所有啟用城市的共享雲端硬碟 ID（去重、保序）。

    2026-12-14 審查抓到：原本只掃 `default_shared_drive_id()` 一個，而
    `sync_permits`／`upload_pdfs` 都是走 `get_enabled_cities()`。現在只有台北啟用
    所以看不出來，第二個城市一開，清單與月度趨勢就只涵蓋其中一個硬碟——
    而「少一個城市」在輸出上長得跟「報告變少了」一模一樣。
    """
    try:
        from geobingan_sync.city_config import get_enabled_cities, resolve_city
    except ImportError:
        return [default_shared_drive_id()]
    ids: List[str] = []
    for city in get_enabled_cities():
        did = (resolve_city(city).get('shared_drive_id') or '').strip() \
            or default_shared_drive_id()
        if did not in ids:
            ids.append(did)
    return ids or [default_shared_drive_id()]


def drives_with_existing_records(path: str = None):
    """現有清單裡有資料的硬碟。回 `(有標記的 drive_id 集合, 有沒有未標記的紀錄, 問得準不準)`。

    單一硬碟掃出來的清單不帶 `drive_id`（刻意的，見 `scan_and_save`），所以
    「有未標記的紀錄」代表**無法歸屬**——那種情況下不能放行任何硬碟掃到 0 筆，
    因為我們分不出那些紀錄是不是正屬於它。

    🔴 第三個回傳值是 2026-12-14 第四輪外部審查加的：原本讀不到檔案就回
    `(set(), False)`，而呼叫端把它讀成「確認沒有既有資料、也沒有無法歸屬的紀錄」
    ——於是**清單損毀時反而最容易放行**。實測：把正式 43,925 筆分流、11 月的 690 筆
    分給 B，清單可讀時 `saved=False`，清單損毀或讀取拋 `PermissionError` 時
    `saved=True`、只剩 43,235 筆，健檢回 ok、趨勢印出「2026-11 = 0、下滑 100%」。
    「讀不到」和「確認沒有」必須分開——這就是**沒查過不算通過**。

    檔案**不存在**算「問得準」（第一次掃描本來就沒有舊清單，沒有東西會被弄丟）；
    存在但讀不開、解不出、或內容不可用，算「問不準」。
    """
    target = path or PDF_INVENTORY_FILE
    if not os.path.exists(target):
        return set(), False, True          # 還沒有舊清單，沒有東西會被蓋掉
    try:
        with open(target, 'r', encoding='utf-8') as f:
            payload = json.load(f)
    except (OSError, ValueError):
        return set(), False, False         # 讀不到就是問不準
    if not isinstance(payload, dict) or not isinstance(payload.get('pdfs'), list):
        return set(), False, False
    tagged, untagged = set(), False
    for item in payload['pdfs']:
        if not isinstance(item, dict):
            return set(), False, False    # 內容壞掉，歸屬不可信
        did = item.get('drive_id')
        if isinstance(did, str) and did:
            tagged.add(did)
        else:
            untagged = True
    return tagged, untagged, True


def scan_and_save(service=None, drive_ids: List[str] = None, path: str = None,
                  allow_empty_drives: List[str] = None):
    """掃描所有啟用城市的共享雲端硬碟並寫出 inventory。回 (pdfs, saved)。

    掃不到任何 PDF 時**不寫檔**：那是「沒量到」，不是「硬碟空了」，覆蓋上去會
    把唯一一份清單換成 0 筆，月度趨勢就會從「停更」變成「歸零」——比停更更糟。

    任何一個硬碟掃到一半出錯就讓例外往上拋，**不寫半份清單**：少一個城市的
    清單寫下去，月度趨勢會把它讀成「報告變少了」。同一條理由。

    掃超過一個硬碟時，每筆會帶上 `drive_id`，來源才不會在合併時消失。
    ⚠️ 消費端（`check_monthly_activity_trend`、`analyze_decline`）目前仍以
    `folder_name`（建照號碼）分組，所以兩個城市若有同名資料夾，計數還是會併成
    一筆。現在只有台北啟用，這是潛伏的；要開第二個城市之前得先處理消費端
    （2026-12-14 複審 N2，這個 PR 不修，只把資訊留下來）。
    """
    drive_ids = drive_ids or enabled_drive_ids()
    service = service or get_drive_service()
    pdfs: List[Dict] = []
    multi = len(drive_ids) > 1
    empty: List[str] = []
    for did in drive_ids:
        folders = list_all_folders(service, did)
        print(f"✅ 找到 {len(folders)} 個資料夾（drive {did[:8]}…）")
        found = list_all_pdfs_with_folder_info(service, folders, did)
        if not found:
            empty.append(did)
        if multi:
            # 只在多硬碟時加：單一硬碟時每筆多一個欄位，等於把 4 萬多筆的清單
            # 白白撐大，而那份檔案已經 10 MB 了。
            for item in found:
                item['drive_id'] = did
        pdfs.extend(found)

    # 🔴 **逐個硬碟都要擋，不是只擋合併後的總數**（2026-12-14 第二輪外部審查）。
    # 原本只在 `not pdfs` 時拒寫，於是「台北 4 萬筆、第二個城市 0 筆」會被寫進去
    # ——而少一個城市在月度趨勢上長得就跟「報告變少了」一模一樣。那正是這整個
    # PR 要消滅的那種假訊號，只是換了一個入口。
    # 🔴 放行要**指名硬碟**，而且不可以放行「昨天還有資料」的硬碟
    # （2026-12-14 第三輪外部審查）。原本是一個布林的全放行，於是操作者為了剛
    # 啟用的 C 城市加上旗標時，同一輪碰巧掃到 0 筆的 B 硬碟也被一起放過——
    # 實測：舊清單 A 60 筆＋B 20 筆，帶旗標之後寫進去只剩 A 的 60 筆，B 整個消失，
    # 健檢還回 ok、趨勢印出「11 月 0 份、下滑 100%」。那正是把「未取得」寫成
    # 「歸零」，而且新的掃描時間會把缺口蓋掉。
    allowed = set(allow_empty_drives or ())
    if empty:
        had_records, untagged, known = drives_with_existing_records(path)
        blocked = []
        for did in empty:
            if did not in allowed:
                blocked.append(f'{did}（未指名放行）')
            elif not known:
                blocked.append(f'{did}（現有清單讀不到或內容不可用，無法確認會不會弄丟資料）')
            elif did in had_records:
                blocked.append(f'{did}（現有清單裡還有它的資料，0 筆＝沒量到）')
            elif untagged:
                blocked.append(f'{did}（現有清單沒有硬碟標記，無法確認那些資料是不是它的）')
        if blocked:
            print(f"⚠️  這些硬碟掃到 0 筆：{'、'.join(blocked)}"
                  f"——不覆寫現有 inventory（未取得 ≠ 0）")
            print("   真的是空的（例如剛啟用、還沒有報告的城市）請帶"
                  " --allow-empty-drive <DRIVE_ID>；現有清單裡還有它的資料時不會放行，"
                  "那種情況請查掃描為什麼回 0，或先在 data/cities.json 把它停用。")
            return pdfs, False

    if not pdfs:
        # 放行旗標也不能寫出一份空清單：那是把「沒量到」寫成「歸零」。
        print("⚠️  掃描結果 0 筆 PDF——不覆寫現有 inventory（未取得 ≠ 0）")
        return pdfs, False

    # 🔴 **覆寫之前先用同一份判準驗自己**（2026-12-14 第四輪外部審查）。
    # 原本只有讀取端在驗，於是產生端可以寫出一份「讀取端等一下會整份拒絕」的清單：
    # 實測把正式 43,925 筆的最後一筆 name 改成 None，`scan_and_save` 照樣 saved=True、
    # 覆寫掉舊清單，然後趨勢那端印「清單不可用、這一輪不算月度趨勢」——
    # 舊清單已經沒了，而排程拿到的仍是成功。寧可留著舊的，也不要換上一份不能用的。
    problem = inventory_problem({'pdfs': pdfs})
    if problem:
        print(f"⚠️  掃描結果不可用（{problem}）——不覆寫現有 inventory")
        return pdfs, False
    return pdfs, save_pdf_inventory(pdfs, path=path)
