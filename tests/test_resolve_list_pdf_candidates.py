"""發布頁上有好幾份 PDF 時，要挑到**建照清單**那一份。

🔴 2026-12-30 事故：原本的 `resolve_list_pdf_url()` 回「頁面上第一個 `.pdf` 連結」。
那天發布頁多掛了一份「臺北市老舊公寓增設電梯問答集」（掃描版、193 頁、43 MB），
它佔了第 1、2、4 個連結，真正的清單 `表單回復_1151202.pdf` 排在第 3 個、內容動都
沒動——於是那輪下載到問答集、177 頁抽不到文字、0 筆建照號，台北市同步整個停擺
（47.6 分鐘後以「步驟1: 同步 PDF 失敗」收尾）。

現在兩道防線：檔名樣式**排序**候選（便宜的提示），下載後**驗證內容真的有建照號**
才採用（唯一靠得住的判準）。檔名那道失效時（政府改名）內容那道仍然擋得住。
"""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import geobingan_sync.steps.sync_permits as sp
from geobingan_sync.steps.sync_permits import (looks_like_permit_list,
                                               resolve_list_pdf_candidates)
from pdf_fixtures import NOT_THE_LIST_PDF, PERMIT_LIST_PDF, pdf_with_text

PAGE = 'https://cmo.gov.taipei/cp.aspx?n=DDC36EA7C18D67F2'
FAQ = '「臺北市老舊公寓增設電梯問答集 」115年12月版.pdf'
LIST = '表單回復_1151202.pdf'


def _b64(s):
    return base64.b64encode(s.encode('utf-8')).decode('ascii')


def _link(fname, path):
    return (f'https://www-ws.gov.taipei/Download.ashx?u={_b64(path)}'
            f'&amp;n={_b64(fname)}&amp;icon=..pdf')


def _html(*entries):
    body = ''.join(f'<a href="{_link(f, p)}">pdf</a>' for f, p in entries)
    return f'<html><body><a href="/cp.aspx?n=x">導覽</a>{body}</body></html>'


class _Resp:
    def __init__(self, text='', exc=None):
        self._text, self._exc = text, exc

    @property
    def text(self):
        return self._text

    def raise_for_status(self):
        if self._exc:
            raise self._exc


def _patch_get(monkeypatch, resp):
    monkeypatch.setattr(sp.requests, 'get', lambda *a, **k: resp)


class TestTheRealPageShapeOf20261230:
    """用 2026-12-30 當天發布頁真正的形狀（問答集 1、2、4，清單 3）。"""

    def _page(self, monkeypatch):
        _patch_get(monkeypatch, _Resp(text=_html(
            (FAQ, '/001/Upload/845/relfile/0/125557/faq.pdf'),
            (FAQ, '/001/Upload/845/relfile/0/125557/faq.pdf'),
            (LIST, '/001/Upload/845/relfile/0/125556/list.pdf'),
            (FAQ, '/001/Upload/845/relfile/0/125557/faq.pdf'),
        )))

    def test_the_permit_list_is_tried_first(self, monkeypatch):
        """這支就是事故的回歸測試：清單不在第一個，也必須先試它。"""
        self._page(monkeypatch)
        got = resolve_list_pdf_candidates(PAGE)
        assert got, '至少要解析出候選'
        assert got[0][1] == LIST, f'第一個候選應該是清單，實際是 {got[0][1]}'

    def test_duplicate_links_are_collapsed(self, monkeypatch):
        """問答集重複 3 次——不去重的話會把同一份錯檔下載三遍（每次 43 MB）。"""
        self._page(monkeypatch)
        got = resolve_list_pdf_candidates(PAGE)
        assert len(got) == 2, f'去重後應該剩 2 個候選，實際 {[n for _, n in got]}'

    def test_the_other_pdf_is_still_offered_as_a_fallback(self, monkeypatch):
        """排後面不等於丟掉：萬一清單那份下載不到，還是要有東西可試。"""
        self._page(monkeypatch)
        assert [n for _, n in resolve_list_pdf_candidates(PAGE)][1] == FAQ


class TestTheRankingIsOnlyAHint:
    def test_an_unrecognised_name_is_still_a_candidate(self, monkeypatch):
        """政府改名時，檔名提示失效但不可以讓候選變空——交給內容驗證把關。"""
        _patch_get(monkeypatch, _Resp(text=_html(('建案清單_1160105.pdf', '/p/new.pdf'))))
        got = resolve_list_pdf_candidates(PAGE)
        assert [n for _, n in got] == ['建案清單_1160105.pdf']

    def test_page_order_is_kept_within_the_same_group(self, monkeypatch):
        _patch_get(monkeypatch, _Resp(text=_html(
            ('甲.pdf', '/p/a.pdf'), ('乙.pdf', '/p/b.pdf'), ('丙.pdf', '/p/c.pdf'))))
        assert [n for _, n in resolve_list_pdf_candidates(PAGE)] == ['甲.pdf', '乙.pdf', '丙.pdf']

    def test_urls_are_absolute_and_unescaped(self, monkeypatch):
        _patch_get(monkeypatch, _Resp(text=_html((LIST, '/p/list.pdf'))))
        url, _ = resolve_list_pdf_candidates(PAGE)[0]
        assert url.startswith('https://www-ws.gov.taipei/') and '&amp;' not in url
        assert 'Download.ashx' in url


class TestFailuresGiveAnEmptyList:
    """任何失敗都回 `[]`，由呼叫端 fallback 到靜態 URL——nightly 不因頁面改版中斷。"""

    def test_no_pdf_link(self, monkeypatch):
        html = ('<html><body><a href="https://x/Download.ashx?u=' + _b64('/p/f.xlsx')
                + '&n=' + _b64('某表.xlsx') + '">xlsx</a></body></html>')
        _patch_get(monkeypatch, _Resp(text=html))
        assert resolve_list_pdf_candidates(PAGE) == []

    def test_http_error(self, monkeypatch):
        _patch_get(monkeypatch, _Resp(exc=Exception('boom')))
        assert resolve_list_pdf_candidates(PAGE) == []

    def test_request_exception(self, monkeypatch):
        def _boom(*a, **k):
            raise Exception('network down')
        monkeypatch.setattr(sp.requests, 'get', _boom)
        assert resolve_list_pdf_candidates(PAGE) == []


class TestTheContentCheck:
    """唯一靠得住的判準：裡面找不找得到建照號。"""

    def test_a_list_is_recognised(self):
        assert looks_like_permit_list(PERMIT_LIST_PDF) is True

    def test_the_faq_is_rejected(self):
        assert looks_like_permit_list(NOT_THE_LIST_PDF) is False

    def test_bytes_that_are_not_a_pdf_are_rejected(self):
        assert looks_like_permit_list(b'<html>404</html>') is False

    def test_a_permit_on_a_later_page_still_counts(self):
        """刻意不設「只掃前 N 頁」：前面有封面或目錄的清單不可以被誤殺。"""
        assert looks_like_permit_list(pdf_with_text('封面', '目錄', '114建字第0041號')) is True

    def test_one_unreadable_page_does_not_abort_the_scan(self, monkeypatch):
        """單頁抽取失敗不代表整份不是清單——下游 `parse_pdf_list()` 也是這樣處理的。

        這支把 reader 整個換掉（所以傳什麼 bytes 都無所謂），測的就是
        `looks_like_permit_list()` 那個「這頁拋例外就跳過、繼續看下一頁」的迴圈。
        """
        seen = []

        class _Page:
            def __init__(self, text, boom=False):
                self._text, self._boom = text, boom

            def extract_text(self):
                seen.append(self._text)
                if self._boom:
                    raise ValueError('這頁壞了')
                return self._text

        class _Reader:
            def __init__(self, stream):
                self.pages = [_Page('第一頁', boom=True), _Page('114建字第0042號')]

        monkeypatch.setattr(sp.pypdf, 'PdfReader', _Reader)
        assert looks_like_permit_list(b'reader has been replaced') is True
        assert seen == ['第一頁', '114建字第0042號'], '第 1 頁失敗後要繼續掃下一頁'

    def test_a_reader_that_blows_up_is_not_the_list(self, monkeypatch):
        """連 PDF 都讀不開時回 False，不可以讓例外往上炸掉整輪同步。"""
        def _boom(stream):
            raise Exception('壞掉的 PDF')
        monkeypatch.setattr(sp.pypdf, 'PdfReader', _boom)
        assert looks_like_permit_list(b'%PDF-1.7 broken') is False
