"""download_pdf_list 的候選 fallback 行為（PR #78 review P1）。

動態解析的清單 URL 可能解析成功卻已失效（404/500 或回傳 HTTP 200 的 HTML
錯誤頁）。此時須：(1)raise_for_status + %PDF 驗證擋掉錯誤頁；(2)動態 URL
重試耗盡後改用靜態 pdf_list_url，而非卡死或把錯誤頁寫成 PDF。
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import geobingan_sync.steps.sync_permits as sp
from geobingan_sync.steps.sync_permits import PermitSync
from pdf_fixtures import PERMIT_LIST_PDF

DYN = 'http://dyn.example/list.pdf'
STATIC = 'http://static.example/list.pdf'
#: 🔴 2026-12-30 之後不能再用假的 PDF bytes：`download_pdf_list()` 會在採用候選前
#: 驗證「內容裡找不找得到建照號」，假 bytes 會被那道驗證擋下。為了讓測試過而去
#: patch 掉驗證，等於把這次事故要修的東西測掉了——所以改用真的讀得出建照號的
#: 最小 PDF（見 tests/pdf_fixtures.py）。
GOOD_PDF = PERMIT_LIST_PDF


class _FakeResp:
    def __init__(self, content=b'', status=200):
        self.content = content
        self._status = status

    def raise_for_status(self):
        if self._status >= 400:
            raise Exception(f'HTTP {self._status}')


def _ps():
    return PermitSync(city={'name': '測試', 'list_page_url': 'http://page', 'pdf_list_url': STATIC})


def _setup(monkeypatch, router):
    # 動態解析固定回傳 DYN；requests.get 依 url 路由
    monkeypatch.setattr(sp, 'resolve_list_pdf_candidates', lambda page, **k: [(DYN, 'f.pdf')])
    monkeypatch.setattr(sp.requests, 'get', lambda url, **k: router(url))
    monkeypatch.setattr(sp.time, 'sleep', lambda *a, **k: None)


def test_falls_back_to_static_when_dynamic_404(monkeypatch, tmp_path):
    def router(url):
        return _FakeResp(status=404) if url == DYN else _FakeResp(content=GOOD_PDF)
    _setup(monkeypatch, router)

    dest = str(tmp_path / 'list.pdf')
    path = _ps().download_pdf_list(max_attempts=1, dest=dest)
    assert path == dest                          # 不得寫進正式路徑
    assert open(path, 'rb').read() == GOOD_PDF   # 拿到靜態版，不是錯誤頁


def test_rejects_html_error_page_http200(monkeypatch, tmp_path):
    def router(url):
        # 動態 URL 回 200 但內容是 HTML 錯誤頁（非 PDF）
        return _FakeResp(content=b'<html>404 not found</html>', status=200) if url == DYN else _FakeResp(content=GOOD_PDF)
    _setup(monkeypatch, router)

    path = _ps().download_pdf_list(max_attempts=1, dest=str(tmp_path / 'list.pdf'))
    assert open(path, 'rb').read() == GOOD_PDF


def test_raises_when_all_candidates_fail(monkeypatch, tmp_path):
    """所有候選都失敗要拋 RuntimeError，不是 sys.exit。

    改法理由（review #112 P2）：SystemExit 繼承 BaseException，run() 的
    `except Exception` 與城市迴圈的 `except Exception` 都接不到，於是
    run 層級失敗原因不會落檔，健康檢查只能說「原因未記錄」。
    """
    def router(url):
        return _FakeResp(status=500)
    _setup(monkeypatch, router)

    with pytest.raises(RuntimeError) as exc:
        _ps().download_pdf_list(max_attempts=1, dest=str(tmp_path / 'list.pdf'))
    assert '下載建案列表失敗' in str(exc.value)
    assert not isinstance(exc.value, SystemExit)


def test_never_writes_to_production_path_by_default(monkeypatch, tmp_path):
    """回歸：測試不得寫進 PERMIT_LIST_PATH（正式落地路徑）。

    2026-09-16：這些測試原本寫死 /tmp/permit_list.pdf，在跑過測試的機器上留下
    37 bytes 假清單，導致以該檔做的人工判讀誤判某建案已從政府清單下架。
    """
    import geobingan_sync.steps.sync_permits as sp
    prod = tmp_path / 'production_list.pdf'
    monkeypatch.setattr(sp, 'PERMIT_LIST_PATH', str(prod))
    _setup(monkeypatch, lambda url: _FakeResp(content=GOOD_PDF))

    dest = str(tmp_path / 'injected.pdf')
    path = _ps().download_pdf_list(max_attempts=1, dest=dest)
    assert path == dest
    assert not prod.exists(), '注入 dest 時不可碰正式路徑'


def test_defaults_to_production_path_when_dest_omitted(monkeypatch, tmp_path):
    """正式流程（不帶 dest）仍落在設定的路徑，行為不變。"""
    import geobingan_sync.steps.sync_permits as sp
    prod = tmp_path / 'production_list.pdf'
    monkeypatch.setattr(sp, 'PERMIT_LIST_PATH', str(prod))
    _setup(monkeypatch, lambda url: _FakeResp(content=GOOD_PDF))

    assert _ps().download_pdf_list(max_attempts=1) == str(prod)
    assert prod.read_bytes() == GOOD_PDF


class TestTheWrongDocumentIsSkipped:
    """🔴 2026-12-30 事故的整合層回歸測試。

    那天下載到的是同一個發布頁上的「增設電梯問答集」——`%PDF` 那關照樣過，
    一路到解析才發現 0 筆建照號，而那時整輪同步已經停擺。驗證必須在「採用
    這個候選」之前。
    """

    FAQ = 'http://dyn.example/faq.pdf'

    def _setup(self, monkeypatch, router, candidates):
        monkeypatch.setattr(sp, 'resolve_list_pdf_candidates', lambda page, **k: candidates)
        monkeypatch.setattr(sp.requests, 'get', lambda url, **k: router(url))
        monkeypatch.setattr(sp.time, 'sleep', lambda *a, **k: None)

    def test_it_skips_the_faq_and_takes_the_list(self, monkeypatch, tmp_path):
        from pdf_fixtures import NOT_THE_LIST_PDF
        hits = []

        def router(url):
            hits.append(url)
            return _FakeResp(content=NOT_THE_LIST_PDF if url == self.FAQ else GOOD_PDF)

        self._setup(monkeypatch, router,
                    [(self.FAQ, '問答集.pdf'), (DYN, '表單回復_1151202.pdf')])
        dest = str(tmp_path / 'list.pdf')
        ps = _ps()
        assert ps.download_pdf_list(max_attempts=3, dest=dest) == dest
        assert open(dest, 'rb').read() == GOOD_PDF, '寫下去的必須是清單那一份'
        assert ps.list_label == '表單回復_1151202.pdf'

    def test_the_wrong_document_is_not_retried(self, monkeypatch, tmp_path):
        """內容不對不是 transient——重試同一個 URL 只會拿到同一份 43 MB 的錯檔。"""
        from pdf_fixtures import NOT_THE_LIST_PDF
        hits = []

        def router(url):
            hits.append(url)
            return _FakeResp(content=NOT_THE_LIST_PDF if url == self.FAQ else GOOD_PDF)

        self._setup(monkeypatch, router,
                    [(self.FAQ, '問答集.pdf'), (DYN, '表單回復_1151202.pdf')])
        ps = _ps()
        ps.download_pdf_list(max_attempts=3, dest=str(tmp_path / 'list.pdf'))
        # r1 指出的斷言缺口：只數 FAQ 次數的話，「跳過真正的動態清單、直接採用靜態版」
        # 也會通過。要斷言完整的請求序列。
        assert hits == [self.FAQ, DYN], f'請求序列應為 [錯檔, 清單]，實際 {hits}'
        assert ps.list_source == '動態'

    def test_it_falls_back_to_static_when_no_dynamic_candidate_is_the_list(
            self, monkeypatch, tmp_path):
        from pdf_fixtures import NOT_THE_LIST_PDF

        def router(url):
            return _FakeResp(content=GOOD_PDF if url == STATIC else NOT_THE_LIST_PDF)

        self._setup(monkeypatch, router, [(DYN, '問答集.pdf')])
        dest = str(tmp_path / 'list.pdf')
        ps = _ps()
        assert ps.download_pdf_list(max_attempts=1, dest=dest) == dest
        assert open(dest, 'rb').read() == GOOD_PDF
        assert ps.list_source == '靜態'

    def test_it_raises_when_nothing_is_the_list(self, monkeypatch, tmp_path):
        """全部候選都不是清單時要拋 RuntimeError（不是寫下一份錯檔、不是 sys.exit）。"""
        from pdf_fixtures import NOT_THE_LIST_PDF
        self._setup(monkeypatch, lambda url: _FakeResp(content=NOT_THE_LIST_PDF),
                    [(DYN, '問答集.pdf')])
        dest = tmp_path / 'list.pdf'
        with pytest.raises(RuntimeError) as e:
            _ps().download_pdf_list(max_attempts=1, dest=str(dest))
        assert '建照清單' in str(e.value)
        assert not dest.exists(), '驗不過就不可以把檔案寫下去'

    def test_a_document_that_only_cites_a_permit_is_skipped(self, monkeypatch, tmp_path):
        """r1 major 2：有建照號但沒有對應網址的文件，不是可用清單。

        修正前：驗證只看「找不找得到建照號」→ 這種文件通過、被寫下、直接 return，
        下游解析出空 mapping，而後面真正的清單一個都不會被試到。
        """
        from pdf_fixtures import pdf_with_text
        cites = pdf_with_text('問：案例 114建字第0040號 要怎麼申請？')
        hits = []

        def router(url):
            hits.append(url)
            return _FakeResp(content=cites if url == self.FAQ else GOOD_PDF)

        self._setup(monkeypatch, router, [(self.FAQ, '問答集.pdf'), (DYN, '表單回復.pdf')])
        dest = str(tmp_path / 'list.pdf')
        assert _ps().download_pdf_list(max_attempts=1, dest=dest) == dest
        assert open(dest, 'rb').read() == GOOD_PDF, '寫下去的必須是配得出網址的那一份'
        assert hits == [self.FAQ, DYN]

    def test_a_truncated_response_is_retried_not_abandoned(self, monkeypatch, tmp_path):
        """r1 minor 3：讀不出來 ≠ 不是清單。

        截斷的 HTTP 200 回應（以 %PDF 開頭、內容不全）下一次可能就完整了，所以要走
        一般 retry；壓成「這個候選不是清單」的話，即使下一次拿得到完整清單也沒機會。
        """
        attempts = []

        def router(url):
            attempts.append(url)
            # 第一次回截斷的 PDF，第二次回完整清單
            return _FakeResp(content=GOOD_PDF[:300] if len(attempts) == 1 else GOOD_PDF)

        self._setup(monkeypatch, router, [(DYN, '表單回復.pdf')])
        dest = str(tmp_path / 'list.pdf')
        assert _ps().download_pdf_list(max_attempts=3, dest=dest) == dest
        assert open(dest, 'rb').read() == GOOD_PDF
        assert attempts == [DYN, DYN], f'截斷的回應要重試同一個 URL，實際 {attempts}'
