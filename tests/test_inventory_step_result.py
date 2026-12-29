"""步驟 1.5 的成敗要自己寫下來，而且連假也要亮得起來（`pdf-sync/Z-1228-1`）。

2026-12-24 那次 Drive 逾時同時被兩個出口吃掉：

  * 執行摘要只印「狀態: ✅ 成功」——1.5 刻意不拖垮整輪（PR #130），於是它的
    成敗在摘要裡沒有任何欄位；
  * 唯一盯著它的健檢判準是**相對的**（清單 `last_scan` 比同步 `last_run`），
    連假 `last_run` 不前進＝落差凍結。實算 12/25、12/26、12/28、12/29 四輪
    健檢全是 `ok`。

所以這支測的是兩件事：產生端有沒有把連續失敗輪數寫下來，以及**在 `last_run`
不前進的情況下**絕對判準還亮不亮。第二件是本題核心，沒有它等於沒修。
"""
import json
import os
import pathlib
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import health_check
from geobingan_sync import step_results
from geobingan_sync.steps import refresh_pdf_inventory
from geobingan_sync.sync_status import format_inventory_line

#: 時鐘一律凍結：判燈不可以取決於今天幾號（feedback_tests_freeze_clock）。
NOW = datetime(2026, 12, 29, 8, 6)

#: 連假情境那一組的清單版本（＝ `last_scan`）。計數要跟這個值綁在一起，
#: 對不上就代表中間清單又被成功發布過、連續已經斷了。
SCAN = '2026-12-23T10:07:53'


@pytest.fixture(autouse=True)
def _no_real_inventory_file(monkeypatch, tmp_path_factory):
    """這一檔的測試不得讀到正式／worktree 的 `state/pdf_inventory.json`。

    產生端現在會讀清單的 `last_scan` 當版本，所以不擋的話，計數會取決於本機
    今天有沒有跑過掃描（同 conftest 那一排 `_no_real_*` 的理由：擋在預設來源）。
    要驗版本比對的測試自己傳 `inventory_path=`／自己改這個常數。
    """
    from geobingan_sync import drive_inventory
    fake = tmp_path_factory.mktemp('noinv') / 'pdf_inventory.json'   # 刻意不建立
    monkeypatch.setattr(drive_inventory, 'PDF_INVENTORY_FILE', str(fake))


def _publishing_scan(count, last_scan):
    """會**真的寫出新版本清單**的 `scan_and_save` 替身。

    🔴 2026-12-29 第三輪外部審查抓到：原本的成功替身只回傳 `True`、完全沒碰
    清單檔，測試卻要求計數歸零——於是「`ok=True` 就無條件歸零」這條和講好的
    定義不符的捷徑，反而被測試保護著。真正的 `save_pdf_inventory()` 每次成功
    都會寫新的 `last_scan`，替身也該這樣。
    """
    def _scan(**kwargs):
        from geobingan_sync import drive_inventory
        pathlib.Path(drive_inventory.PDF_INVENTORY_FILE).write_text(
            json.dumps({'last_scan': last_scan, 'pdfs': [{'id': 'x'}]}), encoding='utf-8')
        return [{'id': 'x'}] * count, True
    return _scan


def _inv(tmp_path, last_scan, count=2):
    p = tmp_path / 'pdf_inventory.json'
    p.write_text(json.dumps({
        'last_scan': last_scan,
        'pdfs': [{'id': f'p{i}', 'name': f'110建字第0001號-2026-11-{i + 1:02d}.pdf',
                  'folder_name': '110建字第0001號'} for i in range(count)],
    }), encoding='utf-8')
    return str(p)


def _sync(tmp_path, last_run):
    p = tmp_path / 'sync_status.json'
    p.write_text(json.dumps({'last_run': last_run}), encoding='utf-8')
    return str(p)


def _result(base, scan=SCAN, **fields):
    """直接擺一份步驟 1.5 的結果檔（不跑掃描）。

    `scan` 要和同一支測試裡 `_inv()` 的 `last_scan` 一致，否則健檢會判定
    「這筆帳記的是別的版本」而不採信——那是 v3 的版本比對，不是 bug。
    """
    payload = {'ok': False, 'consecutive_failures': 1, 'count': None,
               'inventory_scan': scan,
               'reason': 'TimeoutError: The read operation timed out'}
    payload.update(fields)
    step_results.write(step_results.INVENTORY, payload, now=NOW, base=str(base))
    return str(base)


class TestTheProducerCounts:
    """計數由產生端寫，不讓健檢去數日誌（feedback_counts_from_producer_not_log_prose）。"""

    def test_a_scan_exception_is_written_down_as_a_failure(self, monkeypatch, capsys):
        def boom(**kwargs):
            raise TimeoutError('The read operation timed out')
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save', boom)

        assert refresh_pdf_inventory.main([]) == 1

        got = step_results.read_carryover(step_results.INVENTORY)
        assert got['ok'] is False
        assert got['consecutive_failures'] == 1
        assert 'TimeoutError' in got['reason']
        assert '雲端硬碟掃描失敗' in capsys.readouterr().out

    def test_saved_false_is_also_a_failure(self, monkeypatch):
        """掃到了但沒存檔也是「清單這輪沒更新」，不是成功。"""
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save',
                            lambda **kwargs: ([{'id': 'x'}], False))
        assert refresh_pdf_inventory.main([]) == 1
        got = step_results.read_carryover(step_results.INVENTORY)
        assert got['ok'] is False
        assert got['consecutive_failures'] == 1
        assert got['count'] == 1          # 掃到幾筆仍然記下來

    def test_two_failures_then_a_success_resets_the_streak(self, monkeypatch):
        """🔴 門檻取 2 的前提：成功一次就歸零，否則第一次抖動會永遠卡在計數裡。"""
        def boom(**kwargs):
            raise TimeoutError('The read operation timed out')
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save', boom)
        refresh_pdf_inventory.main([])
        refresh_pdf_inventory.main([])
        assert step_results.read_carryover(step_results.INVENTORY)['consecutive_failures'] == 2

        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save',
                            _publishing_scan(44314, '2026-12-29T10:15:00'))
        monkeypatch.setattr(
            'geobingan_sync.steps.weekly_snapshot.check_monthly_activity_trend',
            lambda notify=False: None)
        assert refresh_pdf_inventory.main([]) == 0

        got = step_results.read_carryover(step_results.INVENTORY)
        assert got['ok'] is True
        assert got['consecutive_failures'] == 0
        assert got['count'] == 44314
        assert got['pending'] is False
        assert got['inventory_scan'] == '2026-12-29T10:15:00'

    def test_a_long_traceback_does_not_leak_into_the_alert(self, monkeypatch):
        """原因字串會直接進告警與摘要，所以要收斂成一行、有上限。"""
        def boom(**kwargs):
            raise RuntimeError('x' * 500 + '\n第二行')
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save', boom)
        refresh_pdf_inventory.main([])
        reason = step_results.read_carryover(step_results.INVENTORY)['reason']
        assert '\n' not in reason
        assert len(reason) <= refresh_pdf_inventory._REASON_MAX

    def test_a_write_failure_is_loud_but_does_not_kill_the_round(self, monkeypatch, capsys):
        """狀態寫不進去不該讓掃描成功的那輪當掉，但也不可以無聲。"""
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save',
                            lambda **kwargs: ([{'id': 'x'}], True))
        monkeypatch.setattr(
            'geobingan_sync.steps.weekly_snapshot.check_monthly_activity_trend',
            lambda notify=False: None)

        def no_write(*a, **k):
            raise OSError('read-only file system')
        monkeypatch.setattr(step_results, 'write', no_write)

        assert refresh_pdf_inventory.main([]) == 0
        assert '沒寫成資料' in capsys.readouterr().out


class TestTheHolidayBlindSpot:
    """本題核心：`last_run` 不前進時，絕對判準仍然要亮。"""

    def test_the_relative_criterion_really_does_freeze(self, tmp_path):
        """先證明病還在：同步和清單一起停在 12/23，相對判準說 ok。

        沒有這個對照，下一支測試就不知道自己在擋什麼
        （feedback_layout_fix_two_sided_assertion 的同一條：兩面都要斷言）。
        """
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-23T10:07:53'),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(tmp_path / 'nothing'))
        assert level == 'ok', msg

    @pytest.mark.parametrize('fails,expected', [(1, 'ok'), (2, 'warning'), (3, 'error'), (7, 'error')])
    def test_the_absolute_criterion_fires_while_the_relative_one_is_frozen(
            self, tmp_path, fails, expected):
        """同一組凍結的 state，只有連續失敗輪數在動——燈就該跟著動。"""
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, consecutive_failures=fails)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-23T10:07:53'),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == expected, msg
        if expected != 'ok':
            assert '連續' in msg and 'TimeoutError' in msg

    def test_a_success_clears_the_light(self, tmp_path):
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, ok=True, consecutive_failures=0, count=44314, reason=None)
        level, _ = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-23T10:07:53'),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'ok'

    def test_the_relative_criterion_still_wins_when_both_apply(self, tmp_path):
        """同步有跑、清單落後——那個形狀更具體，訊息要講得出落後幾天。

        🔴 2026-12-29 第四輪外部審查：這支原本 `_result()` 沿用預設版本（12/23），
        清單卻是 12/14，於是計數根本不被採信——「兩條判準同時成立時的優先序」
        這個宣稱是空轉的。版本改成和清單一致，兩條才真的同時成立。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, consecutive_failures=3, scan='2026-12-14T10:00:00')
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-14T10:00:00'),
            sync_path=_sync(tmp_path, '2026-12-28T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'error'
        assert '落後' in msg

    def test_no_result_file_yet_is_silent(self, tmp_path):
        """第一次跑完之前這個檔不存在，不可以因此就紅。"""
        level, _ = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-28T10:15:26'),
            sync_path=_sync(tmp_path, '2026-12-28T10:30:00'),
            now=NOW, result_base=str(tmp_path / 'never-written'))
        assert level == 'ok'

    def test_a_broken_counter_is_not_silently_zero(self, tmp_path):
        """檔案在、計數讀不出來＝安全網自己壞了，要出聲（未取得 ≠ 0）。"""
        base = tmp_path / 'state'
        base.mkdir()
        (base / 'step_result_inventory.json').write_text('{"consecutive_failures": "兩輪"}',
                                                        encoding='utf-8')
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-28T10:15:26'),
            sync_path=_sync(tmp_path, '2026-12-28T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'warning'
        assert '瞎的' in msg

    def test_the_real_2026_12_28_state_does_not_false_alarm(self, tmp_path):
        """結案條件④：拿 12/28 那輪的真實數字跑一次，不可以誤報。

        🔴 2026-12-29 第四輪外部審查：這支原本的結果檔版本也和清單對不上，計數
        完全不被採信——Codex 實測把計數改成 99 仍然回 `ok`。版本對齊之後，這支
        才真的在證明「計數是 0 的時候不會誤報」；下面那段反向對照就是那個證明。
        """
        base = tmp_path / 'state'
        base.mkdir()
        real_scan = '2026-12-28T10:15:26.707494'
        _result(base, ok=True, consecutive_failures=0, count=44291, reason=None,
                scan=real_scan)
        kwargs = dict(inventory_path=_inv(tmp_path, real_scan, count=3),
                      sync_path=_sync(tmp_path, '2026-12-28T10:28:43'),
                      now=datetime(2026, 12, 29, 8, 6), result_base=str(base))
        level, msg = health_check.check_pdf_inventory_freshness(**kwargs)
        assert level == 'ok', msg
        assert '2026-12-28 掃描' in msg

        # 反向對照：同一份 state，只把計數換成 3，就必須紅。證明上面那個 ok
        # 是「計數真的被看了而且是 0」，不是「計數被忽略」。
        _result(base, ok=False, consecutive_failures=3, count=None,
                reason='TimeoutError', scan=real_scan)
        assert health_check.check_pdf_inventory_freshness(**kwargs)[0] == 'error'


class TestTheRunSummaryLine:
    """結案條件③：成功與失敗兩條路徑都要印得出來。"""

    def test_success(self):
        assert format_inventory_line({'ok': True, 'count': 44314}) == '清單: ✅ 44,314 筆'

    def test_failure_names_the_reason_and_the_streak(self):
        line = format_inventory_line({'ok': False, 'consecutive_failures': 2,
                                      'reason': 'TimeoutError: The read operation timed out'})
        assert line.startswith('清單: ❌ 未更新（TimeoutError')
        assert '連續 2 輪' in line

    def test_a_single_failure_does_not_claim_a_streak(self):
        line = format_inventory_line({'ok': False, 'consecutive_failures': 1, 'reason': 'x'})
        assert '連續' not in line

    def test_the_step_wrote_nothing_this_round(self):
        assert format_inventory_line(None) == '清單: 未取得（步驟 1.5 這輪沒有寫下結果，或本輪起點不明）'

    def test_a_caller_that_never_wired_it_up_says_so(self):
        """「沒接線」和「步驟沒回報」是兩個不同的 bug，摺成一種就查不出來。"""
        assert format_inventory_line() == '清單: 未取得（呼叫端沒有提供步驟 1.5 的結果）'

    def test_ok_without_a_count_is_not_reported_as_zero(self):
        assert format_inventory_line({'ok': True, 'count': None}) == '清單: ✅ 已更新（筆數未取得）'


class TestTheTwoReadsOfTheSameFile:
    """摘要要本輪的、健檢要跨輪的——用錯方向不會爆，只會靜靜給錯答案。"""

    def test_the_summary_read_rejects_last_rounds_result(self, tmp_path):
        from geobingan_sync.steps.record_sync_result import read_inventory
        base = tmp_path / 'state'
        base.mkdir()
        step_results.write(step_results.INVENTORY, {'ok': True, 'count': 1},
                           now=datetime(2026, 12, 28, 10, 15), base=str(base))
        assert read_inventory('2026-12-29T10:00:00', base=str(base)) is None
        assert read_inventory('2026-12-28T10:00:00', base=str(base))['count'] == 1

    def test_the_health_check_read_keeps_it(self, tmp_path):
        base = tmp_path / 'state'
        base.mkdir()
        step_results.write(step_results.INVENTORY, {'ok': False, 'consecutive_failures': 2},
                           now=datetime(2026, 12, 28, 10, 15), base=str(base))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 2


class TestTheRealCallSite:
    """單元測試過不等於正式呼叫點會過（feedback_unit_test_call_site_gap）。

    `format_inventory_line` 自己測綠，不代表 `record_sync_result.main()` 真的把
    結果餵給了 `end_run`——中間少接一條線的話，上面那組測試會照樣全綠，而正式
    摘要裡仍然沒有那一行。所以這裡把「環境變數 → 讀結果檔 → 摘要」整條跑一次。

    不碰對外通道：通知那兩支換成 no-op（正式 state 由 conftest 的 fixture 擋）。
    """

    def _run(self, monkeypatch, capsys, tmp_path, payload, written_at, run_started):
        from geobingan_sync.steps import record_sync_result
        from geobingan_sync.sync_status import SyncStatus
        if payload is not None:
            step_results.write(step_results.INVENTORY, payload, now=written_at)
        # 帳本寫到 tmp_path：conftest 的防線擋的就是這個，擋得對
        # （`SyncStatus()` 不帶 state_dir 時就是正式 `./state`）。
        monkeypatch.setattr(record_sync_result, 'SyncStatus',
                            lambda: SyncStatus(state_dir=str(tmp_path)))
        monkeypatch.setattr(record_sync_result, 'send_success', lambda **k: None)
        monkeypatch.setattr(record_sync_result, 'notify_sync_outcome',
                            lambda *a, **k: None)
        monkeypatch.setenv('SYNC_STATUS', 'success')
        monkeypatch.setenv('SYNC_RUN_STARTED', run_started)
        monkeypatch.setenv('SYNC_DURATION_SECONDS', '1128')
        monkeypatch.setenv('SYNC_UPLOAD_SKIPPED', 'paused')
        record_sync_result.main()
        return capsys.readouterr().out

    def test_a_good_round_says_how_many(self, monkeypatch, capsys, tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'count': 44314, 'consecutive_failures': 0},
                        datetime(2026, 12, 29, 10, 18), '2026-12-29T10:00:04')
        assert '清單: ✅ 44,314 筆' in out

    def test_a_failed_round_is_no_longer_invisible(self, monkeypatch, capsys, tmp_path):
        """🔴 這就是 2026-12-24：整輪 ✅ 成功，而 1.5 其實掛了。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': False, 'consecutive_failures': 1,
                         'reason': 'TimeoutError: The read operation timed out'},
                        datetime(2026, 12, 24, 10, 20), '2026-12-24T10:00:04')
        assert '狀態: ✅ 成功' in out, '整輪仍然不該被 1.5 拖紅'
        assert '清單: ❌ 未更新（TimeoutError' in out, '而它的失敗要看得見'

    def test_a_round_where_the_step_never_ran(self, monkeypatch, capsys, tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path, None, None, '2026-12-29T10:00:04')
        assert '清單: 未取得（步驟 1.5 這輪沒有寫下結果，或本輪起點不明）' in out

    def test_last_rounds_result_is_not_reported_as_this_rounds(self, monkeypatch, capsys, tmp_path):
        """上一輪的 ✅ 沿用下來，就是「錯的數字看起來像對的」。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'count': 44291, 'consecutive_failures': 0},
                        datetime(2026, 12, 28, 10, 15), '2026-12-29T10:00:04')
        assert '44,291' not in out
        assert '清單: 未取得' in out


def _published(tmp_path, last_scan):
    """寫一份只有 last_scan 的清單檔，當版本用。"""
    p = tmp_path / 'published.json'
    p.write_text(json.dumps({'last_scan': last_scan, 'pdfs': [{'id': 'x'}]}),
                 encoding='utf-8')
    return str(p)


class TestTheFirstReviewRoundFindings:
    """2026-12-29 第一輪外部審查（Codex，唯讀）抓到的 major。"""

    def test_a_killed_scan_is_concluded_as_a_failure_by_the_next_round(self, tmp_path):
        """看門狗殺掉行程時，兩條出口一條都不會走。

        `lib/watchdog.sh` 對整個行程樹發 SIGTERM、寬限後 SIGKILL。原本計數只在
        `scan_and_save()` 回傳或拋例外之後才寫，所以**最該抓的那種卡死**反而
        一輪都不會被計進去。這裡直接 SIGKILL（連 `finally` 都救不了的那種），
        證明寫前先記的那筆 `pending` 留得下來、而且下一輪開頭會把它認定成失敗。

        （第二輪審查之後改成「下一輪回頭認定」，不是開頭就加一——否則正常的第
        三輪才剛開始掃描就會被報成「連續 3 輪」。）
        """
        import select
        import subprocess
        import time
        base = tmp_path / 'state'
        base.mkdir()
        inv = _published(tmp_path, SCAN)
        driver = tmp_path / 'hang.py'
        driver.write_text(
            'import sys, time\n'
            f'sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})\n'
            'from geobingan_sync import step_results, drive_inventory\n'
            'from geobingan_sync.steps import refresh_pdf_inventory\n'
            f'step_results._BASE = {str(base)!r}\n'
            f'drive_inventory.PDF_INVENTORY_FILE = {inv!r}\n'
            'def hang(**kw):\n'
            '    print("SCANNING", flush=True)\n'
            '    time.sleep(300)\n'
            'drive_inventory.scan_and_save = hang\n'
            'refresh_pdf_inventory.main([])\n',
            encoding='utf-8')

        proc = subprocess.Popen([sys.executable, str(driver)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            # 🔴 第二輪審查的 minor：readline() 會阻塞，子行程若在印出 SCANNING
            # 之前就卡住、stdout 又沒關，父行程根本回不到 deadline 判斷。改用
            # 有期限的 select，逾時就失敗，不會把整套測試拖死。
            deadline = time.time() + 30
            line = ''
            while time.time() < deadline:
                ready, _, _ = select.select([proc.stdout], [], [], 1.0)
                if ready:
                    line = proc.stdout.readline()
                    if line.startswith('SCANNING'):
                        break
                if proc.poll() is not None:
                    break
            assert line.startswith('SCANNING'), f'子行程沒有進到掃描：{line!r}'
            proc.kill()                      # SIGKILL：沒有 finally、沒有 atexit
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()

        got = json.loads((base / 'step_result_inventory.json').read_text(encoding='utf-8'))
        assert got['pending'] is True, '被殺掉的那一輪沒有留下 pending 紀錄'
        assert got['inventory_scan'] == SCAN

        # 下一輪開頭回頭認定：那一輪沒跑完＝它也沒更新清單。
        after = refresh_pdf_inventory.begin_round(base=str(base), inventory_path=inv)
        assert after['consecutive_failures'] == 1

    def test_a_failed_round_counts_once_not_twice(self, monkeypatch):
        """收尾不可以把開頭已經算過的再加一次——失敗一輪就是一輪。"""
        def boom(**kwargs):
            raise TimeoutError('The read operation timed out')
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save', boom)
        refresh_pdf_inventory.main([])
        got = step_results.read_carryover(step_results.INVENTORY)
        assert got['consecutive_failures'] == 1
        assert got['pending'] is False, '收尾過的紀錄不該還掛著 pending'
        assert 'TimeoutError' in got['reason'], '收尾要蓋掉「還沒跑完」那句'

    def test_a_successful_round_clears_the_pending_record(self, monkeypatch):
        monkeypatch.setattr('geobingan_sync.drive_inventory.scan_and_save',
                            _publishing_scan(1, '2026-12-29T10:15:00'))
        monkeypatch.setattr(
            'geobingan_sync.steps.weekly_snapshot.check_monthly_activity_trend',
            lambda notify=False: None)
        assert refresh_pdf_inventory.main([]) == 0
        got = step_results.read_carryover(step_results.INVENTORY)
        assert (got['ok'], got['pending'], got['consecutive_failures']) == (True, False, 0)


class TestTheSecondReviewRoundFindings:
    """2026-12-29 第二輪外部審查（Codex，全新 session）抓到的 major。

    兩個修正原本互相打架：寫前先記會在掃描**之前**落檔，而當時健檢判「計數有沒有
    跟上」是比兩個檔案的寫入時間先後——於是每一輪正常收尾前的空檔，健檢都會報一次
    「計數沒跟上，可能是結果寫不進去」，而那是正常順序。現在改成拿清單自己的
    `last_scan` 做版本比對，時間先後完全不參與判斷。
    """

    def test_a_round_in_flight_does_not_escalate_the_light(self, tmp_path):
        """🔴 已失敗 2 輪時，第三輪才剛開始掃描不可以就報「連續 3 輪」。

        那一輪隨後成功也來不及——假的 error 已經寄到人身上了。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, consecutive_failures=2)
        inv = _published(tmp_path, SCAN)
        refresh_pdf_inventory.begin_round(base=str(base), inventory_path=inv)

        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['pending'] is True
        assert got['consecutive_failures'] == 2, '進行中的那一輪不可以當場算成失敗'

        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, SCAN),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'warning', msg
        assert '連續 2 輪' in msg
        assert '連續 3 輪' not in msg

    def test_the_window_between_publishing_and_finishing_is_quiet(self, tmp_path):
        """清單已發布、收尾還沒寫完的那個空檔，不可以報任何假訊息。

        第一版在這裡會報「結果檔比清單的掃描時間還舊——計數沒跟上，可能是結果
        寫不進去」。那句話是假的：那正是**正常**的寫入順序。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan=SCAN, consecutive_failures=2, pending=True)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-29T10:15:00'),   # 已經發布新版
            sync_path=_sync(tmp_path, '2026-12-29T10:30:00'),
            now=NOW.replace(day=30), result_base=str(base))
        assert level == 'ok', msg
        assert '連續' not in msg and '沒跟上' not in msg

    def test_a_lost_finish_does_not_poison_the_next_round(self, tmp_path):
        """🔴 第二輪審查第 1 項：成功發布了清單、收尾卻掉了，下一輪的失敗
        曾經被算成「連續 4 輪」——實際只有成功之後的 1 輪。

        版本比對讓計數自己癒合：清單一動，連續就斷。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan=SCAN, consecutive_failures=2, pending=True)   # 2 輪失敗＋進行中
        after_publish = _published(tmp_path, '2026-12-29T10:15:00')      # 清單成功發布了

        began = refresh_pdf_inventory.begin_round(base=str(base),
                                                 inventory_path=after_publish)
        assert began['consecutive_failures'] == 0, '清單動過，連續就該斷掉'

        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                           began_with=began['consecutive_failures'],
                                           inventory_path=after_publish)
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 1, '只有成功之後那 1 輪失敗'

    def test_a_counter_from_another_version_is_not_evidence(self, tmp_path):
        """計數記的版本和現在的清單對不上＝中間成功發布過，不採信也不出聲。"""
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan='2026-12-24T10:20:00', consecutive_failures=3)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-29T10:15:00'),
            sync_path=_sync(tmp_path, '2026-12-29T10:30:00'),
            now=NOW.replace(day=30), result_base=str(base))
        assert level == 'ok', msg
        assert '連續 3 輪' not in msg, '不可以報一句和清單自相矛盾的話'

    def test_a_counter_on_the_current_version_is_evidence(self, tmp_path):
        """對照組：版本相符時絕對判準照樣亮，不是被新規則一併關掉。"""
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan=SCAN, consecutive_failures=3)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, SCAN),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'error', msg
        assert '連續 3 輪' in msg

    def test_an_old_format_record_is_quiet_not_wrong(self, tmp_path):
        """升級當下：舊版寫的結果檔沒有 inventory_scan，要安靜不要亂報。"""
        base = tmp_path / 'state'
        base.mkdir()
        step_results.write(step_results.INVENTORY,
                           {'ok': False, 'consecutive_failures': 5, 'reason': '舊格式'},
                           now=NOW, base=str(base))
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, SCAN),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'ok', msg
        assert '連續 5 輪' not in msg


class TestTheThirdReviewRoundFindings:
    """2026-12-29 第三輪外部審查（Codex，全新 session）抓到的 major／minor。"""

    def test_an_unreadable_inventory_does_not_wash_away_the_streak(self, tmp_path):
        """🔴 major 1：讀不到版本 ≠ 版本變了。

        原本 `published_scan()` 把「檔案壞掉」壓成 `None`，而 `None` 和前一筆記的
        版本不一樣 → 被當成「中間成功發布過」→ 連續次數歸零。這種讀檔故障若反覆
        發生，絕對判準可以永遠到不了門檻，而清單從頭到尾沒有更新過。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan=SCAN, consecutive_failures=2)
        broken = tmp_path / 'broken.json'
        broken.write_text('{"last_scan": ', encoding='utf-8')     # 半份 JSON

        assert refresh_pdf_inventory.published_scan(str(broken)) \
            is refresh_pdf_inventory.UNKNOWN_SCAN

        began = refresh_pdf_inventory.begin_round(base=str(base),
                                                 inventory_path=str(broken))
        assert began['consecutive_failures'] == 2, '讀不到版本時不可以把連續次數洗掉'
        assert began['inventory_scan'] == SCAN, '讀不到就沿用開頭那次讀到的版本'

        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                           began_with=began['consecutive_failures'],
                                           inventory_path=str(broken))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 3
        assert got['inventory_scan'] == SCAN

    def test_a_missing_inventory_is_a_known_absence_not_unknown(self, tmp_path):
        """對照組：檔案不存在是「還沒有任何版本」，不是「讀不出來」。"""
        assert refresh_pdf_inventory.published_scan(str(tmp_path / 'nope.json')) is None

    def test_a_round_still_working_is_not_concluded_as_failed(self, tmp_path):
        """🔴 major 2：排程還在掃，有人又手動跑一次 CLI。

        原本「看到 pending 就當它失敗」，於是後者會把**還在工作中**的前者判成
        失敗——已失敗 2 輪時直接寫成 3，健檢報出假的 error。現在紀錄帶著 PID，
        要那個行程真的不在了才認定。
        """
        import subprocess
        base = tmp_path / 'state'
        base.mkdir()
        inv = _published(tmp_path, SCAN)
        alive = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        try:
            _result(base, scan=SCAN, consecutive_failures=2, pending=True, pid=alive.pid)
            began = refresh_pdf_inventory.begin_round(base=str(base), inventory_path=inv)
            assert began['consecutive_failures'] == 2, \
                '那一輪還在跑，不可以當場判它失敗'
        finally:
            alive.kill()
            alive.wait(timeout=30)

        # 行程死掉之後，同樣一筆 pending 就該被認定成失敗。
        _result(base, scan=SCAN, consecutive_failures=2, pending=True, pid=alive.pid)
        after = refresh_pdf_inventory.begin_round(base=str(base), inventory_path=inv)
        assert after['consecutive_failures'] == 3, '行程已經不在了，那一輪就是沒跑完'

    def test_a_finish_without_began_with_does_not_count_twice(self, tmp_path):
        """🔴 minor 3：備援路徑（沒傳 began_with）原本會把同一輪算兩次。"""
        base = tmp_path / 'state'
        base.mkdir()
        inv = _published(tmp_path, SCAN)
        _result(base, scan=SCAN, consecutive_failures=2)

        refresh_pdf_inventory.begin_round(base=str(base), inventory_path=inv)
        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                           inventory_path=inv)       # 刻意不傳 began_with
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 3, '同一輪被算了兩次'

    def test_claiming_success_without_a_new_version_does_not_reset(self, tmp_path):
        """🔴 minor 4：`ok=True` 不可以無條件歸零。

        定義講好的是「確認沒有發布新版本的輪次」。自稱成功卻沒有新版本時，
        正確的動作是**維持原值**——不加（它說它成功了），也不歸零（沒有證據）。
        """
        base = tmp_path / 'state'
        base.mkdir()
        inv = _published(tmp_path, SCAN)
        _result(base, scan=SCAN, consecutive_failures=2)

        refresh_pdf_inventory.record_result(True, count=44314, base=str(base),
                                           began_with=2, inventory_path=inv)
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 2, '沒有新版本就不該歸零'

        # 對照組：真的發布了新版本才歸零。
        newer = tmp_path / 'newer'
        newer.mkdir()
        refresh_pdf_inventory.record_result(
            True, count=44315, base=str(base), began_with=2,
            inventory_path=_published(newer, '2026-12-29T10:15:00'))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 0


class TestTheFourthReviewRoundFindings:
    """2026-12-29 第四輪外部審查（Codex，全新 session）抓到的 major／minor。"""

    @pytest.mark.parametrize('body', [
        '{}',                                  # 合法 JSON，沒有 last_scan
        '{"last_scan": null}',
        '{"last_scan": ""}',
        '{"last_scan": "   "}',
        '{"last_scan": 1766000000}',           # 不是字串
        '[]',                                  # 合法 JSON，但不是 dict
    ])
    def test_a_file_without_a_usable_version_is_unknown_not_none(self, tmp_path, body):
        """🔴 major 1：`.get('last_scan') or None` 違反自己的三態設計。

        檔案在、但問不出版本時回 `None`，而 `None` 和前一筆記的版本不一樣，
        就被當成「中間成功發布過」而把連續失敗次數洗掉。
        """
        f = tmp_path / f'inv-{abs(hash(body))}.json'
        f.write_text(body, encoding='utf-8')
        assert refresh_pdf_inventory.published_scan(str(f)) \
            is refresh_pdf_inventory.UNKNOWN_SCAN, body

    def test_a_blip_in_the_inventory_does_not_reset_the_streak(self, tmp_path):
        """🔴 major 1 的完整序列（Codex 實測原本兩次收尾都是 1，應該累計）。

        原版本 S 已失敗 2 輪 → 清單暫時變成 `{}` → 本輪失敗 → 清單恢復成 S
        → 再失敗一次。期間**根本沒有發布過新版本**，所以要一路累計到 4。
        """
        base = tmp_path / 'state'
        base.mkdir()
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({'last_scan': SCAN}), encoding='utf-8')
        _result(base, scan=SCAN, consecutive_failures=2)

        inv.write_text('{}', encoding='utf-8')                      # 這一輪讀不到版本
        began = refresh_pdf_inventory.begin_round(base=str(base), inventory_path=str(inv))
        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                           began_with=began['consecutive_failures'],
                                           inventory_path=str(inv))
        after_blip = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert after_blip['consecutive_failures'] == 3
        assert after_blip['inventory_scan'] == SCAN, '讀不到就要沿用，不可以寫成 None'

        inv.write_text(json.dumps({'last_scan': SCAN}), encoding='utf-8')   # 恢復同一版
        began2 = refresh_pdf_inventory.begin_round(base=str(base), inventory_path=str(inv))
        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                            began_with=began2['consecutive_failures'],
                                            inventory_path=str(inv))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 4, '同一份舊清單不算發布，連續要繼續累計'

    def test_a_zombie_is_not_mistaken_for_a_round_still_scanning(self, tmp_path):
        """🔴 major 2：`os.kill(pid, 0)` 對 zombie 也會成功。

        掃描逾時死掉、父行程還沒 `wait()` 回收的那個空窗期，下一輪會以為它還在
        掃而不計前一輪的失敗，然後用自己的 PID 蓋掉唯一那筆 pending——前一輪
        之後就算被回收也補不回來。反覆發生時持續逾時可以一直不累計。
        """
        import subprocess
        import time
        child = subprocess.Popen([sys.executable, '-c', 'pass'])
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:                      # 等它變成 zombie
                state = subprocess.run(['ps', '-o', 'state=', '-p', str(child.pid)],
                                       capture_output=True, text=True,
                                       timeout=5).stdout.strip()
                if state.upper().startswith('Z'):
                    break
                time.sleep(0.05)
            else:
                pytest.skip('這台機器上沒等到 zombie 狀態，無法驗這條')

            # 先確認舊判準會判錯——它還「signal 得到」。
            os.kill(child.pid, 0)
            assert refresh_pdf_inventory._round_is_over(
                {'pid': child.pid, 'pending': True}) is True, 'zombie 不是還在掃描'
        finally:
            child.wait(timeout=30)

    def test_a_round_that_really_is_running_is_still_protected(self, tmp_path):
        """對照組：真的還在跑的行程不可以被 zombie 判準誤殺（第三輪那條仍成立）。"""
        import subprocess
        child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
        try:
            assert refresh_pdf_inventory._round_is_over(
                {'pid': child.pid, 'pending': True}) is False
        finally:
            child.kill()
            child.wait(timeout=30)

    def test_an_unknown_pid_is_treated_as_over(self, tmp_path):
        """PID 不在紀錄裡（舊版寫的）沿用舊行為；明顯不存在的 PID 當它結束了。"""
        assert refresh_pdf_inventory._round_is_over({'pending': True}) is True
        assert refresh_pdf_inventory._round_is_over({'pending': True, 'pid': 0}) is True


class TestTheFifthReviewRoundFindings:
    """2026-12-29 第五輪外部審查（Codex，全新 session）抓到的 major／minor。"""

    def test_an_unknown_initial_version_is_not_a_confirmed_absence(self, tmp_path):
        """🔴 major 1：`inventory_scan: null` 不可以同時代表兩件事。

        升級後還沒有結果檔、既有清單 S 剛好讀不到版本 → 連失敗兩輪 → 存成
        `null` → 清單恢復可讀、**仍然是 S** → 下一輪因為 `None != S` 而歸零。
        期間根本沒有發布新版本（Codex 實測 2 → 0）。
        """
        base = tmp_path / 'state'
        base.mkdir()
        broken = tmp_path / 'inv.json'
        broken.write_text('{"last_scan": ', encoding='utf-8')        # 問不出版本

        for _ in range(2):                                          # 連失敗兩輪
            began = refresh_pdf_inventory.begin_round(base=str(base),
                                                     inventory_path=str(broken))
            refresh_pdf_inventory.record_result(False, reason='TimeoutError',
                                                base=str(base),
                                                began_with=began['consecutive_failures'],
                                                inventory_path=str(broken))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 2
        assert got['inventory_scan'] is None
        assert got['scan_known'] is False, '沒有版本可沿用時要標明「這個 null 是未知」'

        broken.write_text(json.dumps({'last_scan': SCAN}), encoding='utf-8')  # 恢復可讀
        began = refresh_pdf_inventory.begin_round(base=str(base),
                                                 inventory_path=str(broken))
        # 🔴 第七輪外部審查之後改了這裡的答案：從「沒有基準」變成「讀得到版本」的
        # 那一刻，之前那段無法確認連續性的帳要丟掉（原本沿用成 2）。被終止的那一輪
        # 也許其實已經發布成功了，沿用舊帳會對著剛更新的清單告警。
        assert began['consecutive_failures'] == 0, '無法確認連續性的那段不綁到新版本'
        refresh_pdf_inventory.record_result(False, reason='TimeoutError', base=str(base),
                                            began_with=began['consecutive_failures'],
                                            inventory_path=str(broken))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        # 關鍵仍在：這一輪**自己**的失敗一定要算進去。修正前它會被當成「確認發布」
        # 而寫成 0——那才是第五輪那條要擋的東西。
        assert got['consecutive_failures'] == 1
        assert got['scan_known'] is True, '這次讀到了，之後就以 S 為準'

    def test_a_failed_ps_query_does_not_conclude_a_live_round(self, monkeypatch):
        """🔴 major 2：`ps` 查詢失敗和「PID 消失」長得一模一樣。

        本機實測 `ps -o state= -p <不存在的 PID>` 是 rc=1 ＋ 空輸出，而 ps 因
        權限或不支援參數而失敗時也是 rc=1 ＋ 空輸出。原本「沒有 stdout 就當它
        結束了」會把還在掃描的那一輪算成失敗（已失敗 2 輪時推成假的 3）。
        """
        import subprocess

        class _Failed:
            returncode = 1
            stdout = ''
            stderr = 'ps: operation not permitted'

        monkeypatch.setattr(subprocess, 'run', lambda *a, **k: _Failed())
        # 行程還在（os.kill 成功）＋ ps 查不動 → 保守地當它還在跑。
        assert refresh_pdf_inventory._round_is_over(
            {'pid': os.getppid(), 'pending': True}) is False

    def test_a_pid_that_vanished_mid_check_is_still_concluded(self, monkeypatch):
        """對照組：ps 問不出來、而且 PID 真的不在了，就要認定那一輪結束。"""
        import subprocess

        class _Gone:
            returncode = 1
            stdout = ''
            stderr = ''

        monkeypatch.setattr(subprocess, 'run', lambda *a, **k: _Gone())

        def _kill(pid, sig):
            raise ProcessLookupError

        monkeypatch.setattr('os.kill', _kill)      # 模組內是函式內 import，要改 os 本身
        assert refresh_pdf_inventory._is_zombie(999999) is True

    def test_a_stat_failure_is_unknown_not_a_missing_file(self, tmp_path, monkeypatch):
        """🔴 major 3：`os.path.exists()` 遇到 stat 失敗也回 False。

        例如清單是指向另一目錄的 symlink，目標目錄暫時無法搜尋，但結果檔目錄
        仍可正常寫入。那會被當成「確認不存在」而走進歸零那條。
        """
        inv = tmp_path / 'inv.json'
        inv.write_text(json.dumps({'last_scan': SCAN}), encoding='utf-8')
        real_open, real_stat = open, os.stat

        def _denied(path, *a, **k):
            if str(path) == str(inv):
                raise PermissionError(13, 'Permission denied')
            return real_open(path, *a, **k)

        def _denied_stat(path, *a, **k):
            if str(path) == str(inv):
                raise PermissionError(13, 'Permission denied')
            return real_stat(path, *a, **k)

        # 兩個都要擋才是忠實的情境：目標目錄無法搜尋時，`os.path.exists()` 會
        # 因為 stat 失敗而回 False（舊實作就是在這裡把它當成「確認不存在」），
        # 而 open 同樣會被拒絕。只擋 open 的話這支測試在舊實作上也會過——
        # 那就證明不了什麼。
        monkeypatch.setattr('os.stat', _denied_stat)
        monkeypatch.setattr('builtins.open', _denied)
        assert refresh_pdf_inventory.published_scan(str(inv)) \
            is refresh_pdf_inventory.UNKNOWN_SCAN

    def test_a_directory_in_place_of_the_inventory_is_unknown(self, tmp_path):
        """同一條的另一面：路徑是目錄（IsADirectoryError）也是「問不出來」。"""
        d = tmp_path / 'inv.json'
        d.mkdir()
        assert refresh_pdf_inventory.published_scan(str(d)) \
            is refresh_pdf_inventory.UNKNOWN_SCAN


class TestTheSeventhReviewRoundFindings:
    """2026-12-29 第七輪外部審查：我自己上一輪的「修正」反而開出假告警。

    我一度把健檢那條放寬成「`scan_known` 為假時就採信計數」，理由是產生端在
    問不出版本時照樣累計。審查給出的序列證明那個方向錯了：沒有基準、計數 2，
    接著那一輪**真的發布了新版本**，健檢卻對著一份剛更新的清單報「連續 2 輪
    沒更新」——訊息自相矛盾，比漏報更傷。這一組測試把正確的方向釘住。
    """

    def test_an_unverifiable_counter_is_not_evidence(self, tmp_path):
        """沒有基準的計數，健檢不採信（而且這段期間清單本來就在報錯）。"""
        base = tmp_path / 'state'
        base.mkdir()
        broken = tmp_path / 'inv.json'
        broken.write_text('{"last_scan": ', encoding='utf-8')
        for _ in range(2):
            began = refresh_pdf_inventory.begin_round(base=str(base),
                                                      inventory_path=str(broken))
            refresh_pdf_inventory.record_result(
                False, reason='TimeoutError', base=str(base),
                began_with=began['consecutive_failures'], inventory_path=str(broken))
        rec = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert (rec['consecutive_failures'], rec['scan_known']) == (2, False)

        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, SCAN),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'ok', msg
        assert '連續' not in msg, '沒有基準就不該拿這個計數去告警'

    def test_the_unreadable_window_is_not_silent_anyway(self, tmp_path):
        """放寬的代價是零的理由：版本問不出來時，健檢自己解析清單就會先回 error。"""
        base = tmp_path / 'state'
        base.mkdir()
        bad = tmp_path / 'pdf_inventory.json'
        bad.write_text('{"last_scan": ', encoding='utf-8')
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=str(bad), sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW, result_base=str(base))
        assert level == 'error', msg

    def test_a_round_that_really_published_is_not_reported_as_stalled(self, tmp_path):
        """🔴 審查序列 3：沒有基準、計數 2，那一輪**真的發布成功**。

        `ok=True` 的意思就是這一輪的 save 成功了，所以此刻讀得到的版本就是它寫的
        ——要歸零。修正前會寫成「ok:true、連續 2 輪」，健檢隨即對著一份剛更新的
        清單告警。
        """
        base = tmp_path / 'state'
        base.mkdir()
        broken = tmp_path / 'inv.json'
        broken.write_text('{"last_scan": ', encoding='utf-8')
        _result(base, scan=None, scan_known=False, consecutive_failures=2)

        began = refresh_pdf_inventory.begin_round(base=str(base),
                                                  inventory_path=str(broken))
        broken.write_text(json.dumps({'last_scan': '2026-12-29T10:15:00'}),
                          encoding='utf-8')          # 這一輪把清單推進了
        refresh_pdf_inventory.record_result(True, count=44314, base=str(base),
                                            began_with=began['consecutive_failures'],
                                            inventory_path=str(broken))
        got = step_results.read_carryover(step_results.INVENTORY, base=str(base))
        assert got['consecutive_failures'] == 0, '真的發布了就不可以還掛著連續失敗'
        assert got['ok'] is True

    def test_a_killed_round_that_published_does_not_fire_a_false_alarm(self, tmp_path):
        """🔴 審查序列 1：沒有基準、計數 2，那一輪發布了 S 但收尾前被終止。

        結果檔停在 `pending`，記的版本是佔位的 `null`。健檢讀到的是一份**剛更新**
        的清單——此時絕對判準必須閉嘴（放寬版會報「連續 2 輪沒更新」）。
        """
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, scan=None, scan_known=False, consecutive_failures=2, pending=True)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-29T10:15:00'),
            sync_path=_sync(tmp_path, '2026-12-29T10:30:00'),
            now=NOW, result_base=str(base))
        assert '連續' not in msg, msg
        assert level == 'ok', msg
