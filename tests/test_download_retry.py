"""Tests for PermitSync.download_pdf_list retry-with-backoff (#59).

retry 是錯誤處理路徑、production 最少被走到，這裡用注入的假 requests + 假 sleep
驗 retry loop 真的會重試（而非第一次就放棄）、滿 max_attempts 後才 sys.exit(1)。
"""
import sys
import os

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from geobingan_sync.steps import sync_permits
from geobingan_sync.steps.sync_permits import PermitSync
from pdf_fixtures import PERMIT_LIST_PDF

#: 🔴 2026-12-30 之後，`download_pdf_list()` 會在採用候選前驗證「配不配得出
#: 建照號→網址」，所以這裡不能再用 `b'%PDF-1.4 fake'` 這種假 bytes——那會被驗證擋下，
#: 這幾支測的 retry loop 就永遠走不到成功那條。改用真的讀得出建照號的最小 PDF。
LIST_PDF = PERMIT_LIST_PDF


class _FakeResp:
    def __init__(self, content=LIST_PDF):
        self.content = content

    def raise_for_status(self):
        pass


class _FakeRequests:
    """script 為 list，元素是 _FakeResp（回傳）或 Exception 實例（raise）。"""
    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def get(self, url, **kwargs):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _make_sync():
    return PermitSync(city={'name': 'T', 'pdf_list_url': 'https://example.test/list.pdf'})


def _patch(monkeypatch, fake, slept):
    monkeypatch.setattr(sync_permits, 'requests', fake)
    monkeypatch.setattr(sync_permits.time, 'sleep', lambda s: slept.append(s))


class TestDownloadRetry:
    def test_succeeds_after_two_failures(self, monkeypatch, tmp_path):
        slept = []
        fake = _FakeRequests([
            OSError('dns fail 1'),
            OSError('dns fail 2'),
            _FakeResp(LIST_PDF),
        ])
        _patch(monkeypatch, fake, slept)
        dest = str(tmp_path / 'list.pdf')
        path = _make_sync().download_pdf_list(max_attempts=3, dest=dest)
        assert path == dest
        assert fake.calls == 3        # 真的重試到第 3 次才成功
        assert slept == [5, 10]       # backoff 5s, 10s（成功前各睡一次）
        with open(path, 'rb') as f:
            assert f.read() == LIST_PDF

    def test_all_fail_raises_after_max_attempts(self, monkeypatch, tmp_path):
        """重試耗盡後拋 RuntimeError（原為 sys.exit(1)，見 review #112 P2）。

        retry 行為本身不變：嘗試滿次數才放棄、最後一次失敗不再 sleep。
        """
        slept = []
        fake = _FakeRequests([OSError('x'), OSError('x'), OSError('x')])
        _patch(monkeypatch, fake, slept)
        with pytest.raises(RuntimeError) as exc:
            _make_sync().download_pdf_list(max_attempts=3, dest=str(tmp_path / 'list.pdf'))
        assert '下載建案列表失敗' in str(exc.value)
        assert not isinstance(exc.value, SystemExit)
        assert fake.calls == 3        # 嘗試滿 max_attempts 才放棄
        assert slept == [5, 10]       # 最後一次失敗不再 sleep

    def test_first_try_success_no_retry(self, monkeypatch, tmp_path):
        slept = []
        fake = _FakeRequests([_FakeResp(LIST_PDF)])
        _patch(monkeypatch, fake, slept)
        path = _make_sync().download_pdf_list(dest=str(tmp_path / 'list.pdf'))
        assert fake.calls == 1        # 一次成功不重試
        assert slept == []
