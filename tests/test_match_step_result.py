"""步驟 2.5 失敗時不可以無聲降級（Q-226）。

2026-12-31 10:00 那輪實際發生的事：`riskmap.today` 兩次 ReadTimeout →
`build_registry()` 拋例外 → `run_weekly_sync.sh:378–380` 印一行
「⚠️ 名稱比對失敗，使用現有 registry 繼續」就往下走。然後**到此為止**——

  * `state/permit_registry.json` 停在 2026-12-29 10:14，整整少一輪；
  * 執行摘要只印「狀態: ✅ 成功」，沒有任何欄位講得出 2.5 的成敗；
  * `sync_status.json` 那筆 history 的 `errors` 是 `None`；
  * `health_check.py` 全檔 grep「registry」**零命中**，健檢永遠不會提它；
  * 快照趨勢還印「名稱覆蓋：→ 不變」——那個「不變」是**資料沒更新**造成的，
    不是現實沒變。讀的人會當成一切正常，比不印還糟。

降級設計沒有錯（2.5 掛掉不該拖垮整輪），錯的是降級之後**四個出口一起失聲**。
所以這支測的是：產生端有沒有把成敗寫下來、健檢亮不亮、摘要講不講得出來，以及
趨勢那兩行在資料沒更新時**不准說「不變」**。最後一項是本題核心，沒有它等於沒修。
"""
import json
import os
import pathlib
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import health_check
from geobingan_sync import permit_registry, step_results, step_round
from geobingan_sync.sync_status import format_match_line

#: 時鐘一律凍結：判燈不可以取決於今天幾號（feedback_tests_freeze_clock）。
NOW = datetime(2026, 12, 31, 10, 16)

#: registry 的「版本」＝ 全部 entry 裡最新的 `updated_at`。計數要跟這個值綁在
#: 一起，對不上就代表中間 registry 又被成功重建過、連續已經斷了。
V1 = '2026-12-29T10:14:18.604781'
V2 = '2026-12-31T10:12:00.000000'


def _registry(stamp, permits=3, named=2):
    """一份長得像正式 registry 的資料：扁平 dict、每筆帶 `updated_at`。"""
    out = {}
    for i in range(permits):
        out[f'11{i}建字第000{i}號'] = {
            'name': f'測試建案{i}' if i < named else '',
            'updated_at': stamp,
            'source_url': 'https://example.invalid/x',
        }
    return out


@pytest.fixture(autouse=True)
def _no_real_registry(monkeypatch, tmp_path_factory):
    """這一檔不得讀到正式／worktree 的 `state/permit_registry.json`。

    產生端與健檢都會讀它當版本，不擋的話測試結果會取決於本機今天有沒有跑過
    步驟 2.5（同 `test_inventory_step_result` 那支 `_no_real_inventory_file`）。
    **兩個常數都要改**：`match_permits.REGISTRY_FILE` 是匯入時抓下來的字串快照，
    只改 `permit_registry` 那一個的話 `build_registry()` 還是會寫到正式路徑。
    """
    fake = tmp_path_factory.mktemp('noreg') / 'permit_registry.json'  # 刻意不建立
    monkeypatch.setattr(permit_registry, 'REGISTRY_FILE', str(fake))
    from geobingan_sync.steps import match_permits
    monkeypatch.setattr(match_permits, 'REGISTRY_FILE', str(fake))


@pytest.fixture
def reg_path(monkeypatch, tmp_path):
    """可寫的 registry 路徑，並讓兩個常數都指過去。"""
    p = tmp_path / 'permit_registry.json'
    monkeypatch.setattr(permit_registry, 'REGISTRY_FILE', str(p))
    from geobingan_sync.steps import match_permits
    monkeypatch.setattr(match_permits, 'REGISTRY_FILE', str(p))
    return p


def _write_result(base, **fields):
    """直接擺一份結果檔（模擬上一輪留下的帳）。"""
    payload = {'ok': False, 'pending': False, 'consecutive_failures': 0,
               'registry_version': V1, 'version_known': True, 'pid': None,
               'reason': None, 'permits': None, 'named': None}
    payload.update(fields)
    pathlib.Path(base).mkdir(parents=True, exist_ok=True)
    path = pathlib.Path(step_results.path_for(step_results.MATCH, str(base)))
    path.write_text(json.dumps(dict(payload, generated_at=NOW.isoformat())),
                    encoding='utf-8')
    return path


class TestTheRegistryVersion:
    """版本的三態必須分得開，否則一次讀檔失敗就會把連續失敗次數洗掉。"""

    def test_a_missing_file_is_a_confirmed_absence(self, tmp_path):
        assert permit_registry.version(str(tmp_path / 'nope.json')) is None

    def test_an_empty_registry_is_a_confirmed_absence(self, reg_path):
        reg_path.write_text('{}', encoding='utf-8')
        assert permit_registry.version(str(reg_path)) is None

    def test_a_broken_file_is_unknown_not_absent(self, reg_path):
        reg_path.write_text('{"a": ', encoding='utf-8')
        assert permit_registry.version(str(reg_path)) is step_round.UNKNOWN_VERSION

    def test_a_list_is_unknown(self, reg_path):
        reg_path.write_text('[]', encoding='utf-8')
        assert permit_registry.version(str(reg_path)) is step_round.UNKNOWN_VERSION

    def test_entries_without_a_stamp_are_unknown_not_absent(self, reg_path):
        """舊格式（沒有 `updated_at`）是「問不出版本」，不是「沒有版本」。

        壓成 `None` 的話，升級那一刻會被當成版本變動而把累積的失敗次數歸零。
        """
        reg_path.write_text(json.dumps({'114建字第0001號': {'name': 'x'}}),
                            encoding='utf-8')
        assert permit_registry.version(str(reg_path)) is step_round.UNKNOWN_VERSION

    def test_the_version_is_the_newest_stamp(self, reg_path):
        data = _registry(V1)
        data['114建字第9999號'] = {'name': 'y', 'updated_at': V2}
        reg_path.write_text(json.dumps(data), encoding='utf-8')
        assert permit_registry.version(str(reg_path)) == V2

    def test_the_version_does_not_come_from_the_file_mtime(self, reg_path):
        """改 mtime 不可以改變版本——別的程式碰同一個檔、校時、備份還原都會動 mtime。"""
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        before = permit_registry.version(str(reg_path))
        os.utime(str(reg_path), (0, 0))
        assert permit_registry.version(str(reg_path)) == before == V1


class TestTheStatsSayUnavailableNotZero:
    """**未取得 ≠ 0**：摺成 0 就是 `step_results` 檔頭那三個 grep 計數的翻版。"""

    def test_a_broken_file_gives_none_not_zero(self, reg_path):
        reg_path.write_text('{"a": ', encoding='utf-8')
        assert permit_registry.stats(str(reg_path)) == {'permits': None,
                                                        'named': None}

    def test_a_missing_file_gives_none_not_zero(self, tmp_path):
        assert permit_registry.stats(str(tmp_path / 'nope.json')) == {
            'permits': None, 'named': None}

    def test_a_real_registry_is_counted(self, reg_path):
        reg_path.write_text(json.dumps(_registry(V1, permits=5, named=3)),
                            encoding='utf-8')
        assert permit_registry.stats(str(reg_path)) == {'permits': 5, 'named': 3}


class TestTheLedgerIsSharedWithStepOneAndAHalf:
    """帳本只有一份——規則複製第二份就一定會漂開（這支就是為了擋那件事）。"""

    def test_both_steps_use_the_same_module(self):
        from geobingan_sync.steps import match_permits, refresh_pdf_inventory
        assert match_permits._LEDGER.__class__ is step_round.RoundLedger
        assert refresh_pdf_inventory._LEDGER.__class__ is step_round.RoundLedger
        assert match_permits._LEDGER is not refresh_pdf_inventory._LEDGER

    def test_the_two_steps_write_to_different_files(self):
        assert step_results.path_for(step_results.MATCH) != \
            step_results.path_for(step_results.INVENTORY)
        assert step_results.path_for(step_results.MATCH).endswith(
            'step_result_match.json')

    def test_the_inventory_schema_field_names_did_not_change(self):
        """步驟 1.5 的結果檔**已經在正式環境裡**（2026-12-31 10:07 首次產生）。

        欄位改名等於新版讀不到舊帳，連續次數會在升級那一刻悄悄歸零。
        """
        from geobingan_sync.steps import refresh_pdf_inventory
        assert refresh_pdf_inventory._LEDGER.version_field == 'inventory_scan'
        assert refresh_pdf_inventory._LEDGER.known_field == 'scan_known'


class TestTheCounterCountsRounds:
    """連續輪數的加減規則（與步驟 1.5 同一套，這裡驗它在步驟 2.5 也成立）。"""

    def test_a_failure_adds_one(self, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=1, registry_version=V1)
        out = match_permits.record_result(False, reason='ReadTimeout',
                                         began_with=1, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2
        assert out['reason'] == 'ReadTimeout'
        assert out['ok'] is False

    def test_a_rebuild_zeroes_it(self, reg_path, tmp_path):
        """版本從 V1 變成 V2＝中間真的重建過＝連續斷掉。"""
        from geobingan_sync.steps import match_permits
        reg_path.write_text(json.dumps(_registry(V2)), encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=2, registry_version=V1)
        out = match_permits.record_result(True, began_with=2, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 0
        assert out['registry_version'] == V2

    def test_a_self_claimed_success_without_a_new_version_keeps_the_count(
            self, reg_path, tmp_path):
        """🔴 第三輪審查那條：`ok=True` 不可以無條件歸零。

        版本沒動代表 registry 其實沒有被重建，這一輪不算成功也不算又失敗一輪。
        """
        from geobingan_sync.steps import match_permits
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=2, registry_version=V1)
        out = match_permits.record_result(True, began_with=2, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2

    def test_an_unreadable_version_does_not_wipe_the_count(self, reg_path,
                                                          tmp_path):
        """🔴 第三輪審查那條的另一半：讀不到版本是「不知道」，不是「變了」。"""
        from geobingan_sync.steps import match_permits
        reg_path.write_text('{"a": ', encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=2, registry_version=V1)
        out = match_permits.record_result(False, reason='boom', began_with=2,
                                         base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 3
        assert out['registry_version'] == V1      # 沿用，不寫成 None
        assert out['version_known'] is True

    def test_a_killed_round_is_counted_by_the_next_one(self, reg_path, tmp_path):
        """看門狗 SIGKILL：try/except 兩條出口都不會走，要由下一輪開頭回頭認定。"""
        from geobingan_sync.steps import match_permits
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=1, registry_version=V1,
                      pending=True, pid=999999)   # 早就不存在的 PID
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2
        assert out['pending'] is True
        assert out['pid'] == os.getpid()

    def test_a_round_still_running_is_not_counted(self, reg_path, tmp_path):
        """手動重跑不可以把**還在跑的**排程那一輪判成失敗（假告警比漏報更傷）。"""
        from geobingan_sync.steps import match_permits
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=2, registry_version=V1,
                      pending=True, pid=os.getpid())   # 自己＝還在跑
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2


class TestTheStepEntryPoint:
    """`main()` 的兩條出口都要留下資料，而且回傳碼維持原樣。"""

    def _patch_cities(self, monkeypatch):
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli',
                            lambda arg: [{'id': 'taipei'}])

    def test_a_failure_is_recorded_and_still_returns_nonzero(
            self, monkeypatch, reg_path, tmp_path, capsys):
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))

        def boom(city=None):
            raise RuntimeError('ReadTimeout: riskmap.today')
        monkeypatch.setattr(match_permits, 'build_registry', boom)

        assert match_permits.main([]) == 1
        data = json.loads(pathlib.Path(
            step_results.path_for(step_results.MATCH, str(tmp_path))).read_text())
        assert data['ok'] is False
        assert 'ReadTimeout' in data['reason']
        assert data['consecutive_failures'] == 1
        out = capsys.readouterr()
        assert '名稱比對失敗' in out.out
        assert '連續 1 輪' in out.out
        # traceback 要留著（步驟 1.5 刻意不留，這一步的 build_registry 是三百多行、
        # 打三個外部來源，少了 frame 就只知道逾時卻不知道逾時在哪一段），而且走
        # stderr 才不會混進 stdout 的結論行。
        assert 'Traceback' in out.err and 'Traceback' not in out.out

    def test_a_success_records_the_counts(self, monkeypatch, reg_path, tmp_path,
                                          capsys):
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))

        def rebuild(city=None):
            # 替身要有真副作用：真正的 build_registry 收尾一定會把 registry 原子
            # 寫回去並刷新 updated_at。只回 True 的替身會讓「ok 就歸零」那條捷徑
            # 反而被測試保護著（🔴 步驟 1.5 第三輪審查踩過這個坑）。
            reg_path.write_text(json.dumps(_registry(V2, permits=4, named=3)),
                                encoding='utf-8')
        monkeypatch.setattr(match_permits, 'build_registry', rebuild)

        assert match_permits.main([]) == 0
        data = json.loads(pathlib.Path(
            step_results.path_for(step_results.MATCH, str(tmp_path))).read_text())
        assert data['ok'] is True
        assert data['consecutive_failures'] == 0
        assert data['permits'] == 4 and data['named'] == 3
        assert data['registry_version'] == V2
        assert 'registry 4 筆' in capsys.readouterr().out

    def test_the_round_is_marked_pending_before_the_work_starts(
            self, monkeypatch, reg_path, tmp_path):
        """寫前先記：被 SIGKILL 時那兩條出口都不會走。"""
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        seen = {}

        def killed(city=None):
            seen['file'] = json.loads(pathlib.Path(step_results.path_for(
                step_results.MATCH, str(tmp_path))).read_text())
            raise KeyboardInterrupt
        monkeypatch.setattr(match_permits, 'build_registry', killed)
        with pytest.raises(KeyboardInterrupt):
            match_permits.main([])
        assert seen['file']['pending'] is True
        assert seen['file']['pid'] == os.getpid()


class TestTheSummaryLine:
    """摘要要講得出 2.5 的成敗——12/31 那輪它完全沒有欄位。"""

    def test_a_success_shows_the_counts(self):
        assert format_match_line({'ok': True, 'permits': 634, 'named': 512}) == \
            '比對: ✅ registry 634 筆、512 筆有名稱'

    def test_a_failure_shows_the_reason_and_streak(self):
        line = format_match_line({'ok': False, 'reason': 'ReadTimeout',
                                  'consecutive_failures': 2})
        assert line == '比對: ❌ 未更新（ReadTimeout），連續 2 輪'

    def test_a_single_failure_does_not_claim_a_streak(self):
        assert format_match_line({'ok': False, 'reason': 'ReadTimeout',
                                  'consecutive_failures': 1}) == \
            '比對: ❌ 未更新（ReadTimeout）'

    def test_not_written_and_not_given_are_different(self):
        assert format_match_line(None) != format_match_line()
        assert '沒有提供' in format_match_line()
        assert '沒有寫下結果' in format_match_line(None)

    def test_a_success_without_counts_does_not_print_zero(self):
        assert format_match_line({'ok': True}) == '比對: ✅ 已更新（筆數未取得）'


class TestTheHealthCheckLamp:
    """健檢在 12/31 之前對 registry **完全沒有任何一項**。"""

    def _ok_registry(self, reg_path, stamp=V1):
        reg_path.write_text(json.dumps(_registry(stamp, permits=634, named=512)),
                            encoding='utf-8')

    def test_it_is_registered(self):
        names = [n for n, _ in health_check.DEFAULT_CHECKS]
        assert '名稱比對' in names

    def test_no_result_file_is_quiet(self, reg_path, tmp_path):
        """第一次跑完之前結果檔本來就不存在，拿它當失敗會讓新機器一上線就紅。"""
        self._ok_registry(reg_path)
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert 'registry 2026-12-29 重建、634 筆、其中 512 筆有名稱' == msg

    def test_two_rounds_warn(self, reg_path, tmp_path):
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=2, registry_version=V1,
                      reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning'
        assert '連續 2 輪沒更新 registry' in msg and 'ReadTimeout' in msg

    def test_three_rounds_are_an_error(self, reg_path, tmp_path):
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=3, registry_version=V1,
                      reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'
        assert '連續 3 輪' in msg

    def test_one_round_is_still_green(self, reg_path, tmp_path):
        """12/31 那次是對方站台的一次抖動；單輪就告警只會製造雜訊。"""
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=1, registry_version=V1,
                      reason='ReadTimeout')
        status, _ = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'

    def test_a_counter_about_another_version_is_not_evidence(self, reg_path,
                                                             tmp_path):
        """計數記的版本和現在的 registry 對不上＝中間重建過＝連續已斷，不該出聲。

        這條擋的是最傷的那種假告警：訊息裡同時印著「registry 12-31 重建」和
        「連續 3 輪沒更新」，自相矛盾，讀的人會從此不信這盞燈。
        """
        self._ok_registry(reg_path, stamp=V2)
        _write_result(tmp_path, consecutive_failures=3, registry_version=V1,
                      reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert '連續' not in msg

    def test_an_unreadable_counter_says_so(self, reg_path, tmp_path):
        """安全網自己壞掉要出聲，不可以摺成 0（未取得 ≠ 0）。"""
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures='兩輪', registry_version=V1)
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning'
        assert '讀不出連續失敗次數' in msg

    def test_a_missing_registry_is_an_error(self, tmp_path):
        status, msg = health_check.check_name_registry(
            registry_path=str(tmp_path / 'nope.json'), result_base=str(tmp_path))
        assert status == 'error'
        assert '步驟 3' in msg

    def test_a_broken_registry_is_an_error(self, reg_path, tmp_path):
        reg_path.write_text('{"a": ', encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'

    def test_a_registry_without_stamps_says_the_criterion_is_off(self, reg_path,
                                                                 tmp_path):
        """問不出版本＝絕對判準這段期間不作數，要講出來而不是靜靜地當正常。"""
        reg_path.write_text(json.dumps({'114建字第0001號': {'name': 'x'}}),
                            encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning'
        assert '問不出它的版本' in msg

    def test_the_lamp_does_not_import_the_google_client(self):
        """健檢是安全網，不該為了讀一個 JSON 而相依 requests／google／dotenv。

        `steps.match_permits` 在模組層就匯入那三者，所以判準住在只用標準庫的
        `permit_registry`，兩邊共用同一份（不是抄兩份）。

        用**另開一個行程實際匯入**來量，不是 grep 原始碼：這一檔自己的測試行程
        早就因為 `import health_check` 而把那些模組載進 `sys.modules` 了，而字面
        比對的防倒退網本來就擋不住（改個寫法就繞過，而且這支檔案的 docstring 裡
        正好就寫著那幾個字）。
        """
        import subprocess
        root = pathlib.Path(__file__).resolve().parent.parent
        probe = ('import sys; import geobingan_sync.permit_registry as m; '
                 "print(','.join(n for n in ('requests', 'googleapiclient', "
                 "'google.oauth2', 'dotenv') if n in sys.modules) or 'none')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=str(root),
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == 'none', f'多載了：{out.stdout.strip()}'

    def test_the_control_match_permits_really_does_pull_them_in(self):
        """反向對照：確認上面那支量得到東西，不是因為探針失效才回 none。"""
        import subprocess
        root = pathlib.Path(__file__).resolve().parent.parent
        probe = ('import sys; import geobingan_sync.steps.match_permits as m; '
                 "print(','.join(n for n in ('requests', 'googleapiclient', "
                 "'google.oauth2', 'dotenv') if n in sys.modules) or 'none')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=str(root),
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() != 'none' 


class TestTheTrendMustNotSayUnchangedWhenItIsStale:
    """本題核心：registry 沒重建時，來自它的兩行不准說「不變」。"""

    def _diff(self, **over):
        base = {'period': '2026-12-29 → 2026-12-31', 'total_change': 0,
                'pdfs_change': 21, 'ai_change': 0, 'named_change': 0,
                'alerts_change': 0, 'new_permits': []}
        base.update(over)
        return base

    def test_a_stale_registry_is_reported_as_not_updated(self):
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=False))
        assert '名稱覆蓋：未更新' in out
        assert '監測警戒：未更新' in out

    def test_the_mapping_sourced_lines_are_untouched(self):
        """建案數／雲端報告／AI 分析來自 mapping（步驟 1），不受 2.5 影響。"""
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=False))
        assert '雲端報告：↑21' in out
        assert '建案數：→ 不變' in out
        assert 'AI 分析：→ 不變' in out

    def test_a_fresh_registry_still_says_unchanged(self):
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=True))
        assert '名稱覆蓋：→ 不變' in out

    def test_an_unknown_state_keeps_the_old_wording(self):
        """手動跑 CLI 沒有本輪邊界，不知道就不要猜（新判準先保持安靜）。"""
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff())
        assert '名稱覆蓋：→ 不變' in out

    def test_the_snapshot_records_the_state(self, monkeypatch, tmp_path):
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        _write_result(tmp_path, ok=False, consecutive_failures=1)
        assert weekly_snapshot._registry_fresh_this_round() is False
        _write_result(tmp_path, ok=True, consecutive_failures=0)
        assert weekly_snapshot._registry_fresh_this_round() is True

    def test_a_result_from_a_previous_round_is_not_this_round(self, monkeypatch,
                                                              tmp_path):
        """沿用上一輪那筆 ✅ 會把今天沒更新報成更新了。"""
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', datetime(2026, 12, 31, 10, 0)
                           .isoformat())
        path = _write_result(tmp_path, ok=True, consecutive_failures=0)
        stale = json.loads(path.read_text())
        stale['generated_at'] = datetime(2026, 12, 30, 10, 0).isoformat()
        path.write_text(json.dumps(stale), encoding='utf-8')
        assert weekly_snapshot._registry_fresh_this_round() is None

    def test_without_a_round_boundary_it_is_unknown(self, monkeypatch, tmp_path):
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.delenv('SYNC_RUN_STARTED', raising=False)
        _write_result(tmp_path, ok=True)
        assert weekly_snapshot._registry_fresh_this_round() is None


class TestTheWholeLineReachesTheSummary:
    """環境變數 → 讀結果檔 → 執行摘要，整條跑一次。

    🔴 為什麼要有這一組：用「留一不給」驗回歸時發現，把
    `record_sync_result.py` 的改動整個抽掉，上面那 50 筆**照樣全綠**——
    `read_match()` 與 `end_run(match=...)` 中間少接一條線，正式摘要裡仍然沒有
    「比對:」那一行，而沒有任何測試會知道。那正是這支 PR 在修的同一種病
    （unit test ≠ production），差點自己也犯一次。

    不碰對外通道：通知那兩支換成 no-op。
    """

    def _run(self, monkeypatch, capsys, tmp_path, payload, written_at,
             run_started):
        from geobingan_sync.steps import record_sync_result
        from geobingan_sync.sync_status import SyncStatus
        if payload is not None:
            step_results.write(step_results.MATCH, payload, now=written_at)
        monkeypatch.setattr(record_sync_result, 'SyncStatus',
                            lambda: SyncStatus(state_dir=str(tmp_path)))
        monkeypatch.setattr(record_sync_result, 'send_success', lambda **k: None)
        monkeypatch.setattr(record_sync_result, 'notify_sync_outcome',
                            lambda *a, **k: None)
        monkeypatch.setenv('SYNC_STATUS', 'success')
        monkeypatch.setenv('SYNC_RUN_STARTED', run_started)
        monkeypatch.setenv('SYNC_DURATION_SECONDS', '971')
        monkeypatch.setenv('SYNC_UPLOAD_SKIPPED', 'paused')
        record_sync_result.main()
        return capsys.readouterr().out

    def test_a_good_round_says_how_many(self, monkeypatch, capsys, tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'permits': 634, 'named': 512,
                         'consecutive_failures': 0},
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '比對: ✅ registry 634 筆、512 筆有名稱' in out

    def test_a_failed_round_is_no_longer_invisible(self, monkeypatch, capsys,
                                                   tmp_path):
        """🔴 這就是 2026-12-31 10:00：整輪 ✅ 成功，而 2.5 其實掛了。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': False, 'consecutive_failures': 1,
                         'reason': 'RuntimeError: ReadTimeout'},
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '狀態: ✅ 成功' in out          # 整輪仍然是成功（降級是刻意的）
        assert '比對: ❌ 未更新（RuntimeError: ReadTimeout）' in out

    def test_a_result_from_a_previous_round_is_reported_as_unavailable(
            self, monkeypatch, capsys, tmp_path):
        """沿用上一輪那筆 ✅ 會把今天沒更新報成更新了，所以過期要講「未取得」。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'permits': 634, 'named': 512},
                        datetime(2026, 12, 30, 10, 12), '2026-12-31T10:00:06')
        # 指名那一句：少了 `match=` 參數時走的是「呼叫端沒有提供」那條，
        # 只斷言共通前綴的話，接線被抽掉也會綠（實測過，所以改成這樣）。
        assert '比對: 未取得（步驟 2.5 這輪沒有寫下結果，或本輪起點不明）' in out
        assert '634' not in out

    def test_no_result_file_is_reported_as_unavailable(self, monkeypatch, capsys,
                                                       tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path, None,
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '比對: 未取得（步驟 2.5 這輪沒有寫下結果，或本輪起點不明）' in out


class TestTheProductionWiring:
    """單元測試過了不代表正式流程接上了（feedback_unit_test_call_site_gap）。

    `registry_fresh` 要靠 `SYNC_RUN_STARTED` 才判斷得出來，而 shell 原本只在
    **收尾那段**才 export 它——快照跑在那之前，所以不接這條線的話這整個修正在
    正式環境是個 no-op。
    """

    SHELL = pathlib.Path(__file__).resolve().parent.parent / 'run_weekly_sync.sh'

    def test_the_snapshot_gets_the_round_boundary(self):
        src = self.SHELL.read_text(encoding='utf-8')
        snapshot_line = [l for l in src.splitlines()
                         if 'steps.weekly_snapshot' in l and '--notify' in l]
        assert len(snapshot_line) == 1
        idx = src.splitlines().index(snapshot_line[0])
        window = '\n'.join(src.splitlines()[max(0, idx - 2):idx + 1])
        assert 'SYNC_RUN_STARTED' in window

    def test_the_global_export_still_happens_only_at_the_end(self):
        """0040號那本帳（Q-195）吃同一個環境變數，所以刻意不全域提早 export。"""
        src = self.SHELL.read_text(encoding='utf-8')
        assert src.count('export SYNC_RUN_STARTED') == 1

    def test_the_step_is_run_as_a_module_so_main_is_used(self):
        src = self.SHELL.read_text(encoding='utf-8')
        assert 'python3 -m geobingan_sync.steps.match_permits' in src


class TestTheDecemberThirtyFirstIncident:
    """把那天四個失聲的出口一次驗完（回歸網）。"""

    def test_all_four_outlets_now_speak(self, monkeypatch, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits, weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        reg_path.write_text(json.dumps(_registry(V1, permits=634, named=512)),
                            encoding='utf-8')
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])

        def read_timeout(city=None):
            raise RuntimeError('ReadTimeout: HTTPSConnectionPool(host='
                               "'riskmap.today', port=443)")
        monkeypatch.setattr(match_permits, 'build_registry', read_timeout)

        # 第一輪失敗
        assert match_permits.main([]) == 1
        result = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))

        # 出口 1：結果檔
        assert result['ok'] is False and result['consecutive_failures'] == 1
        # 出口 2：執行摘要
        line = format_match_line(result)
        assert line.startswith('比對: ❌ 未更新（RuntimeError: ReadTimeout')
        assert 'riskmap.today' in line
        # 出口 3：快照趨勢不再說「不變」
        assert weekly_snapshot._registry_fresh_this_round() is False
        diff = {'period': 'p', 'total_change': 0, 'pdfs_change': 21,
                'ai_change': 0, 'named_change': 0, 'alerts_change': 0,
                'new_permits': [], 'registry_fresh': False}
        assert '名稱覆蓋：未更新' in weekly_snapshot.format_diff(diff)
        # 出口 4：健檢（單輪仍綠，第二輪才轉 ⚠️）
        assert health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))[0] == 'ok'

        # 第二輪也失敗 → 健檢轉 ⚠️
        assert match_permits.main([]) == 1
        again = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert again['consecutive_failures'] == 2
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '連續 2 輪' in msg
