#!/usr/bin/env python3
"""
系統健康檢查腳本

每日執行。**檢查項目以 `DEFAULT_CHECKS` 為準，這裡不抄一份清單**
（抄的那份會漂走——2026-12-14 四項隨 v2 退場移除時，這段還寫著「4. API 可用性」）。

異常時發送通知。

用法：
  python3 health_check.py          # 檢查並顯示結果
  python3 health_check.py --notify  # 異常時發送通知
"""

import os
import sys
import json
import time
import argparse
import shutil
from datetime import datetime
from pathlib import Path

# 載入設定
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dotenv import load_dotenv
load_dotenv()


#: 刻意沒有檢查。不是 `ok`（那是假綠燈），也不是問題（那會變成永遠亮著的紅燈）。
#:
#: 2026-12-14 起**暫時沒有任何檢查會回這個值**：唯一的生產者是「解析積壓」，
#: 而那一項已經隨 v2 一起拿掉。渲染與告警狀態機這一側刻意留著——它們是共用
#: 基礎設施（`alert_state` 有自己的測試），而「量不到」這個狀態一定會再出現：
#: 下一次就是「JWT Token」那一項退場的時候（理由見 `DEFAULT_CHECKS` 的註解）。
SKIP = 'skip'


def check_token():
    """檢查 JWT Token 有效期"""
    from geobingan_sync.jwt_auth import decode_jwt_payload
    refresh = os.getenv('REFRESH_TOKEN', '')
    if not refresh:
        return 'error', 'REFRESH_TOKEN 未設定'

    try:
        payload = decode_jwt_payload(refresh)
        exp = payload.get('exp', 0)
        days_left = (exp - time.time()) / 86400
        # Thresholds 假設 refresh_token lifetime = 7 天（riskmap.tw server-side）
        # 5 天 warning 給 ~5d buffer；<= 1 天升 urgent error；超 7 天的 lifetime 變更要同步調這裡
        if days_left < 0:
            return 'error', f'Refresh Token 已過期 {-days_left:.1f} 天，請立即到 riskmap.tw 重新登入取得新 refresh_token'
        elif days_left <= 1:
            return 'error', f'Refresh Token 即將過期 < {days_left*24:.0f} 小時，請立即到 riskmap.tw 重新登入取得新 refresh_token'
        elif days_left < 5:
            return 'warning', f'Refresh Token 剩餘 {days_left:.1f} 天，請盡快到 riskmap.tw 重新登入取得新 refresh_token'
        else:
            return 'ok', f'Refresh Token 剩餘 {days_left:.1f} 天'
    except Exception as e:
        return 'error', f'Token 檢查失敗: {e}'


def check_disk():
    """檢查磁碟空間"""
    usage = shutil.disk_usage('/')
    free_gb = usage.free / (1024**3)
    pct_used = usage.used / usage.total * 100
    if free_gb < 5:
        return 'warning', f'磁碟空間不足: {free_gb:.1f} GB 可用 ({pct_used:.0f}% 已用)'
    return 'ok', f'{free_gb:.1f} GB 可用'


#: 模組常數而非寫死字串，測試才擋得住（否則檢查結果會取決於本機有沒有這個檔）
SYNC_STATUS_FILE = './state/sync_status.json'
#: 雲端硬碟 PDF 清單的位置向產生端要，不在這裡抄一份（#126）。
from geobingan_sync.drive_inventory import PDF_INVENTORY_FILE      # noqa: E402
SYNC_STALE_DAYS = 10              # check_last_sync 超過這個天數才報同步停擺


def check_last_sync(path=None, now=None):
    """檢查最近一次同步狀態。

    path／now 可注入：check_unsupported_sources 會**直接呼叫這支**來判斷「同步
    停擺是否已經有人報了」，不自己複製門檻（見那支的說明）。
    """
    status_file = path or SYNC_STATUS_FILE
    if not os.path.exists(status_file):
        return 'warning', '找不到同步狀態檔案'

    try:
        with open(status_file, 'r') as f:
            data = json.load(f)
        last_run = data.get('last_run', '')
        last_status = data.get('last_status', '')
        if not last_run:
            return 'warning', '尚未執行過同步'

        days_ago = ((now or datetime.now()) - datetime.fromisoformat(last_run)).days
        if days_ago > SYNC_STALE_DAYS:
            return 'warning', f'距離上次同步已 {days_ago} 天（{last_run[:10]}）'
        elif last_status == 'failure':
            return 'warning', f'上次同步失敗（{last_run[:10]}）'
        elif last_status == 'partial':
            # partial 不等於沒事。v2（riskmap.today）關站後每輪都會是 partial
            # （步驟 1 成功、需要 v2 的步驟跳過）；回 ok 會讓「追蹤報告已經停止
            # 更新」完全看不見——永遠不亮的燈等於沒有燈。
            hist = data.get('history') or []
            why = (hist[-1].get('error') if hist else '') or '原因未記錄'
            return 'warning', f'上次同步只完成一部分（{last_run[:10]}）：{why}'
        from geobingan_sync.sync_status import weekday_summary
        wd = weekday_summary(data.get('history'))
        return 'ok', (f'上次同步: {last_run[:10]}（{last_status}）；'
                      f'排程日 {wd["runs"]} 輪、成功 {wd["success"]}')
    except Exception as e:
        return 'warning', f'讀取狀態失敗: {e}'


DEATH_WINDOW_DAYS = 7


def check_list_freshness(path=None, now=None):
    """政府清單新鮮度：動態解析失效（退回靜態舊清單）→ error；長期未更新 → warning。

    PR #78 的 fallback 只印 log，沒有告警——建管處改版導致解析失效時，我們會
    靜默同步過期清單（原本 8 個月沒發現的情境）。path/now 可注入供測試。
    """
    from geobingan_sync.list_fingerprint import ListFingerprint, assess
    try:
        return assess(ListFingerprint(path=path).load(), now=now)
    except Exception as e:
        return 'warning', f'清單指紋檢查失敗: {e}'


def check_folder_deaths(path=None, now=None, window_days=DEATH_WINDOW_DAYS):
    """來源資料夾由活轉死：近 N 天內新發生的失效 → error（資料流失訊號）。

    對應 111建字第0311號：253 份監測報告的來源資料夾被刪、數月後才發現。
    舊的失效只留在紀錄裡、不驅動燈號，避免舊帳讓告警永遠紅燈。
    """
    from datetime import datetime as _dt, timedelta
    from geobingan_sync.steps.match_permits import FOLDER_DEATHS_FILE
    try:
        p = path or FOLDER_DEATHS_FILE
        try:
            with open(p, encoding='utf-8') as f:
                log = json.load(f)
        except FileNotFoundError:
            return 'ok', '無來源資料夾失效紀錄'
        except json.JSONDecodeError as e:
            # 損毀不可當成「無紀錄」的綠燈——那正是這個檢查要防的無聲流失
            return 'warning', f'失效紀錄檔損毀、無法判讀（{e}）；請檢查 state/folder_deaths.json'
        now = now or _dt.now()
        cutoff = (now - timedelta(days=window_days)).strftime('%Y-%m-%d')
        recent = [d for d in (log.get('deaths') or []) if str(d.get('detected', '')) >= cutoff]
        if not recent:
            total = len(log.get('deaths') or [])
            return 'ok', f'近 {window_days} 天無新增失效（歷史累計 {total} 個）'
        pdfs = sum(int(d.get('pdf_count') or 0) for d in recent)
        names = '、'.join(f"{d.get('permit')}" for d in recent[:3])
        return 'error', (f'{len(recent)} 個來源資料夾近 {window_days} 天內失效（影響約 {pdfs} 份 PDF）：'
                         f'{names}{"…" if len(recent) > 3 else ""}——請向監測公司/建管處確認去向')
    except Exception as e:
        return 'warning', f'失效資料夾檢查失敗: {e}'


# 名單停更的判準改由 geobingan_sync.schedule 依排程日計算（2026-10-19 週末停排程）。
# 原本是 UNSUPPORTED_STALE_HOURS = 48（「每日排程、容忍漏跑一次」的小時代理）：
# 週末不排程後，週五跑完到週一 08:00 是 70 小時，那個門檻會每週一誤報一次。


from geobingan_sync import schedule as _schedule


def _overdue(last_update, now, tolerate=None):
    """漏跑是否超過容忍值。判準是「中間應該跑過幾輪」，不是小時數。

    排程為週一至週五（見 geobingan_sync/schedule.py）。用小時數當代理的話，
    週五跑完到週一早上的 70 小時會讓告警每週一亮一次——而那是預期的休息日。
    """
    if tolerate is None:
        tolerate = _schedule.DEFAULT_TOLERATE_MISSED
    return _schedule.is_overdue(last_update, now, tolerate=tolerate)


def _last_sync_time(path=None):
    """最近一次同步時間；讀不到就回 None（代表無從判斷，不是「沒跑過」）。"""
    from datetime import datetime as _dt
    try:
        with open(path or SYNC_STATUS_FILE, encoding='utf-8') as f:
            raw = (json.load(f) or {}).get('last_run') or ''
        return _dt.fromisoformat(raw) if raw else None
    except Exception:                                   # noqa: BLE001
        return None


def check_unsupported_sources(path=None, now=None, new_window_days=14,
                              sync_status_path=None,
                              tolerate_missed_runs=None):
    """清單上有、但我們接不到的來源。

    這個檢查不是「系統壞了」的燈號，是**缺口的可見度**——被剔除的建案原本在系統
    裡完全消失。平時綠燈並附上家族分佈；基準建立後**新出現**的才升警告，因為那
    代表某個原本接得到的來源剛剛失聯，是新的資料流失訊號。

    家族結論帶探測日期一起顯示：那是點時間的觀察，不是永久事實。

    ⚠️ 也要檢查**這個機制本身還活著**（review P2）。名單寫入失敗刻意不中斷同步
    （它是可見度、不是同步本身），代價是失敗會無聲：舊檔會一直回報「無新增」綠燈，
    第一次就寫不出來則會永遠回報「尚未跑過」綠燈。所以同步跑過之後缺檔、或
    generated_at 過期，都要升警告——否則正是這支功能要消滅的那種無聲失效。
    """
    from datetime import datetime as _dt, timedelta
    from geobingan_sync import unsupported_sources as us
    try:
        now = now or _dt.now()
        last_sync = _last_sync_time(sync_status_path)
        try:
            data = us.load(path)
        except json.JSONDecodeError as e:
            return 'warning', f'未支援來源名單損毀、無法判讀（{e}）；請檢查 state/unsupported_sources.json'
        if not data:
            if last_sync is None:
                return 'ok', '尚無未支援來源名單（同步尚未跑過）'
            sync_level, sync_msg = check_last_sync(path=sync_status_path, now=now)
            if sync_level != 'ok':
                # 只有在「同步狀態」檢查**確實會亮燈**時才讓給它報。
                # 早先版本用自己的 48 小時門檻抑制告警，但 check_last_sync 要超過
                # 10 天才報 → 最後一次成功同步在 3～10 天前而名單缺失時，兩邊
                # 同時綠燈，出現告警真空（review P2）。門檻不複製，直接問它。
                return 'ok', f'尚無未支援來源名單（同步狀態已另行告警：{sync_msg}）'
            return 'warning', (f'同步已於 {last_sync:%Y-%m-%d %H:%M} 執行，卻找不到未支援來源名單'
                               f'——名單寫入可能一直失敗，缺口目前沒有任何紀錄')
        gen_raw = data.get('generated_at') or ''
        try:
            gen = _dt.fromisoformat(gen_raw)
        except (TypeError, ValueError):
            return 'warning', f'未支援來源名單缺少可判讀的 generated_at（{gen_raw!r}）——無法確認是否仍在更新'
        if _overdue(gen, now, tolerate_missed_runs):
            missed, hrs = _schedule.describe_gap(gen, now)
            return 'warning', (f'未支援來源名單已漏 {missed} 輪未更新'
                               f'（最後 {gen:%Y-%m-%d %H:%M}，約 {hrs} 小時前）'
                               f'——寫入可能持續失敗，名單內容已不可信')
        sources = data.get('sources') or {}
        if not sources:
            return 'ok', '清單上的來源全部接得到'
        cutoff = (now - timedelta(days=new_window_days)).strftime('%Y-%m-%d')
        # 「新增」= 基準建立**之後**才出現，且在觀察窗內。
        # 只看 first_seen 是不夠的：基準剛建立那幾天所有 first_seen 都很新，
        # 整份名單都會被算成新事故。
        baseline = str(data.get('baseline_since') or '')
        fresh = ([] if data.get('first_run') else
                 [p for p, i in sources.items()
                  if baseline and str(i.get('first_seen', '')) > baseline
                  and str(i.get('first_seen', '')) >= cutoff])
        rows = us.summarise(data)
        brief = '；'.join(f'{fam} {n}（{status}，{date}{"" if date == "未探測" else " 探測"}）'
                          for fam, n, status, date, _ in rows[:4])
        if fresh:
            names = '、'.join(sorted(fresh)[:3])
            return 'warning', (f'{len(sources)} 案來源接不到，其中 {len(fresh)} 案為近 '
                               f'{new_window_days} 天新增：{names}{"…" if len(fresh) > 3 else ""}'
                               f'——新失聯要確認去向。{brief}')
        if data.get('first_run'):
            return 'ok', f'{len(sources)} 案來源接不到（首輪建立基準，下輪起才判定新增）。{brief}'
        return 'ok', f'{len(sources)} 案來源接不到（近 {new_window_days} 天無新增）。{brief}'
    except Exception as e:
        return 'warning', f'未支援來源檢查失敗: {e}'


#: 同步進度與錯誤紀錄。刻意不 import sync_permits 取它的 STATE_FILE——那會把
#: google-api 整套拉進健康檢查。兩邊各寫一份有漂走的風險，所以用測試釘住相等。
SYNC_PROGRESS_FILE = './state/sync_permits_progress.json'

# 同上，改用排程日計算；原本是 SYNC_ERROR_STALE_HOURS = 48。


def check_sync_errors(path=None, now=None, sync_status_path=None,
                      tolerate_missed_runs=None):
    """同步時逐案失敗的可見度。

    為什麼需要：2026-10-05 一輪出現 10 筆 Connection reset／讀取逾時，exit code
    照樣 0、沒有任何人告警，是手動 grep 日誌才看到的。而且當時 errors 項目**沒有
    時間戳**（實測 2,067 筆），連「今天有沒有出錯」都答不出來。

    兩個獨立訊號，不混成一個門檻：
      · 系統性故障——單輪錯誤佔走訪案數比例過高（憑證失效、網路斷）
      · 個案卡死——同一案連續 N 輪失敗才算有定論；單次抖動會同時打中執行緒池
        的 5–10 案，那不是個案壞了（10/05 的 10/452 = 2.2% 刻意不該亮）

    ⚠️ 未結算 ≠ 零錯誤。沒有 last_run 或它過期，一律回報「無從判斷」而不是綠燈
    ——10/05 我自己就把「同步還在跑所以還沒寫」讀成了「量到 0」。
    """
    from datetime import datetime as _dt, timedelta
    from geobingan_sync import sync_errors
    try:
        now = now or _dt.now()
        try:
            with open(path or SYNC_PROGRESS_FILE, encoding='utf-8') as f:
                state = json.load(f) or {}
        except FileNotFoundError:
            return 'ok', '尚無同步進度紀錄（同步尚未跑過）'
        except json.JSONDecodeError as e:
            return 'warning', f'同步進度紀錄損毀、無法判讀（{e}）；請檢查 state/sync_permits_progress.json'

        res = sync_errors.summarise_last_run(state)
        stuck = res['stuck']

        if not res['known']:
            # 「還沒結算」不可當綠燈。但若同步本身已經在告警，就讓給它報，
            # 不要兩支都亮同一件事（門檻不複製，直接問它）。
            sync_level, sync_msg = check_last_sync(path=sync_status_path, now=now)
            if sync_level != 'ok':
                return 'ok', f'同步錯誤尚未結算（同步狀態已另行告警：{sync_msg}）'
            return 'warning', ('同步錯誤尚未結算——結算步驟可能一直失敗，'
                               '本輪有多少案出錯目前無從判斷')

        try:
            at = _dt.fromisoformat(str(res['at']))
        except (TypeError, ValueError):
            return 'warning', f"同步錯誤結算缺少可判讀的時間（{res['at']!r}）——無法確認是否仍在更新"
        if _overdue(at, now, tolerate_missed_runs):
            missed, hrs = _schedule.describe_gap(at, now)
            sync_level, sync_msg = check_last_sync(path=sync_status_path, now=now)
            if sync_level != 'ok':
                return 'ok', (f'同步錯誤結算已漏 {missed} 輪未更新'
                              f'（同步狀態已另行告警：{sync_msg}）')
            return 'warning', (f'同步錯誤結算已漏 {missed} 輪未更新'
                               f'（最後 {at:%Y-%m-%d %H:%M}，約 {hrs} 小時前）'
                               f'——結算可能持續失敗，錯誤數已不可信')

        base = f"最近一輪 {res['errored']} / {res['visited']} 案出錯（{res['rate']:.1%}）"

        # 未跑完 / 不知道有沒有跑完 / 走訪 0 案：都不是乾淨的一輪，不可回綠燈。
        # 2026-10-06 掃描共享雲端逾時那輪走訪 0 案；少了這段就會回報
        # 「0 案全部無錯誤」，正好是這支功能要消滅的那種假綠。
        if res['completed'] is False:
            why = res['run_error'] or '原因未記錄'
            return 'error', (f'最近一輪同步**未跑完**：{why}'
                             f"——已走訪 {res['visited']} 案，這輪不計為乾淨觀測")
        if res['completed'] is None:
            return 'warning', (f'最近一輪沒有記錄是否跑完（舊格式紀錄）'
                               f'——無法判斷 {base} 是結論還是截斷的樣本')
        if res['visited'] == 0:
            return 'warning', ('最近一輪走訪 0 個建案——逐案迴圈之前就結束了，'
                               '什麼都沒量到，不是「沒有錯誤」')
        if res['systemic']:
            return 'error', (f"{base}，超過 {sync_errors.RUN_ERROR_RATE_ALERT:.0%} 門檻"
                             f"——像是系統性故障（憑證／網路），不是個案抖動")
        if stuck:
            names = '、'.join(f'{p}({n} 輪)' for p, n in stuck[:3])
            return 'error', (f"{len(stuck)} 案連續 {sync_errors.ERROR_STREAK_ALERT} 輪以上失敗："
                             f"{names}{'…' if len(stuck) > 3 else ''}"
                             f"——已非暫時性，要逐案查。{base}")
        if res['errored']:
            return 'ok', (f"{base}；無連續失敗達 {sync_errors.ERROR_STREAK_ALERT} 輪的案"
                           f"——研判為暫時性，下輪會自然重試")
        return 'ok', f"最近一輪 {res['visited']} 案全部無錯誤"
    except Exception as e:
        return 'warning', f'同步錯誤檢查失敗: {e}'


def check_launchd_jobs():
    """檢查所有 launchd 排程 job 的最後執行狀態（清單見 jobs；新增 plist 時必須同步加入，否則鎖死不會被巡到）。

    動機：launchd 對 EX_CONFIG 等錯誤會 silent backoff 鎖死整個 schedule、
    沒有任何 alerting。fridayreport 5/1 鎖 3 週、weeklysync 4 月某次鎖 4 週
    都是下游發現「咦週報沒進來」才察覺。把巡檢納入每日健檢、stuck 立刻浮現。

    註：用 `gui/{uid}` domain 查 LaunchAgent，需在 GUI (Aqua) session 執行。
    純 SSH session（無 GUI）可能查不到、會回報「無法解析」— 屬預期保守誤報。
    """
    import subprocess
    import re
    # 與 launchd/*.plist 一一對應。值＝「這個 job 的正常結束碼」：
    # drainstuck 的 EXIT_PARSER_HELD（5）是**設計上的正常結果**（探測到解析引擎異常
    # → 今天不放行），不是 launchd backoff 鎖死；不列進來每天都會誤報一次，
    # 而告警被雜訊稀釋正是這套巡檢要防的事。
    # 6（EXIT_PAUSED）＝人為暫停（.pause_upload），同樣是設計結果。
    # **exit 4 不可列入**：那是 retry_parse 查詢失敗／狀態未知，列進去會把
    # API／token 故障吞掉變 silent failure（review P1）。
    from geobingan_sync.parser_health import EXIT_PARSER_HELD
    from geobingan_sync.steps.drain_stuck import EXIT_PAUSED
    jobs = {'healthcheck': {0}, 'weeklysync': {0}, 'fridayreport': {0},
            'drainstuck': {0, EXIT_PARSER_HELD, EXIT_PAUSED}}
    uid = os.getuid()
    bad = []
    for job, okay_codes in jobs.items():
        label = f'com.geothings.geobingan.{job}'
        try:
            out = subprocess.run(
                ['launchctl', 'print', f'gui/{uid}/{label}'],
                capture_output=True, text=True, timeout=10,
            ).stdout
        except Exception:
            bad.append(f'{job}（查詢失敗）')
            continue
        if not out:
            bad.append(f'{job}（未載入）')
            continue
        # launchctl 輸出形如 "last exit code = 78: EX_CONFIG" 或 "= 0" 或 "= (never exited)"
        m = re.search(r'last exit code = (\d+|\(never)', out)
        # '(never' = 從未跑過（剛 reload，正常）；'0' = 正常；其他非零 = 異常
        if m is None:
            bad.append(f'{job}（無法解析 launchctl 輸出、請手動確認）')
        elif m.group(1) != '(never' and int(m.group(1)) not in okay_codes:
            bad.append(f'{job}（last exit={m.group(1)}）')
    if bad:
        return 'warning', 'launchd job 異常（可能 backoff 鎖死，需 bootout+bootstrap reload）: ' + '、'.join(bad)
    return 'ok', f'{len(jobs)} 個排程 job 正常'


def alert_channel_hosts():
    """**送得出告警的通道** host。只有這一群能決定「網路就緒」。"""
    from geobingan_sync import config
    hosts = []
    if config.CLICKUP_TOKEN:
        hosts.append('api.clickup.com')
    if config.ALERT_EMAIL_TO and config.ALERT_SMTP_HOST and config.ALERT_SMTP_HOST not in hosts:
        hosts.append(config.ALERT_SMTP_HOST)
    return hosts


def alert_hosts():
    """健檢會用到的 host。從設定推導、不寫死——寫死會跟 .env 漂走。

    2026-12-14 起這就等於 `alert_channel_hosts()`：原本還有一群「被檢查對象」
    （`riskmap.today`，給「API 連線」與「解析積壓」用），那兩項已經隨 v2 一起
    拿掉，於是健檢不再對 v2 發任何請求，也就沒有東西要等它的 DNS
    （slayer 2026-10-26 在 ClickUp z956jf7zrd 指名要拿掉）。
    """
    return alert_channel_hosts()


def wait_for_alert_network(timeout=90.0, hosts=None, wait=None):
    """健檢開跑前先等 DNS 就緒，有上限。

    2026-10-19 08:00:35 那輪（post-sleep）`riskmap.today` 與 `api.clickup.com` 全
    解不到，於是**檢查本身**與**告警通道**（Email、ClickUp）一起失敗——9 個問題
    一個都沒送出。同步那支早就有 network_ready 這道阻塞閘門，健檢沒有，所以這裡
    重用同一個等待函式，不另外寫一套門檻。

    逾時只回報、不中止：後面的檢查各自有錯誤處理，而送不出去的告警會進待送佇列。

    **「就緒」只由告警通道決定**（2026-11-09 分成兩群；2026-12-14 只剩這一群）：
    當初分群是因為把被檢查對象（riskmap.today）和通道放在同一份清單裡，而 `ready`
    要求全部解析成功——v2 關站後那台主機永遠解不到，於是每天都會印「檢查與告警
    可能失敗」，而事實是告警一直送得出去。一盞永遠亮的燈會蓋掉**真的**通道故障。
    現在健檢只剩通道要等，所以第二群連同它那份較短的預算一起移除，而不是留一個
    永遠空的清單在那裡——空清單讀起來像「還沒設定」，不像「刻意不需要」。
    """
    from geobingan_sync.steps.network_ready import wait_for_dns
    wait = wait or wait_for_dns
    channels = list(hosts) if hosts is not None else alert_channel_hosts()
    if not channels:
        return True, []

    ready, unresolved = wait(channels, timeout=timeout)
    if ready:
        print(f"  🌐 告警通道就緒（{len(channels)} 個 host）")
    else:
        print(f"  ⚠️ 告警通道等待逾時（{timeout:.0f}s），仍無法解析: {', '.join(unresolved)}"
              f"——送不出去的告警會進待送佇列")
    return ready, unresolved


def check_pending_alerts(pending=None, now=None):
    """先前送不出去的告警還躺在佇列裡嗎？

    這一項本身就是「告警通道壞掉」的可見度：通道不通時，連這句話也送不出去，
    但它會留在印出來的報告與日誌裡，而且通道一恢復就會跟著補送出去。
    """
    from datetime import datetime as _dt
    if pending is None:
        from geobingan_sync.pending_alerts import PendingAlerts
        pending = PendingAlerts(namespace='healthcheck')
    try:
        info = pending.summary(now=now or _dt.now())
    except Exception as e:                                          # noqa: BLE001
        return 'warning', f'待送告警佇列讀取失敗: {e}'
    count = info.get('count') or 0
    if not count:
        return 'ok', '沒有未送達的告警'
    age = info.get('oldest_age_hours')
    age_txt = f'，最舊 {age:.0f} 小時前' if isinstance(age, (int, float)) else ''
    stalled, coalesced = info.get('stalled') or 0, info.get('coalesced') or 0
    extra = []
    if stalled:
        extra.append(f'{stalled} 則已達重試上限、停止自動重打（仍保留）')
    if coalesced:
        extra.append(f'另含 {coalesced} 則被合併的更早告警')
    tail = ('；' + '、'.join(extra)) if extra else ''
    level = 'error' if stalled else 'warning'
    return level, f'{count} 則告警還沒送出去{age_txt}{tail}'


#: 同步有跑、清單卻沒跟著更新，超過這個天數就是 error。2–3 天是正常的
#: （健檢 08:00 比同步 10:00 早，週一早上看到的是上週五那次掃描）。
INVENTORY_LAG_DAYS = 3
#: 連同步本身都停了的情況：清單當然也舊。那是「同步狀態」那一項要回答的事，
#: 這裡只降級成 warning，不要兩盞燈講同一件事。
INVENTORY_STALE_DAYS = 14

#: 步驟 1.5 自己數的「連續幾輪沒更新清單」門檻（`pdf-sync/Z-1228-1`）。
#:
#: 🔴 為什麼上面那條相對判準不夠：它拿 `last_scan` 跟同步的 `last_run` 相比，
#: 所以**兩邊一起停的時候它就凍結**。2026-12-24 步驟 1.5 第一次逾時，連假期間
#: `last_run` 不前進，實算 12/25、12/26、12/28、12/29 四輪健檢全是 `ok`——
#: 相對判準抓的是「同步有跑、清單沒動」那個形狀，抓不到「兩個都沒動」。
#: 絕對判準不看日曆、只看產生端累加的失敗輪數，所以連假凍結不了它。
#:
#: 門檻取 2 不取 1：2026-12-24 那次是一次性的（12/28 就恢復、44,291 筆），
#: 單輪就告警只會製造雜訊。產生端在**確認發布了不同版本**時才歸零（自稱成功
#: 但版本沒動或讀不到時維持原值，詳見 refresh_pdf_inventory.record_result）。
INVENTORY_FAIL_WARN = 2
INVENTORY_FAIL_ERROR = 3


def _inventory_failure_streak(result_base=None, published_scan=None):
    """讀步驟 1.5 自己寫下的連續失敗輪數。回 `(輪數, 最近原因, 不可用的理由)`。

    **檔案不存在 → 不出聲**（輪數 0、理由 None）：步驟 1.5 第一次跑完之前它本來
    就不存在，拿「檔案不在」當失敗，新機器、新分支一上線就會紅。真的「清單很舊」
    有另外兩條判準在看（`last_scan` 本身就是證據），不必靠這一條兜底。
    這條的殘留風險寫在 `check_pdf_inventory_freshness` 的 docstring 裡。

    **檔案在、但讀不出計數 → 要說出來**：那是安全網自己壞了。這裡刻意不把它摺成
    0——本專案為了「未取得被當成 0」已經流血三次（見 `step_results` 檔頭的 119 輪
    synced=0、`drive_inventory` 的 `pdfs: null` → 「0 筆」綠燈、#125 review P1）。
    **未取得 ≠ 0。**

    🔴 **計數記的版本和現在的清單對不上 → 不是證據，而且不必出聲**
    （2026-12-29 第二輪外部審查）：那代表清單在這筆帳之後又被成功發布過，連續
    已經斷了，只是帳還沒補上——那是好消息，不是故障。這裡刻意用清單自己的
    `last_scan` 做**版本比對**，不比兩個檔案的寫入時間先後：牆鐘會因校時、時區、
    不同行程而互相矛盾（第一版就是這樣在正常收尾的空檔誤報「計數沒跟上」），
    而 `last_scan` 兩邊看到的是產生端寫的同一個值。
    舊版程式寫的結果檔沒有這個欄位，於是一律視為對不上——新判準在步驟 1.5 用
    新版跑過一輪之前保持安靜，那正是升級時想要的行為。

    🔴 **「版本未知」的計數不是證據，這裡刻意不採信**（2026-12-29 第七輪外部
    審查）：我一度把這條放寬成「`scan_known` 為假時就採信計數」，理由是產生端
    在問不出版本時照樣累計。**那個方向是錯的**——審查給出的序列是：沒有基準、
    計數 2，接著那一輪**真的發布了新版本 S** 卻在收尾前被終止，健檢讀到的是一份
    剛更新的清單，卻還報「連續 2 輪沒更新」。那種假告警比漏報更糟：訊息裡同時
    印著「清單 2026-12-29 掃描」和「連續 2 輪沒更新」，**自相矛盾，讀的人會
    從此不信這盞燈**。

    放寬之後要付的代價其實是零：版本問不出來的那段期間，這支函式**自己解析清單
    就會先回 error**（清單壞掉本來就是更該講的事），所以不會有告警真空；而產生端
    下一輪讀得到版本時就重新建立基準，靜音最多一輪。
    """
    from geobingan_sync import step_results
    path = step_results.path_for(step_results.INVENTORY, result_base)
    if not os.path.exists(path):
        return 0, None, None
    data = step_results.read_carryover(step_results.INVENTORY, base=result_base)
    fails = data.get('consecutive_failures') if isinstance(data, dict) else None
    if not isinstance(fails, int) or isinstance(fails, bool) or fails < 0:
        return 0, None, '結果檔讀不出連續失敗次數'
    if data.get('inventory_scan') != published_scan:
        return 0, None, None
    return fails, (data.get('reason') or '原因未記錄'), None


def check_pdf_inventory_freshness(inventory_path=None, sync_path=None, now=None,
                                  result_base=None):
    """雲端硬碟 PDF 清單（`state/pdf_inventory.json`）有沒有跟著同步一起更新。

    這一項是 2026-12-14 那個缺口的**關門人**：清單是月度監測趨勢告警唯一的資料
    源，而寫它的程式碼原本長在 v2 的上傳步驟裡。`.pause_upload` 一加上去，清單
    就凍結在 2026-10-01，整整 74 天沒有人發現——因為「清單沒更新」本身沒有任何
    燈號，它只會從另一個出口冒出來：一則「2026-11 監測報告下滑 100%（0 份）」的
    假警報（ClickUp z956jf7zrd）。

    判準刻意是**相對的**：拿清單的 `last_scan` 和 `sync_status.json` 的
    `last_run` 相比，而不是只看絕對天數。要抓的形狀是「同步有在跑、清單卻沒
    更新」——那正是這次的樣子。只看絕對天數的話，過年連假那種整週沒跑的正常
    情形會誤報，而同步天天跑、清單天天不動這種真故障反而要等兩週才亮。

    🔴 2026-12-29 補一條**絕對判準**（`pdf-sync/Z-1228-1`），因為上一段漏講了
    第三種形狀：**兩邊一起停**。相對判準的落差會跟著 `last_run` 凍結，於是
    2026-12-24 步驟 1.5 逾時之後，連假四輪健檢全是 `ok`。新判準不看日曆，只讀
    步驟 1.5 自己寫下的連續失敗輪數（`state/step_result_inventory.json`）：
    連 2 輪 → warning、連 3 輪 → error，確認發布新版本時由產生端歸零。
    **計數由產生端寫、這裡只讀不數**——要消費端去數，就只能從日誌人話裡撈。

    計數只有在「它記的清單版本就是現在這一版」的時候才算證據（詳見
    `_inventory_failure_streak`）。

    **已知的殘餘缺口**（2026-12-29 三輪外部審查後仍在，刻意不在這個 PR 處理）：
    結果檔寫不出來時這一條會失準——從頭到尾沒建立過就一直安靜；已經存在但後續
    每次都寫不進去，則會一直沿用那個舊計數。那種情況下清單若仍在更新就沒有
    實害；若清單也停了，接手的是上面那條相對判準、14 天那條，以及每一輪執行
    摘要裡的「清單: 未取得」。真正沒人看的只剩「連假 ＋ 結果寫不進去 ＋ 掃描
    也壞掉」同時成立這個角落。另一個已知限制是**重疊執行**：兩輪同時跑時這份
    帳可能互相覆寫（`last_scan` 當版本也證明不了「真的重掃過」）。

    `result_base` 只給測試注入結果檔的位置用。
    """
    from datetime import datetime as _dt
    inventory_path = inventory_path or PDF_INVENTORY_FILE
    sync_path = sync_path or SYNC_STATUS_FILE
    now = now or _dt.now()

    if not os.path.exists(inventory_path):
        return 'error', (f'找不到 PDF 清單 {inventory_path}——月度監測趨勢沒有資料源，'
                         f'請跑 python3 -m geobingan_sync.steps.refresh_pdf_inventory')
    try:
        with open(inventory_path, 'r', encoding='utf-8') as f:
            inv = json.load(f)
        scanned = _dt.fromisoformat(inv['last_scan'])
    except Exception as e:                                          # noqa: BLE001
        return 'error', f'PDF 清單讀取失敗: {e}——月度監測趨勢會拿不到資料'

    # 🔴 2026-12-14 外部審查抓到的，而且抓在這支檢查自己要擋的那條教訓上：
    # 原本寫 `len(inv.get('pdfs') or [])`，於是
    #   * 缺 `pdfs` 或 `pdfs: null` → 「0 筆」＋綠燈
    #   * `pdfs: "invalid"`        → 「7 筆」＋綠燈（數的是字串長度）
    # 而月度趨勢那一端拿不到 list 就直接 return——變成「沒有分析、健檢卻正常」。
    # 檔案存在、時間也新鮮，不等於內容可用。**未取得 ≠ 0。**
    # 判準向產生端要，不在這裡抄一份（分析端炸不炸掉由它說了算）。
    from geobingan_sync.drive_inventory import inventory_problem
    problem = inventory_problem(inv)
    if problem:
        return 'error', (f'PDF 清單內容不可用：{problem}'
                         f'——月度監測趨勢會拿不到資料（未取得 ≠ 0）')
    count = len(inv['pdfs'])

    age_days = (now - scanned).total_seconds() / 86400
    base = f'清單 {scanned:%Y-%m-%d} 掃描、{count} 筆'

    last_run = None
    try:
        with open(sync_path, 'r', encoding='utf-8') as f:
            raw = (json.load(f).get('last_run') or '')
        if raw:
            last_run = _dt.fromisoformat(raw)
    except Exception:                                               # noqa: BLE001
        pass                      # 同步狀態讀不到是「同步狀態」那一項的事

    if last_run is not None:
        lag_days = (last_run - scanned).total_seconds() / 86400
        if lag_days > INVENTORY_LAG_DAYS:
            return 'error', (
                f'{base}，但同步最近跑到 {last_run:%Y-%m-%d}——'
                f'同步有在跑、清單卻落後 {lag_days:.0f} 天，'
                f'月度監測趨勢正在拿舊資料算（未取得 ≠ 0）')

    # 絕對判準。放在相對判準後面：相對判準講得出「落後幾天」這個更具體的形狀，
    # 兩條都成立時先講它。但它凍結的時候（兩邊一起停），下面這條照樣會亮。
    fails, fail_reason, counter_problem = _inventory_failure_streak(
        result_base, published_scan=inv.get('last_scan'))
    if fails >= INVENTORY_FAIL_ERROR:
        return 'error', (f'{base}，步驟 1.5 已連續 {fails} 輪沒更新清單'
                         f'（最近原因：{fail_reason}）'
                         f'——月度監測趨勢正在拿舊資料算（未取得 ≠ 0）')
    if fails >= INVENTORY_FAIL_WARN:
        return 'warning', (f'{base}，步驟 1.5 已連續 {fails} 輪沒更新清單'
                           f'（最近原因：{fail_reason}）')

    if age_days > INVENTORY_STALE_DAYS:
        return 'warning', (f'{base}，已 {age_days:.0f} 天沒更新'
                           f'——同步本身是否停擺見「同步狀態」那一項')
    if counter_problem:
        return 'warning', (f'{base}，但步驟 1.5 的{counter_problem}'
                           f'——絕對判準這條現在是瞎的（未取得 ≠ 0）')
    return 'ok', f'{base}（{age_days:.1f} 天前）'


#: 收到告警的人要能把每一項對回 README，所以名稱就是這裡印出來的字串。
#:
#: 2026-12-14 拿掉四項（slayer 2026-10-26／12-13 於 ClickUp z956jf7zrd 指名）：
#:   API 連線、解析積壓、解析預算、上傳暫停——全部只為 v2（riskmap.today）而存在，
#:   v2 關站後它們不是變紅燈就是變成沒有意義的綠燈。拿掉之後健檢不再對 v2 發
#:   任何請求（WAF 上也就不會再看到我們）。
#:
#: 「JWT Token」**刻意留著**，雖然卡上也點名了它：步驟 2.5／3／5 到現在仍然靠
#: 這張 token 決定做不做，2026-12-14 10:00 那輪就是它過期才整輪記 partial。先拿
#: 燈、不動那幾步，等於「沒有燈，但東西照樣停」。它要走，得跟那幾步一起走。
#: **已退場的檢查：名稱 → 為什麼不再檢查。**
#:
#: 🔴 2026-12-14 兩輪審查都抓到同一條，而且抓在這個 PR 自稱釘住的不變量上：
#: 把一項檢查從 `DEFAULT_CHECKS` 拿掉，只是讓它不再出現在 `current` 裡，而
#: `plan_alerts` 對「上一輪有、這一輪沒有」的 key 一律發 `resolved`。於是升級後
#: 第一輪會貼出「✅ 已恢復：上傳暫停」並且 @ 人（error 級解除要送到人）——
#: 而 `.pause_upload` 還在、上傳還停著。拿正式 `state/alert_state_healthcheck.json`
#: 的副本模擬，標題是「⚠️ geoBingAn 健康檢查：2 個問題、1 個已恢復」。
#:
#: 「不再檢查」的語意 PR #127 已經造好了（`skipped` 帶理由 → `format_events`
#: 印成「⏭️ 不再檢查：X（理由）」），這裡只要把退場的項目餵進同一條路。
#:
#: 只在舊狀態裡還留著該項告警時才餵——否則那行 ⏭️ 會每天印到天荒地老，
#: 又變回 #127 要消滅的那種「永遠亮著的燈」。關一次就乾淨了。
RETIRED_CHECKS = {
    'API 連線': 'v2（riskmap.today）退場，健檢不再對它發任何請求',
    '解析積壓': 'v2 退場，沒有佇列可以問了',
    '解析預算': 'v2 退場，不再有上傳或重推會吃後端的解析額度',
    '上傳暫停': 'v2 退場，上傳不會恢復，這支旗標已無意義',
}


#: 步驟 2.5 自己數的「連續幾輪沒更新 registry」門檻（Q-226）。
#:
#: 門檻和步驟 1.5 取一樣的 2／3，理由也一樣：2026-12-31 那次是對方站台的一次抖動
#: （`riskmap.today` 兩次 ReadTimeout），單輪就告警只會製造雜訊；真正要抓的是
#: 「一直比對不成功、registry 停在舊日期而沒有人知道」。
#:
#: 🔴 為什麼需要這一項：在它之前，步驟 2.5 失敗**在任何地方都看不到**——
#: `run_weekly_sync.sh:378–380` 只印一行 ⚠️ 就繼續，整輪仍記 `success`、
#: `sync_status` 的 `errors` 是 `None`、健檢沒有這一項，連快照趨勢都還印
#: 「名稱覆蓋：→ 不變」（那個「不變」是資料沒更新造成的假安心）。
#: 2026-12-31 10:00 那輪就是這樣：registry 停在 12/29 10:14，而摘要是 ✅ 成功。
MATCH_FAIL_WARN = 2
MATCH_FAIL_ERROR = 3


def _match_failure_streak(result_base=None, current_version=None):
    """讀步驟 2.5 自己寫下的連續失敗輪數。回 `(輪數, 最近原因, 不可用的理由)`。

    三條規則與 `_inventory_failure_streak` 同源（同一種帳、同一種坑），**只有
    第三條刻意嚴一級**——見下面「版本對不上」那段。

    **檔案不存在 → 不出聲**：步驟 2.5 第一次跑完之前它本來就不存在，拿「檔案
    不在」當失敗，新機器、新分支一上線就會紅。

    **檔案在、但讀不出計數 → 要說出來**：那是安全網自己壞掉。不折成 0——
    **未取得 ≠ 0**（本專案為這件事流血三次，見 `step_results` 檔頭）。

    **計數記的版本和現在的 registry 對不上，而且那筆帳自己說成功 → 不是證據，
    也不必出聲**：那代表 registry 在這筆帳之後又被成功重建過，連續已經斷了，只是
    帳還沒補上——那是好消息，不是故障。比的是 registry 的內容指紋
    （`permit_registry.version`），不是兩個檔案的寫入時間先後（牆鐘會因校時、
    時區、不同行程而互相矛盾），也不是 `max(updated_at)`（會被一筆未來的戳記
    釘死，見那邊的註解）。

    🔴 第二輪外部審查的第 1 項：**「那筆帳自己說成功」這個條件原本沒有**，於是
    產生端剛補上的嚴格規則在這一側被整個繞過：城市 A 發布完、行程被殺掉時版本
    已經前進，產生端算出連續 3 輪，這裡卻回 `(0, None, None)`——早上的健檢照樣
    綠燈。部分發布不可以作廢已經記下來的失敗。
    """
    from geobingan_sync import match_ledger, step_results
    path = step_results.path_for(step_results.MATCH, result_base)
    if not os.path.exists(path):
        return 0, None, None
    data = step_results.read_carryover(step_results.MATCH, base=result_base)
    raw = data.get('consecutive_failures') if isinstance(data, dict) else None
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        return 0, None, '結果檔讀不出連續失敗次數'
    # 🔴 第四輪外部審查的第 9 項：這裡原本自己實作一次「版本對不上就不採信」，
    # 於是和產生端各說各話——**被看門狗殺掉的那一輪**（pending ＋ 死掉的 PID）
    # 產生端算 2 輪、這裡算 1 輪，健檢要等到下一輪開始才看得到；如果沒有下一輪，
    # 那則告警永遠不會出現。現在直接呼叫帳本自己的判定（`concluded_failures`
    # **只讀不寫**，不會動到任何檔案），四個判定者共用同一份規則。
    fails = match_ledger.LEDGER.concluded_failures(data, current_version)
    return fails, (data.get('reason') or '原因未記錄'), None


def check_name_registry(registry_path=None, result_base=None):
    """步驟 2.5（建案名稱交叉比對）有沒有真的更新 `state/permit_registry.json`。

    registry 是**步驟 3 那份建照監測追蹤報告的名稱來源**
    （`generate_permit_tracking_report.py:849`），也是快照裡「名稱覆蓋」「監測警戒」
    兩個數字的來源（`weekly_snapshot.save_snapshot`）。它停住的時候報告不會壞掉、
    只會悄悄沿用舊名稱——所以這一項要在它停住時出聲。

    判準刻意**只有絕對的那一條**（產生端累加的連續失敗輪數），沒有「registry 幾天
    沒更新」這種相對或絕對天數判準：步驟 2.5 在 v2 不可用時是**刻意跳過**的
    （`run_weekly_sync.sh:372–374`，那輪記 `partial`），用天數判準會把那段正常的
    停擺報成故障——而 v2 的狀態本來就由「同步狀態」那一項回答，兩盞燈不講同一件事。

    **已知的殘餘缺口**（與步驟 1.5 同一型，刻意不在這支 PR 處理）：結果檔寫不出來
    時這一條會失準——從頭到尾沒建立過就一直安靜；已經存在但後續每次都寫不進去，
    則會一直沿用那個舊計數。那種情況下接手的是每一輪執行摘要裡的「比對: 未取得」。
    """
    from geobingan_sync import permit_registry
    version = permit_registry.version(registry_path)
    stats = permit_registry.stats(registry_path)
    permits, named = stats.get('permits'), stats.get('named')

    if not isinstance(permits, int):
        return 'error', ('找不到或讀不到建案名稱 registry'
                         f'（{registry_path or permit_registry.REGISTRY_FILE}）'
                         '——步驟 3 的監測追蹤報告會拿不到建案名稱（未取得 ≠ 0），'
                         '請跑 python3 -m geobingan_sync.steps.match_permits')
    if permits == 0:
        return 'error', ('建案名稱 registry 是空的——步驟 3 的監測追蹤報告'
                         '會拿不到任何建案名稱，'
                         '請跑 python3 -m geobingan_sync.steps.match_permits')

    named_part = f'、其中 {named} 筆有名稱' if isinstance(named, int) else ''
    # 版本是收據的身分（給機器比對相等用），人要看的日期另外取——那個值只進
    # 訊息，不參與任何判斷（見 permit_registry.last_rebuilt）。
    rebuilt = permit_registry.last_rebuilt(registry_path)
    when = f'{rebuilt:%Y-%m-%d} 發布、' if rebuilt else ''
    base = f'registry {when}{permits} 筆{named_part}'

    # 🔴 第四輪外部審查的第 1 項：**先算連續輪數，再談版本。**
    # 原本「收據不存在就安靜」那一條排在讀計數之前，於是這套上線後只要步驟 2.5
    # 一直失敗（從來沒成功發布過、所以沒有收據），帳本明明記著 1、2、3 輪，健檢
    # 卻直接回綠燈——12-31 那次事故可以在部署之後原封不動地繼續下去。已經記下來
    # 的失敗是產生端自己寫的證據，不需要收據也成立。
    fails, fail_reason, counter_problem = _match_failure_streak(
        result_base, current_version=version)
    if counter_problem:
        return 'warning', f'{base}，但{counter_problem}——這條判準這一輪不作數'
    if version is None and fails < MATCH_FAIL_WARN:
        # 還沒有任何發布紀錄，而且也沒有累積到要出聲的失敗。**不出聲**——同
        # 「結果檔不存在 → 不出聲」：新機器、新分支，或這套剛上線、步驟 2.5 還沒
        # 成功發布過一次，都會長這樣，拿它當失敗等於一上線就紅。
        return 'ok', (f'{base}（還沒有發布紀錄，'
                      '步驟 2.5 下次成功發布後才開始算「連續幾輪沒更新」）')
    if version is not None and not isinstance(version, str) \
            and fails < MATCH_FAIL_WARN:
        # 收據在、但讀不出來或和 registry 對不上＝這條判準不作數，要講出來。
        return 'warning', (f'{base}，但發布收據讀不出來、或它認證的不是現在這份'
                           ' registry——「連續幾輪沒更新」這條判準在它恢復一致'
                           '之前不作數')
    if fails >= MATCH_FAIL_ERROR:
        return 'error', (f'{base}，步驟 2.5 已連續 {fails} 輪沒更新 registry'
                         f'（最近原因：{fail_reason}）'
                         '——步驟 3 的報告與快照的「名稱覆蓋」正在拿舊資料')
    if fails >= MATCH_FAIL_WARN:
        return 'warning', (f'{base}，步驟 2.5 已連續 {fails} 輪沒更新 registry'
                           f'（最近原因：{fail_reason}）')
    return 'ok', base


DEFAULT_CHECKS = [
    ('JWT Token', check_token),
    ('磁碟空間', check_disk),
    ('同步狀態', check_last_sync),
    ('排程 Job', check_launchd_jobs),
    ('清單新鮮度', check_list_freshness),
    ('雲端硬碟清單', check_pdf_inventory_freshness),
    ('名稱比對', check_name_registry),
    ('來源資料夾', check_folder_deaths),
    ('未支援來源', check_unsupported_sources),
    ('同步錯誤', check_sync_errors),
    ('待送告警', check_pending_alerts),
]


def run_health_check(checks=None, notify=False, alert_state=None, now=None, send=None,
                     network_wait=None):
    """跑所有檢查；異常經 AlertState 去重後才通知。

    以前每天把同一句話再發一次（上傳暫停連發 25 天），人麻痺後真正的新告警
    （token 過期連喊 4 天）被淹沒。現在只在「新出現 / 升級 / 每 7 天提醒 / 解除」
    時發一則留言，且只有 error 級才 @ 人（ClickUp 只對被 @ 的人推播）。

    Args:
        checks: [(name, fn)]，預設 DEFAULT_CHECKS
        notify: 是否發送
        alert_state: AlertState 實例（測試可注入 tmp 路徑）
        now: 現在時間（測試可注入）
        send: 發送函式 send(title, body, mention)（測試可注入）
        network_wait: DNS 等待函式（測試可注入）；False＝完全不等
    Returns:
        (issues, events)
    """
    from datetime import datetime as _dt
    from geobingan_sync.alert_state import AlertState, format_events

    checks = checks if checks is not None else DEFAULT_CHECKS
    # 獨立 namespace：不與 record_sync_result 共用狀態，免得互相誤判恢復
    alert_state = alert_state or AlertState(namespace='healthcheck')
    now = now or _dt.now()
    icons = {'ok': '✅', 'warning': '⚠️', 'error': '❌', SKIP: '⏭️'}
    issues = []
    current = {}
    skipped = {}

    print(f"🏥 系統健康檢查 — {now.strftime('%Y-%m-%d %H:%M')}")
    print("=" * 50)
    if notify and network_wait is not False:
        # 排程執行（post-sleep）才等；手動乾跑不要被卡住
        wait_for_alert_network(wait=network_wait or None)
    for name, check_fn in checks:
        try:
            status, message = check_fn()
        except Exception as e:
            status, message = 'error', str(e)
        icon = icons.get(status, '❓')
        print(f"  {icon} {name}: {message}")
        if status == SKIP:
            # 刻意沒查：報告裡看得到，但不算問題、也不通知。理由要帶進 alert_state，
            # 原本亮著的燈才會被關成「不再檢查」而不是謊稱「已恢復」。
            skipped[name] = message
        elif status != 'ok':
            issues.append(f'{icon} {name}: {message}')
            current[name] = (status, message)

    # 退場的檢查：舊狀態裡還留著它的告警時，要走「不再檢查」把燈關掉，
    # 而不是讓它從 current 消失後被當成「已恢復」（理由見 RETIRED_CHECKS）。
    ran = {name for name, _ in checks}
    for name, reason in RETIRED_CHECKS.items():
        if name in ran:
            # 又被加回 DEFAULT_CHECKS 了，別插手。比對的是「這輪跑過哪些名字」而
            # 不是 current／skipped——回 `ok` 的檢查兩邊都不會出現，用後者判斷會把
            # 「還在跑而且今天是綠的」誤判成退場（這支測試：解析積壓真的恢復那次）。
            continue
        if name in alert_state.load():
            skipped[name] = f'已退場——{reason}'
            print(f"  ⏭️ {name}: 已退場——{reason}")

    print("=" * 50)
    if issues:
        print(f"⚠️  {len(issues)} 個問題需要關注")
    elif skipped:
        # 「所有檢查通過」在有項目沒跑的時候是**假的**：沒查過不算通過。
        # 這正是這個 PR 要修的同一種錯（代理變數——把「沒有紅燈」當成「都查過了」）。
        print("✅ 已執行的檢查都沒有異常")
    else:
        print("✅ 所有檢查通過")
    if skipped:
        print(f"⏭️  {len(skipped)} 項沒有檢查（理由見上）：{'、'.join(skipped)}")

    if not notify:
        # 乾跑/手動檢查唯讀：只算不寫，免得悄悄把問題標成「已看過」
        events = alert_state.plan(current, now=now, skipped=skipped)
        if events:
            print(f"  （乾跑）將通知事件：{[e.kind + ':' + e.key for e in events]}")
        elif issues:
            print(f"  （{len(issues)} 個問題持續中，已抑制重複通知）")
        return issues, events

    if send is None:
        send = clickup_send
    # plan → send → commit：ClickUp 真的送達才落狀態；失敗保留舊狀態、下輪重試
    events, delivered = alert_state.process(current, send=send, now=now, skipped=skipped)
    if not events:
        if issues:
            print(f"  （{len(issues)} 個問題持續中，已抑制重複通知）")
    else:
        print(f"  通知事件：{[e.kind + ':' + e.key for e in events]}")
        print("  通知已送達" if delivered else "  通知未送達，下輪重試")
    return issues, events


def clickup_send(title, body, needs_attention):
    """預設發送器。needs_attention＝這批含 error 級事件（**含 error 恢復**）。

    送達判準分兩級（2026-09-16 實測後調整）：
    - 需打擾（error 新增／升級／提醒／恢復）：以 **Email** 是否成功為準——ClickUp
      對 Zhe 本人不會推播（機器人用他的 token 發文，自我 @ 會被吃掉、自己發的
      留言也不通知），只算紀錄。
    - 只有 warning：ClickUp 成功即可（純紀錄，不需要打擾）。
    未設定 Email 時退回看 ClickUp，避免整條通道卡死不發。
    """
    from geobingan_sync.notify import send_notification
    from geobingan_sync.config import ALERT_EMAIL_TO, ALERT_SMTP_PASSWORD
    results = send_notification(title, body, use_clickup=True, mention=needs_attention,
                                use_email=needs_attention)
    got = dict(results or [])
    if needs_attention and ALERT_EMAIL_TO and ALERT_SMTP_PASSWORD:
        return bool(got.get('Email'))
    return bool(got.get('ClickUp'))


def main():
    parser = argparse.ArgumentParser(description='系統健康檢查')
    parser.add_argument('--notify', action='store_true', help='異常時發送通知')
    args = parser.parse_args()
    run_health_check(notify=args.notify)


if __name__ == '__main__':
    main()
