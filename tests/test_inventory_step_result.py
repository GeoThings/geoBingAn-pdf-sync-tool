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


def _result(base, **fields):
    """直接擺一份步驟 1.5 的結果檔（不跑掃描）。"""
    payload = {'ok': False, 'consecutive_failures': 1, 'count': None,
               'reason': 'TimeoutError: The read operation timed out',
               'last_success_at': '2026-12-23T10:07:53'}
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
                            lambda **kwargs: ([{'id': 'x'}] * 44314, True))
        monkeypatch.setattr(
            'geobingan_sync.steps.weekly_snapshot.check_monthly_activity_trend',
            lambda notify=False: None)
        assert refresh_pdf_inventory.main([]) == 0

        got = step_results.read_carryover(step_results.INVENTORY)
        assert got['ok'] is True
        assert got['consecutive_failures'] == 0
        assert got['count'] == 44314
        assert got['last_success_at']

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
        """同步有跑、清單落後——那個形狀更具體，訊息要講得出落後幾天。"""
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, consecutive_failures=3)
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
        """結案條件④：拿 12/28 那輪的真實數字跑一次，不可以誤報。"""
        base = tmp_path / 'state'
        base.mkdir()
        _result(base, ok=True, consecutive_failures=0, count=44291, reason=None)
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-28T10:15:26.707494', count=3),
            sync_path=_sync(tmp_path, '2026-12-28T10:28:43'),
            now=datetime(2026, 12, 29, 8, 6), result_base=str(base))
        assert level == 'ok', msg
        assert '2026-12-28 掃描' in msg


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


class TestTheFirstReviewRoundFindings:
    """2026-12-29 第一輪外部審查（Codex，唯讀）抓到的兩個 major。"""

    def test_a_killed_scan_still_counts_as_a_round_that_did_not_update(self, tmp_path):
        """major 3：看門狗殺掉行程時，兩條出口一條都不會走。

        `lib/watchdog.sh` 對整個行程樹發 SIGTERM、寬限後 SIGKILL。原本計數只在
        `scan_and_save()` 回傳或拋例外之後才寫，所以**最該抓的那種卡死**反而
        一輪都不會被計進去。這裡直接 SIGKILL（連 `finally` 都救不了的那種），
        證明寫前先記的那筆悲觀紀錄留得下來。
        """
        import subprocess
        import time
        base = tmp_path / 'state'
        base.mkdir()
        driver = tmp_path / 'hang.py'
        driver.write_text(
            'import sys, time\n'
            f'sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})\n'
            'from geobingan_sync import step_results, drive_inventory\n'
            'from geobingan_sync.steps import refresh_pdf_inventory\n'
            f'step_results._BASE = {str(base)!r}\n'
            'def hang(**kw):\n'
            '    print("SCANNING", flush=True)\n'
            '    time.sleep(300)\n'
            'drive_inventory.scan_and_save = hang\n'
            'refresh_pdf_inventory.main([])\n',
            encoding='utf-8')

        proc = subprocess.Popen([sys.executable, str(driver)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.time() + 30
            while time.time() < deadline:
                if (proc.stdout.readline() or '').startswith('SCANNING'):
                    break
            else:
                pytest.fail('子行程沒有進到掃描')
            proc.kill()                      # SIGKILL：沒有 finally、沒有 atexit
            proc.wait(timeout=30)
        finally:
            if proc.poll() is None:
                proc.kill()

        got = json.loads((base / 'step_result_inventory.json').read_text(encoding='utf-8'))
        assert got['ok'] is False
        assert got['pending'] is True
        assert got['consecutive_failures'] == 1, '被殺掉的那一輪沒有被算進去'

    def test_a_failed_round_counts_once_not_twice(self, monkeypatch):
        """寫前先記之後，收尾不可以再加一次——失敗一輪就是一輪。"""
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
                            lambda **kwargs: ([{'id': 'x'}], True))
        monkeypatch.setattr(
            'geobingan_sync.steps.weekly_snapshot.check_monthly_activity_trend',
            lambda notify=False: None)
        assert refresh_pdf_inventory.main([]) == 0
        got = step_results.read_carryover(step_results.INVENTORY)
        assert got == {**got, 'ok': True, 'pending': False, 'consecutive_failures': 0}

    def test_a_counter_older_than_the_inventory_is_not_evidence(self, tmp_path):
        """major 2：結果檔寫不進去時計數會停在舊值。

        清單明明 12/29 掃過、44,314 筆，計數卻還停在「連續 3 輪沒更新」——
        照舊版判準會報 error，而那句話是假的。正常順序一定是先寫清單再寫結果，
        所以「結果檔比清單舊」就代表計數沒跟上，不可以拿來判燈。
        """
        base = tmp_path / 'state'
        base.mkdir()
        step_results.write(step_results.INVENTORY,
                           {'ok': False, 'consecutive_failures': 3,
                            'reason': 'TimeoutError: The read operation timed out'},
                           now=datetime(2026, 12, 24, 10, 20), base=str(base))
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-29T10:15:00'),
            sync_path=_sync(tmp_path, '2026-12-29T10:30:00'),
            now=NOW.replace(day=30), result_base=str(base))
        assert level == 'warning', msg
        assert '連續 3 輪' not in msg, '不可以報出一句和清單自相矛盾的話'
        assert '比清單的掃描時間還舊' in msg

    def test_a_counter_newer_than_the_inventory_is_still_evidence(self, tmp_path):
        """對照組：正常順序（先清單後結果）下，絕對判準照樣亮。"""
        base = tmp_path / 'state'
        base.mkdir()
        step_results.write(step_results.INVENTORY,
                           {'ok': False, 'consecutive_failures': 3, 'reason': 'TimeoutError'},
                           now=datetime(2026, 12, 29, 10, 20), base=str(base))
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-23T10:07:53'),
            sync_path=_sync(tmp_path, '2026-12-23T10:30:00'),
            now=NOW.replace(day=30), result_base=str(base))
        assert level == 'error', msg
        assert '連續 3 輪' in msg
