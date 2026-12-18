"""Tests for monthly activity trend helpers in weekly_snapshot.

Covers the pure-function helpers added in PR #35 — _months_back and
_bin_pdfs_by_report_month — without touching state files or notify channels.
"""
import json
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from geobingan_sync.steps.weekly_snapshot import _bin_pdfs_by_report_month, _months_back


class TestMonthsBack:
    def test_one_month_within_year(self):
        assert _months_back(2026, 5, 1) == (2026, 4)

    def test_cross_year_boundary_one(self):
        assert _months_back(2026, 1, 1) == (2025, 12)

    def test_cross_year_boundary_three(self):
        assert _months_back(2026, 1, 3) == (2025, 10)

    def test_zero_no_op(self):
        assert _months_back(2026, 5, 0) == (2026, 5)

    def test_twelve_months_back(self):
        assert _months_back(2026, 5, 12) == (2025, 5)


class TestBinPdfsByReportMonth:
    def test_roc_seven_digit_filename(self):
        # 民國 1150301 = 2026-03-01
        result = _bin_pdfs_by_report_month([{'name': '建案A_1150301.pdf'}])
        assert result.get((2026, 3)) == 1

    def test_iso_filename(self):
        result = _bin_pdfs_by_report_month([{'name': 'B-2026-04-15.pdf'}])
        assert result.get((2026, 4)) == 1

    def test_unparseable_filename_skipped(self):
        result = _bin_pdfs_by_report_month([{'name': 'no-date-here.pdf'}])
        assert sum(result.values()) == 0

    def test_missing_name_field_safe(self):
        result = _bin_pdfs_by_report_month([{}])
        assert sum(result.values()) == 0

    def test_mixed_formats_aggregate(self):
        pdfs = [
            {'name': '建案A_1150301.pdf'},   # 2026-03
            {'name': '建案A_1150315.pdf'},   # 2026-03
            {'name': 'B-2026-04-02.pdf'},    # 2026-04
            {'name': 'no-date.pdf'},
        ]
        result = _bin_pdfs_by_report_month(pdfs)
        assert result.get((2026, 3)) == 2
        assert result.get((2026, 4)) == 1
        assert sum(result.values()) == 3


class TestTheAlertStateIsOnlyCommittedWhenItWasActuallySent:
    """🔴 2026-12-14 兩輪審查都抓到：有兩種方式會把當月的告警靜靜吞掉。

    1. 乾跑（不帶 --notify）沒發通知，卻寫了 `last_alerted_month`；下一輪帶
       `--notify` 時「同一個月只警告一次」就直接 return，通知呼叫 **0 次**。
       而健檢的修復指示正好是跑不帶 --notify 的那條命令——照著做就吞掉。
    2. 帶了 --notify 但通道失敗時，狀態照樣落地，不會重試。

    README 寫的是「不帶 --notify 的乾跑為唯讀，不會悄悄把問題標成『已看過』」，
    而且 alert_state 早就是 plan → send → commit。這裡跟著同一條規矩。
    """

    @pytest.fixture
    def firing(self, tmp_path, monkeypatch):
        """佈置一個「上個月歸零、前 3 月有量」的情境，門檻一定會觸發。"""
        from geobingan_sync.steps import weekly_snapshot as ws

        pdfs = []
        for month in (8, 9, 10):
            pdfs += [{'name': f'案{month}-{i}-2026-{month:02d}-15.pdf'} for i in range(20)]
        monkeypatch.setattr(ws, '_load_pdf_inventory', lambda: pdfs)
        state_file = tmp_path / 'monthly_activity_alert.json'
        monkeypatch.setattr(ws, 'MONTHLY_ALERT_STATE', str(state_file))

        class _FrozenDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 12, 14, 10, 5)

        monkeypatch.setattr(ws, 'datetime', _FrozenDatetime)
        return ws, state_file

    def _patch_channel(self, monkeypatch, result):
        from geobingan_sync import notify
        calls = []

        def _send(title, message, **kw):
            calls.append(title)
            return result

        monkeypatch.setattr(notify, 'send_notification', _send)
        return calls

    def test_a_dry_run_sends_nothing_and_records_nothing(self, firing, monkeypatch, capsys):
        ws, state_file = firing
        calls = self._patch_channel(monkeypatch, [('ClickUp', True)])
        ws.check_monthly_activity_trend(notify=False)
        assert calls == [], '乾跑不可以發送'
        assert not state_file.exists(), '乾跑不可以把這個月標成「已告警」'
        assert '唯讀' in capsys.readouterr().out

    def test_a_dry_run_does_not_suppress_the_next_real_run(self, firing, monkeypatch):
        ws, state_file = firing
        self._patch_channel(monkeypatch, [('ClickUp', True)])
        ws.check_monthly_activity_trend(notify=False)
        calls = self._patch_channel(monkeypatch, [('ClickUp', True)])
        ws.check_monthly_activity_trend(notify=True)
        assert len(calls) == 1, '乾跑之後，帶 --notify 那輪仍然要送出去'
        assert json.loads(state_file.read_text(encoding='utf-8'))['last_alerted_month'] \
            == '2026-11'

    def test_a_failed_delivery_is_retried_next_round(self, firing, monkeypatch):
        ws, state_file = firing
        calls = self._patch_channel(monkeypatch, [('ClickUp', False)])
        ws.check_monthly_activity_trend(notify=True)
        assert len(calls) == 1
        assert not state_file.exists(), '沒送達就不可以落地，否則不會重試'
        calls = self._patch_channel(monkeypatch, [('ClickUp', True)])
        ws.check_monthly_activity_trend(notify=True)
        assert len(calls) == 1, '下一輪要重試同一則'
        assert state_file.exists()

    def test_delivery_is_judged_by_clickup_not_macos(self, firing, monkeypatch):
        """macOS 通知在這台機器上本來就常失敗，拿它當依據會把沒送出去記成已送出。"""
        ws, state_file = firing
        self._patch_channel(monkeypatch, [('macOS', False), ('ClickUp', True)])
        ws.check_monthly_activity_trend(notify=True)
        assert state_file.exists(), 'ClickUp 成功就算送達'

        state_file.unlink()
        self._patch_channel(monkeypatch, [('macOS', True), ('ClickUp', False)])
        ws.check_monthly_activity_trend(notify=True)
        assert not state_file.exists(), 'macOS 成功不算送達'

    def test_an_exception_from_the_channel_does_not_commit(self, firing, monkeypatch):
        ws, state_file = firing
        from geobingan_sync import notify

        def _boom(*a, **k):
            raise RuntimeError('clickup is down')

        monkeypatch.setattr(notify, 'send_notification', _boom)
        ws.check_monthly_activity_trend(notify=True)
        assert not state_file.exists()
