"""雲端硬碟 PDF 清單不可以跟著 v2 的步驟一起停。

🔴 2026-12-14 查到的缺口（ClickUp z956jf7zrd，slayer 12/13 追蹤）：

`state/pdf_inventory.json` 是月度監測趨勢告警唯一的資料源，而寫它的程式碼原本
長在 `steps/upload_pdfs.py` 的 `main()` 裡——也就是**步驟 2（上傳到 v2）**。
2026-10-02 `.pause_upload` 一加上去，掃描就停了，清單凍結在 **2026-10-01 12:09**，
整整 74 天。趨勢檢查本身又長在 `weekly_snapshot.main()` 的 v2 閘門後面。

兩個毛病疊起來的後果不是「少一份檔案」，而是**假訊號**：清單裡 2026-10、2026-11
都是 0，於是 12/07 那輪照 (8月691＋9月478＋10月0)/3≈390 的基準發出
「2026-11 監測報告下滑 100%（0 份）」——而同一期間雲端硬碟每個平日都有 40 份
以上新報告寫入。這是這個 repo 的老毛病第三次：**未取得 ≠ 0**。

所以這一檔釘住四件事：
  1. 掃描與落盤那支模組**碰不到 v2**（沒有 token、沒有 v2 設定、沒有 v2 host）。
  2. 排程腳本裡那一步**不在任何 if 分支底下**——不吃 `$V2_SKIPPED`，也不吃
     `$STEP1_FAILED`。放在任何會被關掉的步驟底下，都會再發生一次。
  3. 清單這輪沒更新就**不要拿它算趨勢**（那正是 12/07 那則假警報的成因）。
  4. 趨勢檢查只有**一個**呼叫端。兩個呼叫端＝兩份進度，遲早有一份漏掉。
"""
import json
import ast
import os
import re
import sys
import tokenize

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from geobingan_sync import drive_inventory
from geobingan_sync.steps import refresh_pdf_inventory, weekly_snapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'run_weekly_sync.sh')


def code_only(text: str) -> str:
    """只留可執行的行（與 test_v2_gate.py 同一個理由：註解會讓斷言兩頭誤判）。"""
    return '\n'.join(l for l in text.splitlines() if not l.lstrip().startswith('#'))


def python_code_only(path: str) -> str:
    """Python 版：註解**和 docstring** 都要拿掉。

    只濾 `#` 開頭的行不夠——這幾支模組的 docstring 裡就寫著 `riskmap`、
    `upload_pdfs`、`SHARED_DRIVE_ID`（那正是它們該寫的：為什麼搬家）。
    拿字串去撞原始碼而不分程式與說明，兩個方向都會判錯。
    """
    out = []
    prev = tokenize.NEWLINE
    with open(path, 'rb') as f:
        for tok in tokenize.tokenize(f.readline):
            if tok.type == tokenize.COMMENT:
                continue
            if tok.type == tokenize.STRING and prev in (
                    tokenize.NEWLINE, tokenize.NL, tokenize.INDENT,
                    tokenize.DEDENT, tokenize.ENCODING):
                continue                      # 語句開頭的字串＝docstring
            if tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
                                tokenize.DEDENT, tokenize.ENCODING,
                                tokenize.ENDMARKER):
                out.append(tok.string)
            prev = tok.type
    return '\n'.join(out)


# ---------- 1. 掃描那支碰不到 v2 ----------

class TestTheScannerCannotTouchV2:

    def test_the_module_names_no_v2_host_or_credential(self):
        src = python_code_only(drive_inventory.__file__)
        for forbidden in ('riskmap', 'v2_guard', 'JWT_TOKEN', 'REFRESH_TOKEN',
                          'GEOBINGAN_API_URL', 'GEOBINGAN_REFRESH_URL'):
            assert forbidden not in src, \
                f'{forbidden} 又回到掃描模組裡了——它一回來，清單就會再跟著 v2 停一次'

    def test_it_does_not_import_the_upload_step(self):
        """反過來也要擋：上傳那支一匯入就讀 v2 設定、還會印認證訊息。"""
        src = python_code_only(drive_inventory.__file__)
        assert 'upload_pdfs' not in src

    def test_the_upload_step_depends_on_the_scanner_not_the_other_way_round(self):
        from geobingan_sync.steps import upload_pdfs
        assert upload_pdfs.list_all_folders is drive_inventory.list_all_folders
        assert upload_pdfs.PDF_INVENTORY_FILE == drive_inventory.PDF_INVENTORY_FILE

    def test_the_inventory_has_exactly_one_writer(self):
        """步驟 2 不可以再寫這份清單。

        2026-12-14 審查抓到：它的掃描範圍是「本次 city 的硬碟」（`main(city=...)`
        會覆寫 SHARED_DRIVE_ID），寫下去就把步驟 1.5 那份（全部啟用城市）蓋成單一
        城市的，而且這條路徑上沒有「0 筆不覆寫」那道保護。
        """
        # 🔴 2026-12-29：原本是逐行比對字面 `save_pdf_inventory(`，只排除以 `#`
        # 開頭的行。那分不出「程式碼」和「文字說明」——PR #131 在 docstring 裡
        # 寫了一句「已沿著 scan_and_save() → save_pdf_inventory() 確認過」，這道網
        # 就當成第二個寫入者而紅。改成用 AST 找**真正的呼叫節點**：不再誤判註解與
        # docstring，而且比字面比對更嚴（`save_pdf_inventory (x)` 這種寫法字面網
        # 也抓不到，AST 抓得到）。
        hits = []
        own = os.path.join('geobingan_sync', 'drive_inventory.py')
        for dirpath, _dirs, files in os.walk(os.path.join(ROOT, 'geobingan_sync')):
            for name in files:
                if not name.endswith('.py'):
                    continue
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, ROOT)
                if rel == own:
                    continue                      # 定義在這裡，不算呼叫
                tree = ast.parse(open(path, encoding='utf-8').read(), filename=path)
                for node in ast.walk(tree):
                    if not isinstance(node, ast.Call):
                        continue
                    f = node.func
                    called = (f.id if isinstance(f, ast.Name)
                              else f.attr if isinstance(f, ast.Attribute) else None)
                    if called == 'save_pdf_inventory':
                        hits.append(f'{rel}:{node.lineno}')
        # 唯一的呼叫點在 drive_inventory.scan_and_save() 裡面（已排除），
        # 所以這裡應該一個都找不到。步驟 2 以前就是在這裡多寫一次。
        assert hits == [], f'inventory 不該有第二個寫入者：{hits}'

    def test_the_credentials_path_is_resolved_at_call_time_not_import_time(self, monkeypatch):
        """🔴 2026-12-14 外部審查：`.env` 是 config 匯入時才載入的。

        原本在模組層就讀 `os.environ['GOOGLE_CREDENTIALS']`，於是**只寫在 .env 裡**
        的自訂金鑰路徑會被忽略——而舊的上傳入口先載 config，所以同一台機器上
        步驟 2 正常、步驟 1.5 指回 repo 根目錄然後死掉。
        """
        assert not hasattr(drive_inventory, 'SERVICE_ACCOUNT_FILE'), \
            '匯入時就定案的常數又回來了'
        import geobingan_sync.config as config
        monkeypatch.setattr(config, 'GOOGLE_CREDENTIALS', '/tmp/from-dotenv.json',
                            raising=False)
        assert drive_inventory.service_account_file() == '/tmp/from-dotenv.json'

    def test_the_health_check_does_not_drag_in_google_at_import(self):
        """健檢是最後一道防線：google 套件壞掉不該讓它整支起不來。

        它只為了拿 `PDF_INVENTORY_FILE` 就會匯入 drive_inventory，所以那支的
        google 匯入一律放在用到的函式裡（2026-12-14 審查：PR 分支原本會在
        import health_check 時載入 40 個 google* 模組，main 分支是 0 個）。
        """
        import ast
        tree = ast.parse(open(drive_inventory.__file__, encoding='utf-8').read())
        module_level = []
        for node in tree.body:                    # 只看模組層，不看函式裡的
            if isinstance(node, ast.Import):
                module_level += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                module_level.append(node.module or '')
        offenders = [m for m in module_level
                     if m.split('.')[0] in ('google', 'googleapiclient')]
        assert offenders == [], f'google 套件又回到模組層了：{offenders}'

    def test_every_enabled_city_drive_is_scanned(self, monkeypatch):
        """`sync_permits`／`upload_pdfs` 都走 get_enabled_cities，這一步也要。

        「少掃一個城市」在月度趨勢的輸出上長得跟「報告變少了」一模一樣。
        """
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_enabled_cities',
                            lambda: [{'id': 'a', 'shared_drive_id': 'drive-a'},
                                     {'id': 'b', 'shared_drive_id': 'drive-b'}])
        monkeypatch.setattr(cc, 'resolve_city', lambda c: c)
        assert drive_inventory.enabled_drive_ids() == ['drive-a', 'drive-b']

        seen = []
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders',
                            lambda s, d: (seen.append(d), [])[1])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'id': d}])
        monkeypatch.setattr(drive_inventory, 'save_pdf_inventory', lambda p, path=None: True)
        pdfs, saved = drive_inventory.scan_and_save()
        assert seen == ['drive-a', 'drive-b']
        assert [p['id'] for p in pdfs] == ['drive-a', 'drive-b'], '兩個硬碟要合併'

    def test_a_partial_scan_is_not_written(self, monkeypatch):
        """其中一個硬碟掃到一半出錯 → 不寫半份清單（少一個城市＝假的下滑）。"""
        monkeypatch.setattr(drive_inventory, 'enabled_drive_ids', lambda: ['a', 'b'])
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])

        def _pdfs(s, f, d):
            if d == 'b':
                raise RuntimeError('drive b exploded')
            return [{'id': 'a1'}]

        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info', _pdfs)
        wrote = []
        monkeypatch.setattr(drive_inventory, 'save_pdf_inventory',
                            lambda p, path=None: wrote.append(p))
        with pytest.raises(RuntimeError):
            drive_inventory.scan_and_save()
        assert wrote == []

    def test_the_upload_step_shares_the_drive_id_rule(self):
        """空字串硬碟 ID 的判斷只有一份，不是兩份（審查：原本只修了搬家後那半）。"""
        src = python_code_only(
            os.path.join(ROOT, 'geobingan_sync', 'steps', 'upload_pdfs.py'))
        assert 'default_shared_drive_id' in src
        assert "SHARED_DRIVE_ID'," not in src, '又抄了第二份 fallback'

    def test_an_empty_config_value_is_not_an_answer(self, monkeypatch):
        """🔴 2026-12-14 worktree 實測：`.env` 不在時 config 給的是 `''`。

        原本（upload_pdfs）只接 `ImportError`，於是空字串一路傳到 Drive API 變成
        `driveId=`，換回一個看不出原因的 403。空字串要當成「沒設定」。
        """
        import geobingan_sync.config as config
        monkeypatch.setattr(config, 'SHARED_DRIVE_ID', '', raising=False)
        monkeypatch.delenv('SHARED_DRIVE_ID', raising=False)
        assert drive_inventory.default_shared_drive_id() == \
            drive_inventory.FALLBACK_SHARED_DRIVE_ID

    def test_the_environment_wins_over_the_fallback(self, monkeypatch):
        import geobingan_sync.config as config
        monkeypatch.setattr(config, 'SHARED_DRIVE_ID', '', raising=False)
        monkeypatch.setenv('SHARED_DRIVE_ID', 'from-env')
        assert drive_inventory.default_shared_drive_id() == 'from-env'

    def test_the_drive_id_is_passed_in_not_read_from_a_global(self):
        """上傳那支會用 `global SHARED_DRIVE_ID` 覆寫成 city 的值。

        搬家後若掃描函式仍讀自己模組的全域，多城市會靜默掃到錯的 drive——
        而「掃到錯的 drive」在輸出上長得跟「這個 drive 是空的」一模一樣。
        """
        import inspect
        for fn in (drive_inventory.list_all_folders,
                   drive_inventory.list_all_pdfs_with_folder_info):
            assert 'shared_drive_id' in inspect.signature(fn).parameters, fn.__name__
        # 模組層不准有這個名字：有的話，掃描函式遲早會「順手」讀它
        assert not hasattr(drive_inventory, 'SHARED_DRIVE_ID')


    def test_a_relative_credentials_path_is_anchored_to_the_repo(self, monkeypatch):
        """複審 N1：`config.GOOGLE_CREDENTIALS` 的預設是 `'./credentials.json'`。

        它永遠非空，所以後面的 `or` 都是死碼，而預設路徑會從「絕對」悄悄變成
        「相對 CWD」。排程那條路徑有 `cd "$SCRIPT_DIR"` 所以看不出來，從別的目錄
        手動跑就會找不到金鑰，而錯誤訊息還指著一個相對路徑。
        """
        import geobingan_sync.config as config
        monkeypatch.setattr(config, 'GOOGLE_CREDENTIALS', './credentials.json',
                            raising=False)
        resolved = drive_inventory.service_account_file()
        assert os.path.isabs(resolved), f'相對路徑沒有被接起來：{resolved}'
        assert resolved == str(drive_inventory.REPO_ROOT / 'credentials.json')

    def test_an_absolute_credentials_path_is_left_alone(self, monkeypatch):
        import geobingan_sync.config as config
        monkeypatch.setattr(config, 'GOOGLE_CREDENTIALS', '/etc/keys/sa.json',
                            raising=False)
        assert drive_inventory.service_account_file() == '/etc/keys/sa.json'

    def test_multiple_drives_tag_their_source(self, monkeypatch):
        """合併多個硬碟時，來源不可以消失（複審 N2 的那一半）。"""
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'x.pdf', 'folder_name': '110建字第1號'}])
        monkeypatch.setattr(drive_inventory, 'save_pdf_inventory', lambda p, path=None: True)

        pdfs, _ = drive_inventory.scan_and_save(drive_ids=['d1', 'd2'])
        assert [p['drive_id'] for p in pdfs] == ['d1', 'd2']

        single, _ = drive_inventory.scan_and_save(drive_ids=['d1'])
        assert 'drive_id' not in single[0], \
            '單一硬碟不要加欄位——4 萬多筆的清單已經 10 MB 了'

# ---------- 2. 排程腳本裡那一步不在任何分支底下 ----------

def _depth_at(lines, needle):
    """回傳含 needle 那一行所在的 if/case/loop 巢狀深度（0＝最外層）。"""
    depth = 0
    for line in lines:
        stripped = line.strip()
        if needle in line:
            return depth
        if re.match(r'^(if|case)\b', stripped) or re.match(r'^(for|while|until)\b', stripped):
            depth += 1
        elif re.match(r'^(fi|esac|done)\b', stripped):
            depth -= 1
    raise AssertionError(f'腳本裡找不到 {needle}')


class TestTheStepIsNotGated:

    def test_the_refresh_step_runs_at_the_top_level(self):
        lines = code_only(open(SCRIPT, encoding='utf-8').read()).splitlines()
        depth = _depth_at(lines, 'geobingan_sync.steps.refresh_pdf_inventory')
        assert depth == 0, (
            f'步驟 1.5 被包進第 {depth} 層分支裡了。它只要跟任何旗標綁在一起，'
            '清單就會在那個旗標亮起來的時候再凍結一次（2026-10-02 就是這樣）。')

    def test_it_comes_after_step_one_and_before_the_v2_gate(self):
        code = code_only(open(SCRIPT, encoding='utf-8').read())
        i_step1 = code.index('geobingan_sync.steps.sync_permits')
        i_refresh = code.index('geobingan_sync.steps.refresh_pdf_inventory')
        i_gate = code.index('STEP1_FAILED -ne 0')
        i_upload = code.index('geobingan_sync.steps.upload_pdfs')
        assert i_step1 < i_refresh < i_gate < i_upload, \
            '順序要是「步驟 1 → 清單 → 依賴步驟的跳過判斷 → 上傳」'

    def test_the_script_does_not_check_v2_before_refreshing(self):
        """步驟 1 與步驟 1.5 之間不可以出現 v2 的判斷。"""
        code = code_only(open(SCRIPT, encoding='utf-8').read())
        between = code[code.index('geobingan_sync.steps.sync_permits'):
                       code.index('geobingan_sync.steps.refresh_pdf_inventory')]
        assert 'V2_SKIPPED' not in between and 'v2_usable' not in between


# ---------- 3. 清單沒更新就不要算趨勢 ----------

class TestAStaleListIsNotUsedForTheTrend:

    def test_a_failed_scan_skips_the_trend_and_reports_it(self, monkeypatch):
        monkeypatch.setattr(drive_inventory, 'scan_and_save',
                            lambda *a, **k: ([{'id': 'p1'}], False))
        called = []
        monkeypatch.setattr(weekly_snapshot, 'check_monthly_activity_trend',
                            lambda **k: called.append(k))
        rc = refresh_pdf_inventory.main([])
        assert rc == 1, '沒更新就不是成功'
        assert called == [], '拿凍結的清單算出來的「下滑」就是 12/07 那則假警報'

    def test_a_good_scan_runs_the_trend_with_notify(self, monkeypatch):
        monkeypatch.setattr(drive_inventory, 'scan_and_save',
                            lambda *a, **k: ([{'id': 'p1'}], True))
        called = []
        monkeypatch.setattr(weekly_snapshot, 'check_monthly_activity_trend',
                            lambda **k: called.append(k))
        assert refresh_pdf_inventory.main(['--notify']) == 0
        assert called == [{'notify': True}]

    def test_an_empty_scan_does_not_overwrite_the_only_copy(self, tmp_path, monkeypatch):
        """掃到 0 筆是「沒量到」，不是「硬碟空了」。

        覆蓋上去的話，月度趨勢會從「停更」變成「歸零」——那比停更更糟，因為
        歸零看起來像一個真的訊號。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text('{"last_scan": "2026-12-01T10:00:00", "pdfs": [{"id": "old"}]}',
                       encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [])

        pdfs, saved = drive_inventory.scan_and_save(drive_ids=['d'])
        assert (pdfs, saved) == ([], False)
        assert 'old' in inv.read_text(encoding='utf-8'), '唯一一份清單被 0 筆蓋掉了'

    def test_a_crashing_scan_is_reported_without_a_traceback(self, monkeypatch, capsys):
        """Drive 抖一下不該把整輪記成失敗，但也不可以安靜。"""
        def _boom(*a, **k):
            raise RuntimeError('drive is sulking')

        monkeypatch.setattr(drive_inventory, 'scan_and_save', _boom)
        called = []
        monkeypatch.setattr(weekly_snapshot, 'check_monthly_activity_trend',
                            lambda **k: called.append(k))
        rc = refresh_pdf_inventory.main([])
        out = capsys.readouterr().out
        assert rc == 1 and called == []
        assert 'drive is sulking' in out and 'Traceback' not in out
        assert '雲端硬碟清單' in out, '要指向接手的那盞燈'


    def test_one_empty_drive_among_several_does_not_overwrite(self, tmp_path, monkeypatch,
                                                              capsys):
        """🔴 2026-12-14 第二輪外部審查：原本只擋「合併後總數為 0」。

        於是「台北 4 萬筆、第二個城市 0 筆」會被寫進去——而少一個城市在月度趨勢
        上長得就跟「報告變少了」一模一樣。那正是這整個 PR 要消滅的假訊號，
        只是換了一個入口。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text('{"last_scan": "2026-12-01T10:00:00", "pdfs": [{"id": "old"}]}',
                       encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [] if d == 'empty' else [{'name': 'a.pdf'}])

        pdfs, saved = drive_inventory.scan_and_save(drive_ids=['taipei', 'empty'])
        assert saved is False, '少一個城市的清單不可以落地'
        assert 'old' in inv.read_text(encoding='utf-8'), '現有清單被蓋掉了'
        out = capsys.readouterr().out
        assert 'empty' in out and '未取得 ≠ 0' in out
        assert '--allow-empty-drive' in out, '要告訴操作者怎麼放行'

    def test_an_empty_drive_can_be_allowed_when_it_is_named_and_new(self, tmp_path,
                                                                    monkeypatch):
        """剛啟用、還沒有報告的城市：要有出路，否則就變成一盞永遠亮著的燈。"""
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-13T10:00:00', 'pdfs': [
            {'name': 'a.pdf', 'folder_name': '110建字第0001號', 'drive_id': 'taipei'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [] if d == 'newcity' else
                            [{'name': 'a.pdf', 'folder_name': '110建字第0001號'}])

        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'newcity'], allow_empty_drives=['newcity'])
        assert saved is True and len(pdfs) == 1

    def test_the_flag_does_not_release_a_drive_that_had_data(self, tmp_path, monkeypatch,
                                                             capsys):
        """🔴 2026-12-14 第三輪外部審查：原本是一個布林的**全放行**。

        於是操作者為了剛啟用的 C 城市加上旗標時，同一輪碰巧掃到 0 筆的 B 硬碟也被
        一起放過——實測：舊清單 A 60 筆＋B 20 筆，帶旗標後寫進去只剩 A 的 60 筆，
        B 整個消失，健檢還回 ok、趨勢印出「11 月 0 份、下滑 100%」。
        那正是把「未取得」寫成「歸零」，而且新的掃描時間會把缺口蓋掉。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-13T10:00:00', 'pdfs': [
            {'name': 'a.pdf', 'folder_name': '110建字第0001號', 'drive_id': 'taipei'},
            {'name': 'b.pdf', 'folder_name': '120建字第0002號', 'drive_id': 'kaohsiung'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'a.pdf',
                                              'folder_name': '110建字第0001號'}]
                            if d == 'taipei' else [])

        # 操作者只想放行新城市，但高雄這一輪也掃到 0 筆
        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'kaohsiung', 'newcity'],
            allow_empty_drives=['newcity'])
        assert saved is False, '昨天還有資料的硬碟被一起放行了'
        assert 'kaohsiung' in inv.read_text(encoding='utf-8'), '高雄的資料不見了'
        out = capsys.readouterr().out
        assert 'kaohsiung' in out and '還有它的資料' in out

    def test_a_named_drive_that_had_data_is_still_blocked(self, tmp_path, monkeypatch,
                                                          capsys):
        """即使**指名**了，只要現有清單裡還有它的紀錄就不放行。

        這支是刻意隔離那一道：上面那支的高雄沒被指名，所以是被「未指名」擋下的，
        根本沒走到「曾經有資料」這條（2026-12-14 注入②當場抓到我的測試漏洞）。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-13T10:00:00', 'pdfs': [
            {'name': 'a.pdf', 'folder_name': '110建字第0001號', 'drive_id': 'taipei'},
            {'name': 'b.pdf', 'folder_name': '120建字第0002號', 'drive_id': 'kaohsiung'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'a.pdf',
                                              'folder_name': '110建字第0001號'}]
                            if d == 'taipei' else [])

        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'kaohsiung'], allow_empty_drives=['kaohsiung'])
        assert saved is False, '指名了也不該放行一個昨天還有資料的硬碟'
        assert '還有它的資料' in capsys.readouterr().out
        assert 'kaohsiung' in inv.read_text(encoding='utf-8')

    def test_an_unnamed_drive_is_not_released_by_someone_elses_flag(self, tmp_path,
                                                                   monkeypatch):
        """放行要指名。沒被指名的硬碟掃到 0 筆，照樣擋。"""
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-13T10:00:00', 'pdfs': [
            {'name': 'a.pdf', 'folder_name': '110建字第0001號', 'drive_id': 'taipei'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'a.pdf',
                                              'folder_name': '110建字第0001號'}]
                            if d == 'taipei' else [])
        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'brandnew'], allow_empty_drives=['someoneelse'])
        assert saved is False

    def test_an_untagged_inventory_blocks_release_because_it_cannot_be_attributed(
            self, tmp_path, monkeypatch, capsys):
        """單一硬碟掃出來的清單不帶 drive_id，所以無法歸屬——不能放行。

        現在正式那份就是這樣（43,925 筆、全部沒有 drive_id）。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-13T10:00:00', 'pdfs': [
            {'name': 'a.pdf', 'folder_name': '110建字第0001號'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'a.pdf',
                                              'folder_name': '110建字第0001號'}]
                            if d == 'taipei' else [])
        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'newcity'], allow_empty_drives=['newcity'])
        assert saved is False
        assert '無法確認' in capsys.readouterr().out

    def test_allowing_empty_drives_still_refuses_an_entirely_empty_result(self, tmp_path,
                                                                         monkeypatch):
        """放行旗標不可以變成「把沒量到寫成歸零」的後門。"""
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': '2026-12-01T10:00:00', 'pdfs': [
            {'name': 'old.pdf', 'folder_name': '110建字第0001號', 'drive_id': 'x'},
        ]}), encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [])

        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['a', 'b'], allow_empty_drives=['a', 'b'])
        assert saved is False
        assert 'old.pdf' in inv.read_text(encoding='utf-8')

    def test_the_step_passes_the_named_drives_through(self, monkeypatch):
        seen = {}
        monkeypatch.setattr(drive_inventory, 'scan_and_save',
                            lambda **kw: (seen.update(kw), ([1], True))[1])
        monkeypatch.setattr(weekly_snapshot, 'check_monthly_activity_trend', lambda **k: None)
        refresh_pdf_inventory.main([])
        assert seen == {'allow_empty_drives': []}
        refresh_pdf_inventory.main(['--allow-empty-drive', 'newcity'])
        assert seen == {'allow_empty_drives': ['newcity']}

    def test_an_unreadable_inventory_blocks_release(self, tmp_path, monkeypatch, capsys):
        """🔴 2026-12-14 第四輪外部審查：**清單損毀時反而最容易放行**。

        `drives_with_existing_records()` 讀不到就回 `(set(), False)`，而呼叫端把它
        讀成「確認沒有既有資料」。實測（Codex）：把正式 43,925 筆分流、11 月的 690 筆
        分給 B，清單可讀時 saved=False，清單損毀時 saved=True、只剩 43,235 筆，
        健檢回 ok、趨勢印「2026-11 = 0、下滑 100%」。
        「讀不到」和「確認沒有」必須分開——沒查過不算通過。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text('{ not json', encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'a.pdf',
                                              'folder_name': '110建字第0001號'}]
                            if d == 'taipei' else [])
        pdfs, saved = drive_inventory.scan_and_save(
            drive_ids=['taipei', 'newcity'], allow_empty_drives=['newcity'])
        assert saved is False
        assert '讀不到或內容不可用' in capsys.readouterr().out

    def test_attribution_distinguishes_unknown_from_none(self, tmp_path):
        """三種狀態要分得開：確認沒有、無法歸屬、問不準。"""
        f = tmp_path / 'inv.json'
        import json as _json

        f.write_text(_json.dumps({'pdfs': [
            {'name': 'a.pdf', 'folder_name': 'x', 'drive_id': 'taipei'}]}), encoding='utf-8')
        assert drive_inventory.drives_with_existing_records(str(f)) == ({'taipei'}, False, True)

        f.write_text(_json.dumps({'pdfs': [{'name': 'a.pdf', 'folder_name': 'x'}]}),
                     encoding='utf-8')
        assert drive_inventory.drives_with_existing_records(str(f)) == (set(), True, True)

        f.write_text('{ not json', encoding='utf-8')
        assert drive_inventory.drives_with_existing_records(str(f)) == (set(), False, False)

        f.write_text(_json.dumps({'pdfs': [None]}), encoding='utf-8')
        assert drive_inventory.drives_with_existing_records(str(f)) == (set(), False, False)

        # 檔案不存在＝第一次掃描，沒有東西會被弄丟，算「問得準」
        assert drive_inventory.drives_with_existing_records(
            str(tmp_path / 'nope.json')) == (set(), False, True)

    def test_the_producer_refuses_to_publish_a_list_it_knows_is_broken(self, tmp_path,
                                                                      monkeypatch, capsys):
        """🔴 第四輪審查：原本只有讀取端在驗，產生端照樣覆寫。

        實測（Codex）：把正式 43,925 筆的最後一筆 name 改成 None，`scan_and_save`
        仍 saved=True、蓋掉舊清單，然後趨勢那端才印「清單不可用」——舊的已經沒了，
        而排程拿到的仍是成功。
        """
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text('{"last_scan": "2026-12-01T10:00:00", "pdfs": '
                       '[{"name": "old.pdf", "folder_name": "110建字第0001號"}]}',
                       encoding='utf-8')
        monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(drive_inventory, 'get_drive_service', lambda: object())
        monkeypatch.setattr(drive_inventory, 'list_all_folders', lambda s, d: [])
        monkeypatch.setattr(drive_inventory, 'list_all_pdfs_with_folder_info',
                            lambda s, f, d: [{'name': 'ok.pdf', 'folder_name': '110建字第0001號'},
                                             {'name': None, 'folder_name': '110建字第0002號'}])
        pdfs, saved = drive_inventory.scan_and_save(drive_ids=['taipei'])
        assert saved is False
        assert 'old.pdf' in inv.read_text(encoding='utf-8'), '舊清單被一份不能用的蓋掉了'
        assert '掃描結果不可用' in capsys.readouterr().out

    def test_the_v2_gate_is_never_consulted(self, monkeypatch):
        """這一步從頭到尾不問 v2 能不能用。問了就有機會被擋。"""
        import geobingan_sync.v2_guard as guard

        def _explode(*a, **k):
            raise AssertionError('步驟 1.5 去問了 v2 閘門')

        monkeypatch.setattr(guard, 'v2_unusable_reason', _explode)
        monkeypatch.setattr(guard, 'refuse_if_v2_unusable', _explode)
        monkeypatch.setattr(drive_inventory, 'scan_and_save', lambda *a, **k: ([1], True))
        monkeypatch.setattr(weekly_snapshot, 'check_monthly_activity_trend', lambda **k: None)
        assert refresh_pdf_inventory.main([]) == 0


# ---------- 4. 趨勢檢查只有一個呼叫端 ----------

def test_the_trend_has_exactly_one_caller():
    """兩個呼叫端＝兩份進度，遲早有一份漏掉（CLAUDE.md「一題只寫一份進度」的同一個形狀）。

    特別是 `weekly_snapshot.main()`：它前面有 v2 閘門，留在那裡就等於這項檢查
    會隨 v2 消失。
    """
    hits = []
    for dirpath, _dirs, files in os.walk(os.path.join(ROOT, 'geobingan_sync')):
        for name in files:
            if not name.endswith('.py'):
                continue
            path = os.path.join(dirpath, name)
            for i, line in enumerate(open(path, encoding='utf-8'), 1):
                if 'check_monthly_activity_trend(' not in line:
                    continue                       # 只數呼叫，不數匯入與說明
                if line.lstrip().startswith(('#', 'def ')):
                    continue
                hits.append(f'{os.path.relpath(path, ROOT)}:{i}')
    assert len(hits) == 1, f'呼叫端不只一個：{hits}'
    assert 'refresh_pdf_inventory' in hits[0], f'呼叫端應該是不受 v2 影響的那一步，實際是 {hits[0]}'


# ---------- 5. 已經退場的 v2 設定不可以打死清單掃描 ----------

#: 在**全新 process** 裡把步驟 1.5 跑完一次。
#:
#: 一定要新 process：這條缺陷發生在 `geobingan_sync.config` **第一次匯入**的那
#: 一瞬間。同一個 process 裡 config 早就匯入成功了，之後再怎麼 monkeypatch 都
#: 複製不出來——這也正是 `test_the_v2_gate_is_never_consulted` 抓不到它的原因
#: （那支把 `scan_and_save` 整個換掉，根本沒走到讀設定那一步）。
_FRESH_RUN_DRIVER = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])

from geobingan_sync import drive_inventory, step_results
from geobingan_sync.steps import refresh_pdf_inventory
from geobingan_sync.steps import weekly_snapshot

# 不碰網路、不碰正式 state、不碰任何對外通道：Drive 服務、兩支列舉、趨勢檢查
# 全部換成合成值，清單也寫到 argv[2] 給的暫存路徑。
#
# 🔴 2026-12-29：`step_results._BASE` 也要在這裡改。conftest 的 autouse fixture
# 只管得到測試自己那個 process，而這支是**子行程**——它的 cwd 是 repo 根，
# `./state` 就是正式目錄。步驟 1.5 開始寫 `step_result_inventory.json` 之後
# （pdf-sync/Z-1228-1），上面那句「不碰正式 state」當場變成假的，是
# `tests/conftest.py` 的全套快照對帳把它抓出來的。
step_results._BASE = os.path.join(os.path.dirname(sys.argv[2]), 'step_results')
drive_inventory.PDF_INVENTORY_FILE = sys.argv[2]
drive_inventory.get_drive_service = lambda: object()
drive_inventory.list_all_folders = lambda service, did: [{'id': 'f1', 'name': 'A-123'}]
drive_inventory.list_all_pdfs_with_folder_info = lambda service, folders, did: [
    {'id': 'p1', 'name': 'x.pdf', 'folder_name': 'A-123',
     'modifiedTime': '2026-12-01T00:00:00.000Z'}]
trend_calls = []
weekly_snapshot.check_monthly_activity_trend = lambda **k: trend_calls.append(k)

rc = refresh_pdf_inventory.main([])
print('RESULT ' + json.dumps({'rc': rc,
                              'saved': os.path.exists(sys.argv[2]),
                              'trend': len(trend_calls),
                              # 🔴 第六輪審查：沒有這一項的話，日後只要有人讓掃描
                              # 路徑不再碰 config（例如把 drive id 快取起來），下面
                              # 整組行為測試會繼續全綠，而實際上什麼都沒在測。
                              'config_imported': 'geobingan_sync.config' in sys.modules}))
'''

#: 只匯入告警模組、什麼都不送。`config` 匯不進來時 `notify` 的 fallback 分支只接
#: `ImportError`，接不住 `ValueError`——所以「設定壞掉」會連通知你的那條路一起斷。
_NOTIFY_IMPORT_DRIVER = r'''
import json, sys
sys.path.insert(0, sys.argv[1])
try:
    from geobingan_sync import notify
    print('RESULT ' + json.dumps({'imported': True,
                                  'smtp_port': notify.ALERT_SMTP_PORT,
                                  'macos_notify': notify.ENABLE_MACOS_NOTIFY}))
except BaseException as e:
    print('RESULT ' + json.dumps({'imported': False,
                                  'error': type(e).__name__ + ': ' + str(e)}))
'''


def _run_fresh(tmp_path, env_overrides, source=None, extra_argv=()):
    """在全新 process 裡跑一支驅動腳本，回 `(結果 dict, stdout, stderr)`。"""
    import json as _json
    import subprocess

    driver = tmp_path / 'driver.py'
    driver.write_text(source or _FRESH_RUN_DRIVER, encoding='utf-8')
    inventory = tmp_path / 'inv.json'

    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env.update(env_overrides)
    # 注意：子行程還是會載入正式 `.env`。`load_dotenv` 預設 `override=False`，
    # 也就是「已經在 os.environ 裡的 key 一律跳過」，而空字串也算在裡面——
    # 所以這裡塞的壞值不會被 `.env` 的正式值蓋掉，注入是真的有生效。
    # （`test_the_control_a_valid_value_also_passes` 就是用來證明這件事的對照組。）

    argv = [sys.executable, str(driver), ROOT, str(inventory), *extra_argv]
    proc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=120)
    result = None
    for line in proc.stdout.splitlines():
        if line.startswith('RESULT '):
            result = _json.loads(line[len('RESULT '):])
    return result, proc.stdout, proc.stderr


def _run_step_one_point_five(tmp_path, env_overrides):
    """用給定的環境變數跑一次步驟 1.5。"""
    return _run_fresh(tmp_path, env_overrides)


#: config 模組層七個數值設定的名字與正式用途。**行為測試要逐個跑**，不是只跑一個
#: 再靠原始碼字串斷言守其他六個（第六輪審查實測：換個拼法就能把缺陷裝回去而全套仍全綠）。
_NUMERIC_SETTINGS = ['DAYS_AGO', 'MAX_UPLOADS', 'DELAY_BETWEEN_UPLOADS',
                     'COST_PER_REPORT_USD', 'DAILY_BUDGET_USD', 'BUDGET_CONFIRM_USD',
                     'ALERT_SMTP_PORT']


class TestARetiredV2SettingCannotKillTheScan:
    """🔴 2026-12-21 外部審查（Codex 第五輪）：v2 的設定還是能擋死清單掃描。

    `config.py` 原本寫 `float(os.environ.get('DAILY_BUDGET_USD', '20'))`，而
    `os.environ.get` 只有在變數**不存在**時才給預設值。v2 關站後把 `.env` 裡那行
    留成 `DAILY_BUDGET_USD=`（最自然的動作）拿到的是 `''`，`float('')` 當場
    `ValueError`——而匯入 config 的人只接 `ImportError`（`drive_inventory` 三處、
    `notify` 一處），於是這個**純屬 v2** 的設定會打死步驟 1.5 的掃描與整條 email
    告警通道。清單又開始停更，正是這支 PR 要根治的那個故障，從另一個洞進來。
    """

    @pytest.mark.parametrize('bad', ['', '   ', 'abc', '20 USD'])
    def test_a_blank_or_broken_v2_budget_does_not_stop_the_scan(self, tmp_path, bad):
        result, out, err = _run_step_one_point_five(
            tmp_path, {'DAILY_BUDGET_USD': bad})
        assert result is not None, f'步驟 1.5 根本沒跑完\nstdout:\n{out}\nstderr:\n{err}'
        assert result['rc'] == 0, f'掃描被 v2 設定擋掉了（{bad!r}）\n{out}\n{err}'
        assert result['saved'] is True, '清單沒寫出來'
        assert result['trend'] == 1, '月度趨勢沒跑到'
        assert result['config_imported'] is True, \
            '這一輪根本沒匯入 config——那這支測試什麼都沒在測'

    def test_the_control_a_valid_value_also_passes(self, tmp_path):
        """對照組：harness 本身是會過的，上面四個不是被 harness 弄壞的。"""
        result, out, err = _run_step_one_point_five(tmp_path, {'DAILY_BUDGET_USD': '20'})
        assert result == {'rc': 0, 'saved': True, 'trend': 1, 'config_imported': True}, f'{result}\n{out}\n{err}'

    def test_a_broken_value_says_so_instead_of_failing_silently(self, tmp_path):
        """用預設值頂替是刻意的取捨，但不可以無聲——錯的門檻值要看得見。"""
        _result, _out, err = _run_step_one_point_five(
            tmp_path, {'DAILY_BUDGET_USD': 'abc'})
        assert 'DAILY_BUDGET_USD' in err, f'沒有任何警告：{err!r}'

    @pytest.mark.parametrize('blank', ['', '   '])
    def test_blanking_a_retired_setting_is_quiet(self, tmp_path, blank):
        """v2 關站後把六個設定清空是**正常操作**，不是設定錯誤。

        所以空值走的是「沒設定」那條路、不是「值壞了」那條：清空之後不該每一輪
        都噴一次警告，否則六個設定＝每輪六行雜訊，真正的警告會被淹掉。
        （這一條就是 `numeric_setting` 裡 `raw.strip()` 那半在守的——把它改成
        `raw == ''` 的話，`'   '` 會掉進錯誤分支、印出一則不該有的警告。）
        """
        result, out, err = _run_step_one_point_five(
            tmp_path, {'DAILY_BUDGET_USD': blank})
        assert result == {'rc': 0, 'saved': True, 'trend': 1, 'config_imported': True}, f'{result}\n{out}\n{err}'
        assert 'DAILY_BUDGET_USD' not in err, f'清空設定不該告警：{err!r}'

    @pytest.mark.parametrize('setting', _NUMERIC_SETTINGS)
    def test_every_numeric_setting_can_be_blanked(self, tmp_path, setting):
        """**七個設定逐個都要有自己的行為回歸**，不是只測一個再靠字串斷言守其他六個。

        🔴 第六輪外部審查實測出來的洞：原本只有 `DAILY_BUDGET_USD` 有行為測試，
        其餘六個只靠 `test_the_rule_lives_in_one_place` 的字面比對守——而把任何一個
        改成 `int(os.getenv(...))` 就能把缺陷整條裝回去，同時全套 1467 支仍然全綠。
        一個 case 約 0.05 秒，七個一起跑的成本可以忽略，沒有理由不逐個釘。
        """
        result, out, err = _run_step_one_point_five(tmp_path, {setting: ''})
        assert result is not None, f'步驟 1.5 沒跑完\nstdout:\n{out}\nstderr:\n{err}'
        assert result['rc'] == 0, f'清空 {setting} 擋掉了掃描\n{out}\n{err}'
        assert result['saved'] is True, f'清空 {setting} 之後清單沒寫出來'
        assert result['config_imported'] is True, '這一輪根本沒匯入 config'

    def test_no_numeric_setting_is_parsed_inline(self):
        """`config.py` 模組層不准有「直接把環境變數丟進 `int`/`float` 」的寫法。

        🔴 這支原本是字面比對（`"int ( os . environ . get"`），第六輪審查**實測**它
        擋不住 `int(os.getenv(...))`、`float(os.environ['X'])`、以及
        `raw = os.environ.get(...)` 之後再 `int(raw)` 的兩段式——換個拼法就能把缺陷
        裝回去而全套全綠。改用 AST：看的是「這個 cast 的引數是不是在讀環境變數」，
        不是「原始碼長得像不像那一串字」。
        """
        import ast
        casts = {'int', 'float', 'Decimal'}

        def reads_env(node):
            """這個運算式會不會去讀環境變數（os.environ / os.getenv，含兩段式）。"""
            for sub in ast.walk(node):
                if isinstance(sub, ast.Attribute) and sub.attr == 'environ':
                    return True
                if isinstance(sub, ast.Name) and sub.id == 'environ':
                    return True
                if isinstance(sub, ast.Attribute) and sub.attr == 'getenv':
                    return True
                if isinstance(sub, ast.Name) and sub.id == 'getenv':
                    return True
            return False

        for rel in ('config.py', 'notify.py'):
            path = os.path.join(ROOT, 'geobingan_sync', rel)
            tree = ast.parse(open(path, encoding='utf-8').read())
            # 先記下模組裡每個「從環境變數拿來的」區域名字，才抓得到兩段式。
            env_names = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and reads_env(node.value):
                    for tgt in node.targets:
                        if isinstance(tgt, ast.Name):
                            env_names.add(tgt.id)
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                    continue
                if node.func.id not in casts or not node.args:
                    continue
                arg = node.args[0]
                tainted = reads_env(arg) or (
                    isinstance(arg, ast.Name) and arg.id in env_names)
                assert not tainted, (
                    f'{rel}:{node.lineno} 又直接解析環境變數了'
                    f'（{node.func.id}(...)）——空字串會讓匯入當場炸掉，'
                    f'請改走 geobingan_sync.numeric_setting')

    def test_the_rule_lives_in_one_place(self):
        """數值與布林的解析規則各只有一份，而且兩個模組共用同一支。"""
        for rel in ('config.py', 'notify.py'):
            src = python_code_only(os.path.join(ROOT, 'geobingan_sync', rel))
            assert 'numeric_setting' in src, f'{rel} 沒在用共用的數值規則'
            assert 'bool_setting' in src, f'{rel} 自己抄了一份布林判定'
        # 兩處原本各抄一份的布林寫法不准再出現。
        for rel in ('config.py', 'notify.py'):
            src = python_code_only(os.path.join(ROOT, 'geobingan_sync', rel))
            assert ". lower ( ) == 'true'" not in src.replace('\n', ' '), \
                f'{rel} 又自己判一次 true'

    def test_a_blank_boolean_is_not_a_false(self, tmp_path):
        """🔴 第六輪：`ENABLE_MACOS_NOTIFY=` → `''.lower() == 'true'` → **False**。

        而「沒設定」是 True。清空一行就無聲關掉一條通知通道——跟數值那條同一個
        毛病，只是數值收斂了、布林沒有。
        """
        result, out, err = _run_fresh(tmp_path, {'ENABLE_MACOS_NOTIFY': ''},
                                      source=_NOTIFY_IMPORT_DRIVER)
        assert result is not None, f'{out}\n{err}'
        assert result['imported'] is True, f"告警模組匯不進來：{result.get('error')}"
        assert result['macos_notify'] is True, '清空設定把通知通道無聲關掉了'
        # 明寫 false 還是要關得掉——不可以為了修空值把人家的設定也吃掉。
        off, _o, _e = _run_fresh(tmp_path, {'ENABLE_MACOS_NOTIFY': 'false'},
                                 source=_NOTIFY_IMPORT_DRIVER)
        assert off['macos_notify'] is False, '明寫 false 卻關不掉'

    @pytest.mark.parametrize('bad', ['', 'not-a-port'])
    def test_the_alert_channel_survives_a_broken_setting(self, tmp_path, bad):
        """掃描活下來只是一半；**告警通道活下來才是更糟的那一半**。

        🔴 第六輪審查指出：原本的測試全程跑 `refresh_pdf_inventory.main([])`，
        從頭到尾沒碰 `geobingan_sync.notify`——而 commit 自己說「連通知你的那條路
        都是斷的」才是嚴重的地方。那句話當時沒有任何測試釘住。
        `notify` 的 fallback 只接 `ImportError`，接不住 config 丟的 `ValueError`。
        """
        result, out, err = _run_fresh(tmp_path, {'ALERT_SMTP_PORT': bad},
                                      source=_NOTIFY_IMPORT_DRIVER)
        assert result is not None, f'{out}\n{err}'
        assert result['imported'] is True, \
            f"ALERT_SMTP_PORT={bad!r} 打死了告警通道：{result.get('error')}"
        assert result['smtp_port'] == 465

    def test_blanking_the_upload_cap_is_not_silent(self, tmp_path):
        """🔴 第六輪：`MAX_UPLOADS` 是七個裡唯一「預設值＝最寬鬆」的那一個。

        0 在 `upload_pdfs` 的語意是**不限上傳筆數**（正式 `.env` 是 25）。這支
        PR 之前，清空它會讓 config 匯入當場炸掉＝不上傳（以當機的方式 fail-closed）；
        改成頂替預設值之後變成無聲取消上限（fail-open），方向正好相反。
        所以「清空退場設定要安靜」這條規則對它要有例外：清空必須出聲。
        """
        _r, _out, err = _run_step_one_point_five(tmp_path, {'MAX_UPLOADS': ''})
        assert 'MAX_UPLOADS' in err, f'取消上限是無聲的：{err!r}'
        # 其他六個清空仍然必須安靜（別為了這一個把雜訊開回來）。
        for quiet in ('DAILY_BUDGET_USD', 'DAYS_AGO'):
            _r2, _o2, err2 = _run_step_one_point_five(tmp_path, {quiet: ''})
            assert quiet not in err2, f'{quiet} 清空不該告警：{err2!r}'

    def test_a_broken_dotenv_does_not_stop_the_scan(self, tmp_path):
        """🔴 第六輪：`load_dotenv()` 也會丟非 ImportError，而且比七個設定更早執行。

        `.env` 混進非 UTF-8 位元組 → `UnicodeDecodeError`（`ValueError` 的子類）。
        接不住的話後果跟剛修掉的那條一模一樣：掃描死掉、告警通道一起死。

        做法：把 package **複製**（不是 symlink）到一個假的 repo 根目錄，只有 `.env`
        是我們自己放的壞檔，正式那份完全不碰。一定要複製——`REPO_ROOT` 是
        `Path(__file__).resolve()` 算的，而 `resolve()` 會解開 symlink，連過去的話
        根目錄會指回真的 worktree，壞掉的 `.env` 根本沒被讀到（第一版就是這樣，
        測試誤報成「已經擋住了」）。
        """
        import shutil

        fake_root = tmp_path / 'fake_repo'
        fake_root.mkdir()
        shutil.copytree(os.path.join(ROOT, 'geobingan_sync'),
                        fake_root / 'geobingan_sync',
                        ignore=shutil.ignore_patterns('__pycache__'))
        driver = _NOTIFY_IMPORT_DRIVER.replace(
            'sys.path.insert(0, sys.argv[1])',
            f'sys.path.insert(0, {str(fake_root)!r})')

        # 對照組：假根目錄放一份好的 .env，應該安靜地匯入成功。
        (fake_root / '.env').write_text('ALERT_EMAIL_TO=a@b.c\n', encoding='utf-8')
        ok, out, err = _run_fresh(tmp_path, {}, source=driver)
        assert ok is not None and ok['imported'] is True, f'{out}\n{err}'
        assert '.env' not in err, f'好的 .env 不該出聲：{err!r}'

        # 壞掉的 .env：非 UTF-8 位元組。
        (fake_root / '.env').write_bytes(b'ALERT_EMAIL_TO=a@b.c\nJWT=\xff\xfe\n')
        broken, out2, err2 = _run_fresh(tmp_path, {}, source=driver)
        assert broken is not None, f'{out2}\n{err2}'
        assert broken['imported'] is True, \
            f"壞掉的 .env 打死了告警通道：{broken.get('error')}"
        assert '.env' in err2, f'讀不到 .env 應該要出聲：{err2!r}'
