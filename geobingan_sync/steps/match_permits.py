#!/usr/bin/env python3
"""
建案交叉比對工具 — 從 6 個來源匹配建照號碼與建案名稱/地址/階段

來源：
1. 政府 PDF（建照號碼 + 承造人）
2. Drive 來源資料夾名稱
3. Drive PDF 檔名
4. API construction-projects（580 筆，含地址/階段/感測器）
5. API construction-reports（file_name → 建照號碼橋樑）
6. alert_data.csv

產出：state/permit_registry.json
"""
import json
import os
import re
import sys
import csv
import requests

_session = requests.Session()
from datetime import datetime, timedelta
from typing import Dict, NamedTuple, Optional, Tuple
from collections import Counter

# 載入設定
try:
    from geobingan_sync.config import (JWT_TOKEN, REFRESH_TOKEN, GEOBINGAN_REFRESH_URL,
                        GROUP_ID, SHARED_DRIVE_ID)
except ImportError:
    print("❌ 需要 config.py")
    sys.exit(1)

from geobingan_sync.jwt_auth import get_valid_token
from geobingan_sync.filename_date_parser import parse_date_from_filename
from google.oauth2 import service_account
from googleapiclient.discovery import build

from geobingan_sync.mirror_types import is_uploadable_pdf
from geobingan_sync import (match_ledger, permit_registry, step_results,
                            step_round)

#: 路徑只有一份，住在 permit_registry（健檢也讀同一個常數）。
REGISTRY_FILE = permit_registry.REGISTRY_FILE
ALERT_CSV = './state/alert_data.csv'
SERVICE_ACCOUNT_FILE = os.environ.get('GOOGLE_CREDENTIALS', './credentials.json')


class SourceIncomplete(RuntimeError):
    """有來源沒有完整取得，所以這一輪不可以發布（Q-232）。

    為什麼要擋在發布之前：`build_registry()` 每一輪會**無條件清掉每筆的
    `live_alerts`**（見那段的註解：避免殘留錯誤匹配），再用這次抓到的資料重填。
    所以來源 6 只要回空字典，產物就會被改寫成「全部建案都沒有告警」，而讀它的有
    三處——週報的 🔴 行動值／⚠️ 警戒值、步驟 3 的監測追蹤報告、快照的監測警戒。
    名稱（來源 4）與橋樑（來源 5）同理，合併優先序本來就假設三個來源都在。

    也就是說「某個來源整個沒取到」不是少一點資料，是**把『未取得』寫成 0**——
    這個專案最常犯的那一類錯，而且落在最不能錯的欄位上。擋下來之後，registry 會
    維持上一輪那份「由完整來源建出來的」資料，步驟 2.5 記一次失敗，四個出口
    （健檢、執行摘要、`degraded_steps`、快照趨勢）照 `pdf-sync/Z-1231-1` 各說一次。

    沿用 `pdf-sync/Z-1023-1` 的同一個判斷：量不到的不記成 0，改成讓這一步失敗。
    """


def get_api_token():
    global JWT_TOKEN
    token, was_refreshed, new_refresh = get_valid_token(JWT_TOKEN, REFRESH_TOKEN, GEOBINGAN_REFRESH_URL)
    if was_refreshed:
        JWT_TOKEN = token
        try:
            from geobingan_sync.config import update_jwt_token
            update_jwt_token(token, new_refresh)
        except Exception as e:
            print(f"⚠️  無法更新 .env Token: {e}")
    return token


def load_existing_registry() -> dict:
    if os.path.exists(REGISTRY_FILE):
        with open(REGISTRY_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}


from geobingan_sync.permit_utils import normalize_permit


def extract_name_from_text(text: str) -> str:
    """從文字中提取建案名稱（清理通用詞）"""
    name = text
    name = re.sub(r'\d{2,3}\s*建\s*字?\s*第?\s*\d{3,5}\s*號?\s*', '', name)
    name = re.sub(r'建照字號', '', name)
    name = re.sub(r'(新建工程|建案|工程|監測案|監測數據|雲端資料庫)\s*$', '', name)
    name = re.sub(r'[（(]本網站由.*$', '', name)
    name = re.sub(r'[（(]該網址?由.*$', '', name)
    name = re.sub(r'[（(]資料庫係由.*$', '', name)
    name = re.sub(r'安全觀測$', '', name)
    name = name.strip(' -_/()')
    if len(name) < 2:
        return ''
    return name


# ==================== 來源 1: 政府 PDF ====================
class ListMembership(NamedTuple):
    """本輪市府清單上有誰，以及這份名單能不能用來判定「不在清單上」。

    成員集合與「完不完整」必須綁在一起傳，不可以拆成一個裸 set：
    - PDF 只抽到部分頁面時，集合是**下限**（實測 37 頁、每頁 12 案）。
    - 「在集合裡」永遠可以斷定（找到的那些案真的在清單上）。
    - 「不在集合裡」只有在完整抽到時才等於「已離開清單」。

    裸 set 傳進下游就會被當成完整清單，於是掉在抽不到那幾頁的建案會被判成
    「已離開清單」——跟 #119 那個 `set(gov_data)` 是同一個形狀的錯誤，只是
    這次少掉的不是「沒解析出連結的案」而是「沒抽到的那幾頁」。
    """
    permits: frozenset
    complete: bool
    detail: str = ''            # 不完整時的說明（哪幾頁），純文字

    @property
    def conclusive(self) -> bool:
        """能不能用來斷定「某案已離開清單」。"""
        return self.complete and bool(self.permits)


def fetch_gov_pdf_data(city: dict = None) -> Tuple[Dict[str, dict], 'ListMembership']:
    """從政府 PDF 取得建照號碼 + 承造人/監造人，以及**清單上的全部建照**。

    回傳兩個值而不是一個，因為這兩個集合不一樣大：第一個只有「解析出連結」的
    案（下游要靠 URL 去走訪，所以合併層用它），第二個才是清單成員。
    誰在清單上是對方的事實，解不解析得出連結是我方的能力——混用就是把我方的
    解析能力記成對方的清單內容（同 #118 的 `pdf_count`、同清單指紋的基準）。

    第二個回傳值是 `ListMembership`，連「這份名單完不完整」一起帶出來：PDF 只
    抽到部分頁面時它是下限，不可以用來判定誰已離開清單。
    """
    print("📄 來源 1: 政府 PDF...")
    from geobingan_sync.steps.sync_permits import PermitSync
    ps = PermitSync(city=city)
    pdf_path = ps.download_pdf_list()
    mapping = ps.parse_pdf_list(pdf_path)
    # 這裡原本還有一段「從 PDF 原文解析承造人」，把整份 PDF 再抽一次文字存進
    # all_text——而 all_text 從頭到尾沒有人用（承造人早就改從別處拿）。留著不只
    # 是多跑一次：那一行是舊寫法 `p.extract_text() or ''`，**沒有逐頁容錯**，
    # 於是同一個壞頁照樣會讓 build_registry 整步中止，上面剛算好的「部分抽頁」
    # 根本傳不到列管表（#120 review P1）。整段刪掉。

    results = {}
    unresolved = []
    for permit in mapping:
        norm = normalize_permit(permit)
        if norm:
            results[norm] = {
                'source_url': mapping[permit],
                'source_folder_id': ps.extract_folder_id_from_url(mapping[permit]),
            }
            if not results[norm]['source_folder_id']:
                unresolved.append(norm)

    if unresolved:
        results = _resolve_indirect_links(results, unresolved)

    # 清單成員取 `permits_in_list`（PDF 裡實際出現的建照），不是 results 的鍵。
    # 列管表的「本輪仍在市府清單」若拿 results 當基準，某案的連結一旦解析不出來
    # （上游把網址改成圖片、換欄位、regex 漏掉一種空間）就會被標成「已離開清單」，
    # 然後我們會去查一個根本沒離開的案。歷史日誌裡這個落差一度是 439 案中的
    # 71 案（regex 只收 drive.google.com 的那段時期）；2026-10-14 本輪是 438/438。
    in_list = {normalize_permit(p) or p for p in ps.permits_in_list}
    # 不變式：有連結的一定在清單上。反過來就表示兩邊的正規化分叉了。取聯集讓它
    # 偏寬（寧可少判一筆「已離開」），但要出聲——靜默就等於把上面那個 bug 放回來。
    stray = set(results) - in_list
    if stray:
        print(f"  ⚠️ {len(stray)} 個有連結的建照不在清單成員集合裡（正規化可能分叉）："
              f"{'、'.join(sorted(stray)[:5])}")
        in_list |= stray

    print(f"  {len(results)} 個建照有連結；清單上共 {len(in_list)} 個"
          f"（{len(in_list) - len(results)} 個沒解析出連結）")
    if not ps.list_parse_complete:
        print(f"  ⚠️ 本輪清單抽頁不完整（{ps.list_parse_detail}）：以上是下限，"
              f"不會用來判定任何建案「已離開清單」")
    return results, ListMembership(frozenset(in_list), ps.list_parse_complete,
                                   ps.list_parse_detail)


def _resolve_indirect_links(results: dict, unresolved: list, cache_path: str = None,
                            resolver=None) -> dict:
    """對「取不出 Drive 資料夾 id」的來源再走一步（Google Sites 頁面、短網址）。

    2026-09-23 實測：清單 439 案中 73 案不是 Drive 資料夾，其中 30 案只要跟著
    連結再走一步就會落回 Drive 資料夾（29 個 Sites 頁面內嵌、1 個短網址轉址）。

    **解析失敗不可中斷同步**：這是增強功能，解不開就維持原狀照常跑完。
    走快取，來源 URL 沒變就不重抓，避免每次同步都去敲別人的網站。
    """
    from geobingan_sync.link_resolver import cached_resolve, load_cache, save_cache, CACHE_FILE
    path = cache_path or CACHE_FILE
    try:
        cache = load_cache(path)
    except Exception:                                   # noqa: BLE001
        cache = {}
    hit = 0
    by_method = {}
    for permit in unresolved:
        url = results[permit]['source_url']
        try:
            res = cached_resolve(permit, url, cache, resolver=resolver)
        except Exception as e:                          # noqa: BLE001 — 不可中斷同步
            print(f"  ⚠️ 連結解析失敗 {permit}: {type(e).__name__}")
            continue
        if res.ok:
            results[permit]['source_folder_id'] = res.folder_id
            results[permit]['source_link_method'] = res.method
            hit += 1
            by_method[res.method] = by_method.get(res.method, 0) + 1
    try:
        save_cache(cache, path)
    except Exception as e:                              # noqa: BLE001
        print(f"  ⚠️ 連結解析快取寫入失敗: {type(e).__name__}")
    detail = '、'.join(f'{k} {v}' for k, v in sorted(by_method.items()))
    print(f"  🔗 間接連結解析: {hit}/{len(unresolved)} 成功" + (f"（{detail}）" if detail else ''))
    return results


# ==================== 來源 2: Drive 來源資料夾名稱 ====================
def _extract_folder_id_from_url(url: str):
    """從 Drive URL 取 folder ID（/folders/ID 或 id=ID 兩種格式）。
    與 sync_permits.PermitSync.extract_folder_id_from_url 同邏輯，供 404
    快取比對本次 fid 與 prior source_url 是否為同一資料夾。"""
    if not url:
        return None
    m = re.search(r'/folders/([a-zA-Z0-9_-]+)', url)
    if m:
        return m.group(1)
    m = re.search(r'id=([a-zA-Z0-9_-]+)', url)
    if m:
        return m.group(1)
    return None


def apply_url_probe(entry: dict, outcome: str, checked_at: str = None,
                    now: str = None) -> None:
    """把一次來源 URL 探測結果寫進 registry entry（純函式，便於跨輪測試）。

    核心規則：``gov_pdf_url_status`` 記錄的是「最後一次**有定論**的觀測」。
    error（逾時 / 5xx / 網路失敗）屬於無定論，**不得覆寫**既有狀態。

    為什麼（review P2，2026-09-29）：舊版讓 error 蓋掉 404，於是
    404 → error → alive 這條路上，第三輪的 prior 已不是 404，復活既不會
    記 ``gov_pdf_url_revived_at`` 也不會公告——一次暫時性 API 錯誤就永久
    截斷了「復活不能無聲」的保證。同一個根因也讓 alive → error → 404
    漏掉新失效告警，因為 ``detect_folder_deaths`` 只認 alive→404。兩個
    方向都由這一條規則一起修好。

    無定論時改記 ``gov_pdf_url_probe_error_at``，讓「一直探測不到」本身
    看得見；下次有定論就清掉。狀態未知不等於已驗過，故也不動
    ``gov_pdf_url_checked_at``，下一輪會立刻重驗。
    """
    now = now or datetime.now().isoformat()
    if outcome == 'error':
        entry['gov_pdf_url_probe_error_at'] = now
        return
    prev = entry.get('gov_pdf_url_status')
    entry['gov_pdf_url_status'] = outcome
    if checked_at:
        entry['gov_pdf_url_checked_at'] = checked_at
    entry.pop('gov_pdf_url_probe_error_at', None)
    if prev == '404' and outcome == 'alive':
        entry['gov_pdf_url_revived_at'] = checked_at or now


RECHECK_DEAD_AFTER_DAYS = 7      # 已標 404 的資料夾每幾個**日曆日**重驗一次


def _due_for_recheck(prior: dict, now: datetime) -> bool:
    """已標 404 的是否該重驗。沒有時間戳（舊資料）一律重驗一次，先把基準補上。

    判準是**日曆日**，不是「滿 168 小時」：時間戳是探測完才寫的，下一輪走到這裡
    的時刻每週飄動幾十秒，用小時數比較會變成每週擲一次硬幣——2026-10-15 就差
    38 秒沒到期、14 案整批被跳過一輪。規則與 dropbox 整包取用共用同一個函式，
    不各自寫一份（見 geobingan_sync/schedule.py）。
    """
    from geobingan_sync import schedule
    ts = prior.get('gov_pdf_url_checked_at')
    t = None
    if ts:
        try:
            t = datetime.fromisoformat(str(ts))
        except (TypeError, ValueError):
            t = None
        else:
            if t.tzinfo is not None:
                t = t.replace(tzinfo=None)
    return schedule.is_due_by_calendar_days(t, now, RECHECK_DEAD_AFTER_DAYS)


def fetch_source_folder_names(gov_data: dict, drive_service, prior_registry: dict = None,
                              now: datetime = None):
    """從來源 Google Drive 資料夾名稱提取建案名稱 + 順便記錄 URL 活/死狀態。

    回傳 (names, statuses, checked_at)：
      names[permit_no] = 清理後的建案名稱
      statuses[permit_no] = 'alive' / '404' / 'error'
    政府 PDF 從 2025-01-23 後沒更新，所裡面的 URL 會持續腐爛。記錄狀態
    讓週報統計表能列出，並週報後可彙整給建管處請求更新 PDF。

    statuses 是本輪的**原始探測結果**（含 error）；要不要覆寫 registry 內既有的
    狀態由 apply_url_probe() 決定——error 無定論，不得覆寫。

    回傳第三個值 checked_at[permit_no] = ISO 時間戳，只含本次**實際打過 API 且有
    定論**的，供呼叫端寫回 registry（被快取跳過的要保留舊時間戳）。

    已知 404 快取（prior_registry）：政府 PDF 凍結後仍持續列著已失效的 Drive
    資料夾，每次 build 都對這些 folder_id 空打 files().get 只為再拿一次 404，
    log 噪音隨時間累積（見 tools/cleanup_stale_folders.py）。故上次已記錄
    gov_pdf_url_status == '404' 者暫時沿用、跳過 API 呼叫、不再噴警告。

    ⚠️ 但**不是永久沿用**（2026-09-29 修正）。舊版註解寫「該 ID 不會復活」，
    這個假設是錯的：API 回 404 有兩種成因——資料夾被刪除，或**公開分享被取消**。
    後者隨時可以改回來，而我們一旦標 404 就再也不重驗，恢復永遠看不到。
    實測當時有 66 個建案被標 404，其中 38 個我方已有 PDF、合計 2,107 份，
    全都卡在這個假設上。與「沒有證據不等於健康」是同一類錯誤：把一次觀測
    當成永久事實。
    → 改為每 RECHECK_DEAD_AFTER_DAYS 天重驗一次；沒有時間戳的舊資料立刻重驗一次。

    ⚠️ 快取鍵必須綁「同一個 folder ID」，不能只綁建照號：若日後同一建照
    的 source_url 換成新的 Drive folder（新 ID），舊 404 記錄不得套用到新
    ID，否則有效的新資料夾會被永久誤跳過並錯標 404。故僅在 prior 存的
    source_url 解析出的 folder ID 與本次 fid 相同時才用快取。
    """
    print("📂 來源 2: Drive 來源資料夾名稱...")
    from googleapiclient.errors import HttpError
    prior_registry = prior_registry or {}
    now = now or datetime.now()
    names = {}
    statuses = {}
    checked_at = {}
    revived = []
    skipped_dead = 0
    for permit, info in gov_data.items():
        fid = info.get('source_folder_id')
        if not fid:
            continue
        prior = prior_registry.get(permit, {})
        prior_fid = _extract_folder_id_from_url(prior.get('source_url', ''))
        was_dead = prior.get('gov_pdf_url_status') == '404' and prior_fid == fid
        if was_dead and not _due_for_recheck(prior, now):
            # 同一 folder ID 近期已確認失效：暫時沿用，不重打 API、不噴噪音。
            statuses[permit] = '404'
            skipped_dead += 1
            continue
        try:
            folder = drive_service.files().get(
                fileId=fid, fields='name', supportsAllDrives=True
            ).execute()
            statuses[permit] = 'alive'
            checked_at[permit] = now.isoformat()
            if was_dead:
                revived.append(permit)
            raw_name = folder.get('name', '')
            clean = extract_name_from_text(raw_name)
            if clean:
                names[permit] = clean
        except HttpError as e:
            if e.resp.status == 404:
                statuses[permit] = '404'
                checked_at[permit] = now.isoformat()     # 記下重驗時間，下次才知道何時再驗
                if not was_dead:                         # 已知失效的重驗不再噴噪音
                    print(f"  ⚠️ Drive 資料夾讀取失敗 {permit}: {e}")
            else:
                # error 不寫時間戳：狀態未知不可當成已驗。且一律印出——快取當初要
                # 消除的是「重複的 404」，不是 API 故障，後者本身就該被看見。
                statuses[permit] = 'error'
                print(f"  ⚠️ Drive 資料夾讀取失敗 {permit}: {e}")
        except Exception as e:
            statuses[permit] = 'error'
            print(f"  ⚠️ Drive 資料夾讀取失敗 {permit}: {e}")

    print(f"  {len(names)} 個有名稱（狀態：alive={sum(1 for s in statuses.values() if s=='alive')}, "
          f"404={sum(1 for s in statuses.values() if s=='404')}, error={sum(1 for s in statuses.values() if s=='error')}"
          f"；跳過已知失效 {skipped_dead}）")
    if revived:
        print(f"  🔄 先前失效的來源資料夾已恢復 {len(revived)} 個：{'、'.join(revived[:5])}"
              + (" 等" if len(revived) > 5 else ""))
    return names, statuses, checked_at




def named_only(drive_names: dict) -> dict:
    """只留下真的抽到名字的那些案，給**名稱相關**的邏輯用。

    `fetch_drive_pdf_names` 現在對「有 PDF 但名字抽不出來」的案也會有一筆
    （份數不可以跟著名稱消失），所以名稱那邊不能再用 `permit in drive_names`
    當「有名字」的同義詞——直接讀 `['name']` 會把既有名稱覆寫成空字串。
    分流只做一次、擺在這裡，不靠兩個呼叫點各自記得加條件。
    """
    return {p: v for p, v in drive_names.items() if (v or {}).get('name')}


def apply_pdf_count(entry: dict, info: dict, scan_complete: bool,
                    now: str = None) -> bool:
    """把一次 Drive PDF 掃描的份數寫進 registry entry（純函式，便於測試）。

    規則同 ``apply_url_probe``：**無定論不得覆寫有定論的觀測**。翻頁中斷時這一輪
    的份數只是下限，寧可留著上一輪的數字、另記 ``pdf_count_scan_error_at`` 讓
    「這輪沒數完」看得見；下一輪數完就寫數字並清掉標記。

    呼叫條件是「這案在本輪掃描範圍內」（見 `fetch_drive_pdf_names` 的鍵）。
    不在範圍內就整個不呼叫——那是沒量過，既有數字與標記都不可以動。

    份數本身與「名稱抽不出來」無關：2026-10-14 有 41 案來源明明有 PDF、registry
    卻連 ``pdf_count`` 欄位都沒有，因為份數被放在名稱那個條件底下一起消失，
    下游再把「沒有欄位」讀成 0 份。

    回傳有沒有改動 entry。
    """
    if scan_complete:
        count = int(info.get('pdf_count', 0))
        changed = entry.get('pdf_count') != count
        entry['pdf_count'] = count
        if entry.pop('pdf_count_scan_error_at', None) is not None:
            changed = True
        return changed
    if entry.get('pdf_count_scan_error_at'):
        return False
    entry['pdf_count_scan_error_at'] = now or datetime.now().isoformat()
    return True


# ==================== 來源 3: Drive PDF 檔名 ====================
def fetch_drive_pdf_names(drive_service) -> Tuple[Dict[str, dict], bool]:
    """批次掃描 Shared Drive 所有 PDF，回傳 `(每案的名稱與份數, 掃描是否完整)`。

    鍵是**本輪掃描範圍**：在共用雲端硬碟有資料夾的建照，含 0 份的那些。合併層
    靠這個範圍分辨「掃完了、這案 0 份」（要歸零）與「這案沒有資料夾」（沒量過、
    不可以動）。回傳的每一筆都有 `pdf_count`；`name` 抽不出來時是空字串。
    **份數不可以跟著名稱一起消失**：2026-10-14 發現 41 案來源明明有 PDF、registry 卻連
    `pdf_count` 欄位都沒有，因為整筆都被放在「名字抽得出來」那個條件底下，
    而下游把「沒有欄位」讀成 0 份，最後變成對外說「資料夾開著但裡面沒東西」。

    第二個回傳值是「這次翻頁有沒有翻完」。翻頁中斷時 `pdf_count` 只是下限，
    呼叫端必須當成未取得、不可覆寫既有數字（同 `apply_url_probe` 的規則：
    無定論不得覆寫有定論的觀測）。
    """
    print("📁 來源 3: Drive PDF 檔名...")

    from geobingan_sync.drive_utils import list_top_level_folders, list_all_subfolders, build_folder_resolver

    # 頂層資料夾 ID → 建照號碼
    raw_folders = list_top_level_folders(drive_service, SHARED_DRIVE_ID)
    folders = {}
    for f in raw_folders:
        norm = normalize_permit(f['name'])
        if norm:
            folders[f['id']] = norm

    # 子資料夾層級解析
    all_subfolders = list_all_subfolders(drive_service, SHARED_DRIVE_ID)
    resolve_permit = build_folder_resolver(folders, all_subfolders)
    for fid in all_subfolders:
        p = resolve_permit(fid)
        if p:
            folders[fid] = p
    print(f"  含子資料夾共 {len(folders)} 個資料夾對應")

    # 批次掃描所有 PDF
    permit_files = {}  # permit → [filenames]
    complete = True
    page_token = None
    while True:
        try:
            # 型別或副檔名任一符合就撈，本機再用共用判定定案：`pdf_count` 是
            # 「這案有幾份報告在收」的依據，和上傳端必須是同一個定義
            # （#116 review P1）。
            results = drive_service.files().list(
                q=("(mimeType='application/pdf' or name contains '.pdf') "
                   "and trashed=false"),
                corpora='drive', driveId=SHARED_DRIVE_ID,
                includeItemsFromAllDrives=True, supportsAllDrives=True,
                fields='nextPageToken, files(name, mimeType, parents)',
                pageSize=1000, pageToken=page_token
            ).execute()
            for f in results.get('files', []):
                if not is_uploadable_pdf(f.get('name', ''), f.get('mimeType', '')):
                    continue
                parents = f.get('parents', [])
                if parents:
                    permit = folders.get(parents[0])
                    if permit:
                        if permit not in permit_files:
                            permit_files[permit] = []
                        permit_files[permit].append(f['name'])
            page_token = results.get('nextPageToken')
            if not page_token:
                break
        except Exception as e:
            print(f"  ⚠️ PDF 掃描中斷: {e}（本輪份數只是下限，不寫進 registry）")
            complete = False
            break

    # 從檔名提取名稱（投票制：最常出現的名稱）
    from geobingan_sync.permit_utils import extract_name_from_filename
    # 逐案的鍵是**本輪掃描範圍**（在共用雲端硬碟有資料夾的建照），不是「找到
    # PDF 的建照」。差別就是合併層能不能分辨兩件事：
    #   掃完了、這案 0 份      → 要把 registry 既有的數字歸零
    #   這案根本沒有資料夾      → 我們沒量過，不可以動它
    # 只回傳有 PDF 的那些時，前者永遠進不到合併層（`if permit in drive_names`
    # 為假），registry 會永遠留著舊數字；純函式測試涵蓋了規則卻測不到接線，
    # 那正是 #118 review 的 P1。
    names = {}
    for permit in sorted(set(folders.values())):
        files = permit_files.get(permit, [])
        counts = Counter()
        for fn in files:
            name = extract_name_from_filename(fn)
            if name:
                counts[name] += 1
        # 名稱抽不出來只影響名稱。份數是獨立量到的事實，一定要帶回去。
        names[permit] = {
            'name': counts.most_common(1)[0][0] if counts else '',
            'pdf_count': len(files),
        }

    named = sum(1 for v in names.values() if v['name'])
    print(f"  {named} 個有名稱、{len(names)} 個在本輪掃描範圍"
          f"（其中 {len(permit_files)} 個有 PDF）")
    return names, complete


# ==================== 來源 4: API construction-projects ====================
def fetch_api_projects() -> Tuple[list, Optional[str]]:
    """從 API 取得所有 construction-projects。

    回 `(專案清單, 問題)`；問題是 `None` 代表**這一輪完整取得**。分頁中途碰到非 200
    會停在那裡，拿到的是「前幾頁」——回報出去，不要讓呼叫端以為那就是全部（Q-232）。
    """
    print("🌐 來源 4: API construction-projects...")
    token = get_api_token()
    headers = {'Authorization': f'Bearer {token}', 'X-Current-Group': GROUP_ID}

    all_projects = []
    problem = None
    page = 1
    while True:
        r = _session.get(
            f'https://riskmap.today/api/groups/{GROUP_ID}/construction-projects/?page={page}&page_size=100',
            headers=headers, timeout=15
        )
        if r.status_code != 200:
            problem = f'HTTP {r.status_code}（停在第 {page} 頁）'
            print(f"  ⚠️ {problem}")
            break
        data = r.json()
        all_projects.extend(data.get('results', []))
        if not data.get('next'):
            break
        page += 1

    print(f"  {len(all_projects)} 筆")
    return all_projects, problem


# ==================== 來源 5: API reports (橋樑) ====================
def fetch_api_report_categories() -> Tuple[Dict[str, str], Optional[str]]:
    """從 API reports 的 file_name 建立 category → permit 的橋樑。

    回 `(橋樑, 問題)`；問題是 `None` 代表這一輪完整取得（Q-232）。
    """
    print("📡 來源 5: API construction-reports（建立橋樑）...")
    token = get_api_token()
    headers = {'Authorization': f'Bearer {token}'}

    # 分頁取得所有 reports
    all_reports = []
    problem = None
    page = 1
    auth_retries = 0
    while True:
        r = _session.get(
            f'https://riskmap.today/api/reports/construction-reports/?group_id={GROUP_ID}&page={page}&page_size=100',
            headers=headers, timeout=30
        )
        if r.status_code == 401:
            auth_retries += 1
            if auth_retries > 2:
                problem = f'401 重試超過上限（停在第 {page} 頁）'
                print(f"  ❌ {problem}")
                break
            token = get_api_token()
            headers = {'Authorization': f'Bearer {token}'}
            continue
        auth_retries = 0
        if r.status_code != 200:
            problem = f'HTTP {r.status_code}（停在第 {page} 頁）'
            print(f"  ⚠️ {problem}")
            break
        data = r.json()
        results = data.get('results', [])
        if not results:
            break
        all_reports.extend(results)
        if not data.get('next'):
            break
        page += 1
        if page % 50 == 0:
            print(f"    第 {page} 頁...")

    print(f"  {len(all_reports)} 筆報告")

    # 從 file_name 提取建照號碼
    permit_from_reports = {}  # file_name → permit
    for report in all_reports:
        fn = report.get('file_name') or ''
        m = re.search(r'(\d{2,3}建字第\d{3,5}號)', fn)
        if m:
            permit_from_reports[fn] = normalize_permit(m.group(1))

    print(f"  {len(permit_from_reports)} 個可對應建照")
    return permit_from_reports, problem


# ==================== 來源 6: API construction-alerts（即時） ====================
def fetch_live_alerts() -> Tuple[Dict[str, list], Optional[str]]:
    """從 API 取得即時警示資料（取代靜態 alert_data.csv）。

    回 `(依建案分組的警示, 問題)`；問題是 `None` 代表這一輪完整取得。

    這一個最要緊：`build_registry()` 每輪會先清掉每筆的 `live_alerts` 再重填，所以
    這裡回空字典等於把「沒取到」寫成「沒有告警」（Q-232）。原本 `except` 之後就
    `return {}`，連呼叫端都不知道發生過事。
    """
    print("🚨 來源 6: API construction-alerts（即時）...")
    token = get_api_token()
    headers = {'Authorization': f'Bearer {token}', 'X-Current-Group': GROUP_ID}

    try:
        r = _session.get(
            f'https://riskmap.today/api/groups/{GROUP_ID}/construction-alerts/',
            headers=headers, timeout=15
        )
        if r.status_code != 200:
            print(f"  API 錯誤: {r.status_code}")
            return {}, f'HTTP {r.status_code}'

        data = r.json()
        summary = data.get('summary', {})
        alerts = data.get('alerts', [])

        print(f"  危險: {summary.get('danger', 0)}, 警戒: {summary.get('warning', 0)}")
        print(f"  共 {len(alerts)} 筆警示")

        # 按 project 分組
        by_project = {}  # project_name → [alerts]
        for alert in alerts:
            project = alert.get('project', '')
            if project:
                if project not in by_project:
                    by_project[project] = []
                by_project[project].append({
                    'level': alert.get('level', ''),
                    'tone': alert.get('tone', ''),
                    'detail': alert.get('detail', ''),
                    'date': alert.get('updatedAt', ''),
                    'sensor': alert.get('sensor', ''),
                })

        return by_project, None

    except Exception as e:                                          # noqa: BLE001
        print(f"  錯誤: {e}")
        return {}, f'{type(e).__name__}: {e}'


# ==================== 主程式：交叉比對 ====================
def build_registry(city: dict = None):
    if city:
        global SHARED_DRIVE_ID, GROUP_ID
        SHARED_DRIVE_ID = city.get('shared_drive_id') or SHARED_DRIVE_ID
        GROUP_ID = city.get('group_id') or GROUP_ID
    city_name = city.get('name', '') if city else ''
    print("=" * 60)
    print(f"🔍 建案交叉比對工具{f' ({city_name})' if city_name else ''}")
    print("=" * 60)

    # 初始化 Drive
    creds = service_account.Credentials.from_service_account_file(
        SERVICE_ACCOUNT_FILE, scopes=['https://www.googleapis.com/auth/drive.readonly'])
    drive_service = build('drive', 'v3', credentials=creds)

    # 載入現有 registry
    registry = load_existing_registry()
    print(f"現有 registry: {len(registry)} 筆\n")
    # 先留存上一輪的來源資料夾狀態，稍後偵測「本來活著、這次 404」（資料流失訊號）
    prior_url_statuses = {p: e.get('gov_pdf_url_status') for p, e in registry.items()}

    # 取得所有來源
    gov_data, gov_membership = fetch_gov_pdf_data(city=city)
    source_names, gov_url_statuses, gov_url_checked_at = fetch_source_folder_names(
        gov_data, drive_service, prior_registry=registry)
    drive_names, drive_scan_complete = fetch_drive_pdf_names(drive_service)
    # 份數看 drive_names（每案都有），名稱只看 drive_named（有抽到名字的）
    drive_named = named_only(drive_names)
    api_projects, projects_problem = fetch_api_projects()
    report_permits, reports_problem = fetch_api_report_categories()
    live_alerts, alerts_problem = fetch_live_alerts()

    # 🔴 Q-232：**有來源沒取完整就不要發布。**這裡是最後一個「還沒動到產物」的
    # 位置——六個來源都抓完、任何寫檔都還沒發生。理由見 `SourceIncomplete`。
    incomplete = [f'來源 4（API construction-projects）：{projects_problem}'
                  if projects_problem else None,
                  f'來源 5（API construction-reports）：{reports_problem}'
                  if reports_problem else None,
                  f'來源 6（API construction-alerts）：{alerts_problem}'
                  if alerts_problem else None]
    incomplete = [x for x in incomplete if x]
    if incomplete:
        raise SourceIncomplete(
            '；'.join(incomplete)
            + f'。這一輪不發布 registry（保留上一輪那份 {len(registry)} 筆的完整資料），'
              '因為重建會把每筆的 live_alerts 清掉重填，沒取到就會變成「沒有告警」')

    # 建立 API project 關鍵字索引（用於模糊匹配，去重相似名稱）
    api_project_index = {}  # keyword → project info
    for p in api_projects:
        name = p.get('project_name', '')
        if not name:
            continue
        # 去重：如果已有名稱是此名稱的子字串（或反過來），跳過較短的
        skip = False
        to_remove = []
        for existing_name in api_project_index:
            if name in existing_name:
                skip = True  # 已有更完整的名稱
                break
            if existing_name in name:
                to_remove.append(existing_name)  # 新名稱更完整，移除舊的
        for rm in to_remove:
            del api_project_index[rm]
        if skip:
            continue
        alert = p.get('alert_status', {})
        api_project_index[name] = {
            'address': p.get('location_address', ''),
            'stage': p.get('stage', ''),
            'sensors': p.get('sensor_count', 0),
            'coordinates': p.get('construction_coordinates'),
            'alert_label': alert.get('label', '') if isinstance(alert, dict) else '',
            'alert_tone': alert.get('tone', '') if isinstance(alert, dict) else '',
            'alert_message': alert.get('message', '') if isinstance(alert, dict) else '',
            'alert_date': alert.get('report_date', '') if isinstance(alert, dict) else '',
        }
    print(f"  去重後 {len(api_project_index)} 個唯一 project")

    # 所有已知的建照號碼
    all_permits = set(gov_data.keys())
    for permit in drive_names:
        all_permits.add(permit)

    print(f"\n{'=' * 60}")
    print(f"🔄 開始交叉比對 {len(all_permits)} 個建照...")
    print(f"{'=' * 60}\n")

    generic_name_pat = re.compile(r'^(監測報告?|監測報表?|監測$|安全觀測|安全監測|觀測報告|觀測數據|工地監測|工地$|報告$|報表$|告示牌|基地觀測系統|建號\d)')
    updated = 0
    for permit in sorted(all_permits):
        entry = registry.get(permit, {})
        changed = False
        # 每次重新比對時清除舊的 live_alerts（避免殘留錯誤匹配）
        if 'live_alerts' in entry:
            del entry['live_alerts']
            changed = True

        # 優先順序合併名稱（短名稱/通用名稱也可被更好的名稱覆蓋）
        current_name = entry.get('name', '')
        current_source = entry.get('name_source', '')
        is_poor_name = (
            not current_name or
            len(current_name) <= 3 or
            generic_name_pat.match(current_name) if current_name else True
        )
        # 手動確認和 alert_csv 不覆蓋
        is_protected = current_source in ('manual', 'alert_csv')

        if not is_protected:
            # 來源 3: Drive PDF 檔名（優先於 source_folder）
            if permit in drive_named:
                drive_name = drive_named[permit]['name']
                if is_poor_name or (current_source == 'source_folder' and len(drive_name) > len(current_name)):
                    entry['name'] = drive_name
                    entry['name_source'] = 'drive_pdf'
                    changed = True

            # 來源 2: 來源資料夾（補充用）
            if not entry.get('name') and permit in source_names:
                entry['name'] = source_names[permit]
                entry['name_source'] = 'source_folder'
                changed = True

        # 合併 Drive 資料
        if permit in drive_names:
            if apply_pdf_count(entry, drive_names[permit], drive_scan_complete):
                changed = True

        # 合併 API 資料（用檔名關鍵字匹配）
        if not entry.get('address') and permit in drive_named:
            drive_name = drive_named[permit]['name']
            matched_api = None

            for api_name, api_info in api_project_index.items():
                # 方法 1: 完整子字串匹配（4+ 字）
                if len(drive_name) >= 4 and drive_name in api_name:
                    matched_api = (api_name, api_info)
                    break
                api_clean = extract_name_from_text(api_name)
                if len(api_clean) >= 4 and api_clean in drive_name:
                    matched_api = (api_name, api_info)
                    break

            # 方法 2: 滑動視窗匹配（3+ 字，唯一匹配）
            if not matched_api:
                drive_cjk = re.sub(r'[^\u4e00-\u9fff]', '', re.sub(r'(安全觀測|監測報表?|觀測報告|觀測數據|報告|報表|數據)', '', drive_name))
                for flen in range(min(6, len(drive_cjk)), 2, -1):
                    found = False
                    for start in range(len(drive_cjk) - flen + 1):
                        sub = drive_cjk[start:start + flen]
                        matches = [(n, i) for n, i in api_project_index.items() if sub in n]
                        if len(matches) == 1:
                            matched_api = matches[0]
                            found = True
                            break
                    if found:
                        break

            if matched_api:
                api_name, api_info = matched_api
                entry['address'] = api_info['address']
                entry['stage'] = api_info['stage']
                entry['sensors'] = api_info['sensors']
                entry['alert_label'] = api_info['alert_label']
                entry['alert_tone'] = api_info['alert_tone']
                entry['alert_message'] = api_info['alert_message']
                entry['alert_date'] = api_info['alert_date']
                entry['api_match'] = api_name
                # API 名稱優先於 drive_pdf 和 source_folder（除非手動確認或 alert_csv）
                generic_name = re.compile(r'^(監測報告|監測報表|安全觀測報告書?|安全監測系統|觀測報告|觀測數據|工地監測數據)')
                should_replace = (
                    not entry.get('name') or
                    entry.get('name_source') in ('drive_pdf', 'source_folder') or
                    generic_name.match(entry.get('name', ''))
                )
                if should_replace:
                    api_clean = extract_name_from_text(api_name)
                    if api_clean:
                        entry['name'] = api_clean
                        entry['name_source'] = 'api_match'
                changed = True

        # 合併即時警示資料（用名稱匹配，含 api_match）
        # 通用名稱不可用於警示匹配（會造成誤配）
        generic_alert = re.compile(r'^(監測報告?|監測報表?|監測$|安全觀測報告書?|安全監測系統|觀測報告|觀測數據|工地監測數據)')
        if entry.get('name') or entry.get('api_match'):
            names_to_try = [n for n in [entry.get('api_match', ''), entry.get('name', '')] if n and not generic_alert.match(n)]
            for alert_project, alert_list in live_alerts.items():
                matched_alert = False
                for try_name in names_to_try:
                    if not try_name:
                        continue
                    # 完整子字串匹配
                    if (len(try_name) >= 3 and try_name in alert_project) or \
                       (len(alert_project) >= 3 and alert_project in try_name):
                        matched_alert = True
                        break
                    # 滑動視窗匹配（3+ 字，唯一匹配）
                    cjk = re.sub(r'[^\u4e00-\u9fff]', '', re.sub(r'(安全觀測|監測|觀測|報告|報表|數據|新建工程|工程)', '', try_name))
                    for flen in range(min(5, len(cjk)), 2, -1):
                        for start in range(len(cjk) - flen + 1):
                            sub = cjk[start:start + flen]
                            alert_matches = [ap for ap in live_alerts.keys() if sub in ap]
                            if len(alert_matches) == 1 and sub in alert_project:
                                matched_alert = True
                                break
                        if matched_alert:
                            break
                    if matched_alert:
                        break
                if matched_alert:
                    danger = sum(1 for a in alert_list if a['tone'] == 'danger')
                    warning = sum(1 for a in alert_list if a['tone'] == 'warning')
                    latest_date = max((a['date'] for a in alert_list if a['date']), default='')
                    entry['live_alerts'] = {
                        'danger': danger,
                        'warning': warning,
                        'total': len(alert_list),
                        'latest_date': latest_date,
                        'details': [a['detail'] for a in alert_list[:3]],
                    }
                    if not changed:
                        changed = True
                    break

        # 合併來源 URL + URL 活/死狀態（政府 PDF 凍結後 URL 持續腐爛，做列管）
        if permit in gov_data:
            entry['source_url'] = gov_data[permit].get('source_url', '')
        if permit in gov_url_statuses:
            # 時間戳只在本次實際打過 API 且有定論時才給；被快取跳過的要保留舊值，
            # 否則永遠不會到期、又變回「永久失效」。
            apply_url_probe(entry, gov_url_statuses[permit],
                            checked_at=gov_url_checked_at.get(permit))

        if changed:
            updated += 1

        entry['updated_at'] = datetime.now().isoformat()
        registry[permit] = entry

    # 名稱優化：有 api_match 的建案，用 API 名稱取代通用/較差的名稱
    generic_name_pat = re.compile(r'^(監測報告?|監測報表?|監測$|安全觀測|安全監測|觀測報告|觀測數據|工地監測|工地$|報告$|報表$|告示牌|基地觀測系統|建號\d)')
    name_upgraded = 0
    for permit, entry in registry.items():
        api_match = entry.get('api_match', '')
        if not api_match:
            continue
        current_name = entry.get('name', '')
        current_source = entry.get('name_source', '')
        # 手動確認和 alert_csv 的名稱不覆蓋
        if current_source in ('manual', 'alert_csv'):
            continue
        # 以下情況用 API 名稱覆蓋
        should_upgrade = (
            not current_name or
            len(current_name) <= 3 or
            generic_name_pat.match(current_name) or
            current_source in ('drive_pdf', 'source_folder')
        )
        if should_upgrade:
            api_clean = extract_name_from_text(api_match)
            if api_clean and api_clean != current_name:
                entry['name'] = api_clean
                entry['name_source'] = 'api_match'
                name_upgraded += 1
    # 名稱清理：去除所有名稱中的壞模式（不論是否有 api_match）
    bad_suffix = re.compile(r'[-_\s]*(初始?值|_compressed|日報表).*$')
    bad_prefix = re.compile(r'^(P-\s*|\d+\.\s*)')
    name_cleaned = 0
    for permit, entry in registry.items():
        name = entry.get('name', '')
        if not name or entry.get('name_source') == 'manual':
            continue
        cleaned = bad_suffix.sub('', name)
        cleaned = bad_prefix.sub('', cleaned)
        cleaned = cleaned.strip(' -_')
        if cleaned != name and len(cleaned) >= 2:
            entry['name'] = cleaned
            name_cleaned += 1
        elif generic_name_pat.match(name) and not entry.get('api_match'):
            # 無法修的通用名稱 → 清空，讓報告顯示空白而不是垃圾
            entry['name'] = ''
            entry['name_source'] = ''
            name_cleaned += 1
    if name_cleaned:
        print(f"  名稱清理: {name_cleaned} 個建案名稱已修正或清空")

    if name_upgraded:
        print(f"  名稱優化: {name_upgraded} 個建案改用 API 名稱")

    # 統計
    has_name = sum(1 for e in registry.values() if e.get('name'))
    has_address = sum(1 for e in registry.values() if e.get('address'))
    has_stage = sum(1 for e in registry.values() if e.get('stage'))
    has_api = sum(1 for e in registry.values() if e.get('api_match'))

    print(f"\n{'=' * 60}")
    print(f"📊 比對結果")
    print(f"{'=' * 60}")
    print(f"  總建照數: {len(registry)}")
    print(f"  有名稱: {has_name} ({has_name * 100 // len(registry)}%)")
    print(f"  有地址: {has_address}")
    print(f"  有施工階段: {has_stage}")
    print(f"  有 API 匹配: {has_api}")
    print(f"  本次更新: {updated}")

    # 名稱來源分布
    source_counts = Counter(e.get('name_source', 'none') for e in registry.values())
    print(f"\n  名稱來源分布:")
    for src, count in source_counts.most_common():
        print(f"    {src}: {count}")

    # 儲存：先持久化「由活轉死」事件，成功後才提交 registry（fail-closed，見函式說明）
    commit_registry_with_deaths(registry, prior_url_statuses)
    print(f"\n✅ 已儲存到 {REGISTRY_FILE}")

    # 列管 PDF URL 失效清單 — 給建管處請求更新政府 PDF 用
    # 本輪清單成員是記憶體裡現成的事實，不用再落一份檔
    # 清單成員交 `permits_in_list`，不是 `gov_data` 的鍵：後者少了「在清單上但這輪
    # 沒解析出連結」的案，那些案會被判成「已離開清單」（#119 review 第二輪）。
    # 連「完不完整」一起交（ListMembership），部分抽頁時不下「已離開」的結論。
    _write_url_404_csv(registry, gov_membership)


FOLDER_DEATHS_FILE = './state/folder_deaths.json'


def detect_folder_deaths(prior_statuses: dict, registry: dict) -> list:
    """找出「上一輪明確 alive、這一輪 404」的建案（純函式，便於測試）。

    只認 alive→404 這個轉變：
    - 首次出現就 404（prior 無紀錄）不算——那是既有的歷史失效，不是新的資料流失。
    - error→404 不算——error 可能只是暫時性 API 失敗。
    對應 111建字第0311號 事故：253 份監測報告的來源資料夾被刪、數月後才發現。

    ⚠️ 「error→404 不算」本身曾是個漏洞：舊版會把 error 寫進 registry，於是
    alive → error → 404 這條路上 prior 已經是 error，真正的失效就靜悄悄漏掉。
    2026-09-29 起 apply_url_probe() 不再讓 error 覆寫有定論的狀態，prior 會
    保留 alive，這條路因此能被認出來。下面這條規則改為純粹的防禦性保留，
    對付舊 registry 裡殘留的 error。
    """
    deaths = []
    for permit, info in sorted(registry.items()):
        if info.get('gov_pdf_url_status') != '404':
            continue
        if prior_statuses.get(permit) != 'alive':
            continue
        deaths.append({
            'permit': permit,
            'name': info.get('name') or info.get('api_match', ''),
            'pdf_count': info.get('pdf_count', 0),
            'source_url': info.get('source_url') or info.get('source_url_removed', ''),
        })
    return deaths


def _atomic_write_json(path: str, data, label: str):
    """PID 暫存檔 + os.replace 原子寫入，避免中斷留下半份 JSON。"""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


def _death_key(d: dict) -> tuple:
    """事件去重鍵：同一建案 + 同一來源連結 = 同一次失效。**刻意不含日期**。

    排程每日執行，所以「death 已寫、registry 提交失敗」的重試必然發生在隔天；
    鍵裡若含 detected，隔日重跑會被當成新事件再 append，去重只在同一天有效
    （review P2）。同一個 Drive folder 一旦 404 就是永久失效，隔天再偵測到仍是
    同一次 transition。若該建案日後換成新的 folder URL 又失效，URL 不同會自然
    形成新事件。

    取捨：同一 folder ID 被刪除→還原→再刪除會被視為同一次（去重掉）。已刪除的
    Drive 資料夾實務上不會以相同 ID 復活，而每日重複告警的噪音代價更高。
    """
    return (d.get('permit'), d.get('source_url', ''))


def append_folder_deaths(deaths: list, deaths_file: str = None, now=None) -> list:
    """把新失效附加到 folder_deaths.json（原子寫入）。失敗一律 raise，不吞例外。

    以 (permit, source_url) 去重（不含日期，見 _death_key）：death 已寫入但 registry
    提交失敗時，下一輪（通常是隔天）prior 仍是 alive、會再次偵測到同一次死亡；
    沒有去重就會累積重複事件、讓 health_check 誇大失效數與受影響 PDF 數。

    讀到損毀 JSON 時 raise 而非重置成空陣列——靜默重置會把歷史失效紀錄整份丟掉，
    正是這個功能要防的「無聲流失」。

    Returns: 實際新增（未被去重掉）的事件清單。
    """
    from datetime import datetime as _dt
    path = deaths_file or FOLDER_DEATHS_FILE
    now = now or _dt.now()
    try:
        with open(path, encoding='utf-8') as f:
            log = json.load(f)
        if not isinstance(log, dict):
            raise ValueError('folder_deaths.json 內容不是物件')
    except FileNotFoundError:
        log = {'deaths': []}
    except json.JSONDecodeError as e:
        raise ValueError(f'folder_deaths.json 損毀（拒絕覆寫以免丟失歷史紀錄）: {e}')

    today = now.strftime('%Y-%m-%d')
    existing = {_death_key(d) for d in (log.get('deaths') or [])}
    appended = []
    for raw in deaths:
        d = dict(raw)
        d['detected'] = today
        key = _death_key(d)
        if key in existing:
            continue
        existing.add(key)
        appended.append(d)
    if appended:
        log['deaths'] = (log.get('deaths') or []) + appended
        _atomic_write_json(path, log, 'folder_deaths')
    return appended


def commit_registry_with_deaths(registry: dict, prior_statuses: dict,
                                registry_file: str = None, deaths_file: str = None,
                                now=None) -> list:
    """先持久化「由活轉死」事件，成功後才提交 registry（fail-closed）。

    順序很關鍵（review P1）：若先寫 registry、後記 death，中間中斷或記錄失敗時
    registry 已把該建案存成 404，下一輪讀到的 prior 就是 404，而 detect 只認
    alive→404——這次死亡將**永遠**偵測不到，正好破壞本功能要防的無聲流失。
    因此 death 寫入失敗就不提交 registry：下一輪 prior 仍是 alive，可重新偵測。
    反向的情況（death 寫入成功、registry 提交失敗）由 append_folder_deaths 的
    事件去重吸收，重跑不會累積重複事件。

    Returns: 本輪實際新增的失效事件（重跑時為空）。
    """
    reg_path = registry_file or REGISTRY_FILE
    deaths = detect_folder_deaths(prior_statuses, registry)
    appended = []
    if deaths:
        # 失敗 raise → 不寫 registry；重跑時同一事件會被去重，不重複累積
        appended = append_folder_deaths(deaths, deaths_file=deaths_file, now=now)
        if appended:
            total_pdfs = sum(d.get('pdf_count', 0) for d in appended)
            print(f"\n🔴 來源資料夾新失效 {len(appended)} 個（影響約 {total_pdfs} 份 PDF）：")
            for d in appended[:5]:
                print(f"    {d['permit']} {d.get('name', '')}（{d.get('pdf_count', 0)} 份）")
    _atomic_write_json(reg_path, registry, 'registry')
    # 發布收據：這是「步驟 2.5 這一輪有沒有重新發布過」的唯一證據，由發布的人
    # 自己寫下，不從 registry 的內容反推（三版錨點的歷史見
    # permit_registry.write_receipt 的註解）。寫不出來不該把成功的提交變成失敗
    # ——registry 已經原子換上去了——但也不可以無聲：收據沒前進的話，這一輪會被
    # 判成「自稱成功卻沒確認到新版本」，計數維持原值而不是歸零。
    try:
        permit_registry.write_receipt(registry_path=reg_path,
                                      permits=len(registry), now=now)
    except Exception as e:                                          # noqa: BLE001
        print(f"⚠️  發布收據寫不出來（{type(e).__name__}: {e}）"
              f"——健檢的「名稱比對」這輪無法確認 registry 有沒有重新發布")
    return appended


#: 「本輪仍在市府清單」的第三態。空的 gov_permits 代表**這輪沒有取到清單**
#: （上游 PDF 改版、解析器回歸、網路失敗都會長成零筆），不是「清單上一個都沒有」。
#: 量不到就不可以寫成「全部離開清單」——那是把量測失敗偽裝成結論，而這張表正是
#: 為了不再把兩種狀況混在一起才分欄的（#119 review P1）。
#: 第二種「量不到」：PDF 只抽到部分頁面（`ListMembership.complete` 為 False）。
#: 那時候集合是下限，**在裡面的仍判「是」、不在裡面的只能記未取得**。
LIST_UNKNOWN = '未取得'


def url_404_rows(registry: dict, membership: 'ListMembership') -> list:
    """把列管表的內容算出來（純函式，便於測試）。

    **兩種 404 必須分開**（2026-10-14）：
    - 本輪市府清單上還掛著這個死連結 → 建管處那邊真的有東西要更新。
    - 本輪清單上已經沒有這案 → 我們的 404 是舊判決，同步也不會再走訪它
      （走訪範圍同樣來自那份清單），拿去請對方更新沒有意義；要查的是它為什麼
      離開清單。

    混成同一張表的後果我自己踩過：47 筆被當成同一件事，對外講出了錯的案數。
    實際上 14 筆仍在清單上、33 筆已經離開。

    `最後重驗日` 用逐案的 `gov_pdf_url_checked_at`，不是輸出當天。舊版把每一列
    都寫成當天日期，於是「哪一批是什麼時候確認失效的」被整張表抹平（檔案裡
    47 筆全是同一天），而那正是回頭對帳時唯一能分辨批次的線索。

    仍在清單上的排前面——那才是這張表要處理的部分。

    `membership` 要給 `ListMembership`（`fetch_gov_pdf_data` 的第二個回傳值），
    不是「解析出連結的案」、也不是裸 set——後者少掉的那些會被誤判成「已離開清單」。
    型別擋在這裡，不靠呼叫點自律：裸 set 一進來就會被當成「完整清單」。

    沒取到清單（空集合）或只抽到部分頁面，都整欄記 `未取得`（見 `LIST_UNKNOWN`）；
    但**在集合裡的照樣判「是」**——部分抽頁時找到的那些案，確實在清單上。
    """
    if not isinstance(membership, ListMembership):
        raise TypeError(
            '清單成員要用 ListMembership（成員＋這份名單完不完整）傳進來，收到 '
            f'{type(membership).__name__}。裸集合會被當成完整清單，而部分抽頁的'
            '集合只是下限，拿它判「已離開清單」就是誤判')
    conclusive = membership.conclusive
    rows = []
    for permit, info in sorted(registry.items()):
        if info.get('gov_pdf_url_status') != '404':
            continue
        url = info.get('source_url') or info.get('source_url_removed', '')
        fid = ''
        if 'folders/' in url:
            fid = url.split('folders/')[1].split('?')[0].split('/')[0]
        name = info.get('name') or info.get('api_match', '')
        checked = (info.get('gov_pdf_url_checked_at') or '')[:10] or '無紀錄'
        if permit in membership.permits:
            listed = '是'              # 找到就是找到，不受完整性影響
        else:
            listed = '否' if conclusive else LIST_UNKNOWN
        rows.append([permit, name, fid, url, listed, checked])
    rows.sort(key=lambda r: (r[4] != '是', r[0]))
    return rows


def _write_url_404_csv(registry: dict, membership: 'ListMembership',
                       out_path: str = './state/gov_pdf_url_404.csv'):
    """輸出失效 URL 列管表。

    人工流程：每週 sync 後可直接拿這個檔案附件給建管處請求更新 PDF——但只有
    「本輪仍在市府清單」那幾列才是對方要更新的，分欄的理由見 `url_404_rows`。
    """
    import csv
    from datetime import datetime
    rows = url_404_rows(registry, membership)
    today = datetime.now().strftime('%Y-%m-%d')
    still = sum(1 for r in rows if r[4] == '是')
    unknown = len(rows) - still - sum(1 for r in rows if r[4] == '否')
    if not membership.permits:
        # 無聲降級＝把誤判偷偷帶回來。這一行要在日誌裡看得見。
        print('  ⚠️ 本輪沒有取到市府清單，列管表的「本輪仍在市府清單」'
              f'一欄全部記 {LIST_UNKNOWN}（不是「已離開」）')
        summary = f'共 {len(rows)} 筆：本輪未取到市府清單，無法判斷是否仍在清單'
    elif not membership.complete:
        # 部分抽頁：找到的那些照樣算「仍在清單」，其餘只能說不知道。
        print(f'  ⚠️ 本輪清單只抽到部分頁面（{membership.detail or "未記錄"}），'
              f'列管表只標出仍在清單的 {still} 筆，其餘 {unknown} 筆記 {LIST_UNKNOWN}')
        summary = (f'共 {len(rows)} 筆：仍在清單 {still} 筆；其餘 {unknown} 筆因本輪'
                   f'清單抽頁不完整（{membership.detail or "未記錄"}）無法判斷')
    else:
        summary = (f'共 {len(rows)} 筆：仍在清單 {still} 筆、'
                   f'已離開清單 {len(rows) - still} 筆')
    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['建照字號', '建案名稱', '失效 folder_id', '失效完整 URL',
                    '本輪仍在市府清單', '最後重驗日'])
        w.writerows(rows)
        w.writerow([])
        w.writerow([f'輸出日 {today}', summary])
    print(f"📋 失效 URL 列管表已輸出 {out_path}（{summary}）")


#: 版本與筆數的讀法住在 `geobingan_sync.permit_registry`（只用標準庫），因為
#: **健檢也要用同一份**——判準抄成兩份，產生端和消費端就會慢慢對不起來。
#: 那支不匯入 requests／google 用戶端／dotenv，健檢才不必為了讀一個 JSON 而相依
#: 整條 Google 線（Q-226，2026-12-31）。
UNKNOWN_VERSION = permit_registry.UNKNOWN_VERSION
registry_version = permit_registry.version
registry_stats = permit_registry.stats


#: 這一步的輪次帳本，和步驟 1.5 用的是**同一份**（`geobingan_sync.step_round`）。
#: pending 回頭認定、版本確定才歸零那些規則是 2026-12-29 七輪外部審查打出來的，
#: 複製第二份就一定會漂開（Q-226）。
#: 帳本實例住在 `geobingan_sync/match_ledger.py`——健檢也要用同一個，而健檢不能
#: import 這支（requests／google／dotenv）。四個判定者共用一份規則，見那支的檔頭。
_LEDGER = match_ledger.LEDGER


def begin_round(base: str = None, now=None, registry_path: str = None) -> dict:
    """進比對之前**先把這一輪記成進行中**（寫前先記）。

    和步驟 1.5 同一個理由：看門狗（`lib/watchdog.sh`）是對整個行程樹發 SIGTERM、
    寬限後 SIGKILL，**卡死被殺掉時 try/except 兩條出口一條都不會走**，計數就不會
    加——那盞燈對最該抓的那種卡死永遠不亮。
    """
    return _LEDGER.begin(base=base, now=now, version_source=registry_path,
                         extra={'permits': None, 'named': None},
                         reason='這一輪還沒跑完（行程被終止或當掉就會停在這裡）')


def record_result(ok: bool, reason=None, began_with: int = None, base: str = None,
                  now=None, registry_path: str = None, stats: dict = None,
                  published_all: bool = False) -> dict:
    """收尾：把這一輪的結論寫下來；分支見 `step_round.RoundLedger.conclude`。

    這裡的「版本」是**發布收據**的身分，由 `commit_registry_with_deaths()` 在原子
    換上 registry 之後寫下。`ok` 的意思是這一輪的 `build_registry()` 走完了；
    `published_all` 的意思是「要跑的城市都發布過了」——發布完成之後才出錯時，
    產物是新的，錯在別的地方（🔴 第四輪外部審查的第 5 項）。
    """
    return _LEDGER.conclude(ok=ok, reason=reason, began_with=began_with,
                            extra=stats or registry_stats(registry_path),
                            base=base, now=now, version_source=registry_path,
                            published_all=published_all)


def main(argv=None) -> int:
    """步驟 2.5 的進入點。**失敗要留下紀錄，不是只印一行就算了。**

    2026-12-31 之前這支沒有 `main()`：`__main__` 只是 `for city in cities:
    build_registry(city=city)`，例外直接往外拋。於是那天 `riskmap.today` 兩次
    ReadTimeout 之後，`run_weekly_sync.sh:378–380` 印一行「⚠️ 名稱比對失敗，使用
    現有 registry 繼續」就往下走，而且**到此為止**——`permit_registry.json` 停在
    12/29、整輪仍記 `success`、`sync_status` 的 `errors` 是 `None`、健檢完全沒有
    這一項、快照趨勢還印「名稱覆蓋：→ 不變」。降級是對的，降級之後失聲不對
    （Q-226）。

    回傳碼維持原樣（失敗非零），這樣 shell 那一行 ⚠️ 照常印；差別只在現在同時
    寫下了資料。
    """
    import argparse
    import traceback
    from geobingan_sync.city_config import get_cities_for_cli

    parser = argparse.ArgumentParser(description='步驟 2.5：建案名稱交叉比對')
    parser.add_argument('--city', default=None, help='City ID or "all"')
    args = parser.parse_args(argv)
    cities = get_cities_for_cli(args.city)

    carried = begin_round().get('consecutive_failures')
    # 這一輪發布了幾次＝收據序號前進了多少。**不拿版本字串前後比對**：版本在
    # 「收據和 registry 對不上」時是 UNKNOWN，而 `UNKNOWN != '7@…'` 會把「開頭讀到
    # UNKNOWN、拋例外之後讀回原本那份收據」誤判成發布過（🔴 第五輪第 1 項）。
    seq0 = permit_registry.sequence()
    done_cities = 0
    try:
        for city in cities:
            build_registry(city=city)
            done_cities += 1
    except Exception as e:                                          # noqa: BLE001
        # traceback 留著（步驟 1.5 那邊刻意不留）：那一步只包一個
        # `scan_and_save()`，型別＋訊息就足以定位；`build_registry()` 是三百多行、
        # 打三個外部來源的流程，少了 frame 就只知道「逾時」卻不知道逾時在哪一段。
        # 走 stderr，所以它不會混進 stdout 的結論行，但仍會進 log（shell 是 2>&1）。
        # 拋例外之前發布過幾次？（registry 與收據都已原子換上、之後寫 URL 404
        # CSV 才失敗，就會落在這裡。）序號兩端都要讀得到才算數。
        seq1 = permit_registry.sequence()
        published = (seq1 - seq0) if isinstance(seq0, int) \
            and isinstance(seq1, int) else 0
        published_all = published >= len(cities)
        traceback.print_exc()
        fail = record_result(False, reason=f'{type(e).__name__}: {e}',
                             began_with=carried, published_all=published_all)
        print(f"❌ 建案名稱比對失敗: {type(e).__name__}: {e}")
        if published_all:
            print("   registry 已經全部更新完才出錯（發布收據有前進），"
                  "所以不計入「連續幾輪沒更新」；但這一步仍算失敗。")
        else:
            print(f"   registry 這輪沒有更新（連續 {fail.get('consecutive_failures')} 輪）；"
                  f"健檢的「名稱比對」連 2 輪轉 ⚠️、連 3 輪轉 ❌。")
        return 1
    done = record_result(True)
    permits, named = done.get('permits'), done.get('named')
    if isinstance(permits, int) and isinstance(named, int):
        print(f"✅ 名稱比對完成：registry {permits} 筆、其中 {named} 筆有名稱")
    else:
        print("✅ 名稱比對完成（registry 筆數未取得）")
    return 0


if __name__ == '__main__':
    sys.exit(main())
