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
from geobingan_sync.steps.sync_permits import (CANDIDATE_IS_LIST, CANDIDATE_NOT_LIST,
                                               CANDIDATE_UNREADABLE,
                                               classify_pdf_candidate,
                                               pair_permits_with_urls,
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
    """判準＝「配得出建照號→網址嗎」，用的是下游解析器同一支函式。

    第一版修正只驗「找不找得到建照號」，外部審查（2026-12-30 r1）指出兩個問題：
    (1) 解析器會先清掉所有空白，驗證卻比對原始輸出——`114 建字第 0040 號` 這種抽取
    結果會「驗證不過、其實解析得出來」，真清單反而被跳過；(2)「有建照號」不等於
    「可用清單」，只在內文引用某個建照號、沒有對應網址的文件會驗證通過、被寫下、
    直接 return，後面真正的清單一個都不會被試到。
    """

    def test_a_list_is_recognised(self):
        assert classify_pdf_candidate(PERMIT_LIST_PDF) == CANDIDATE_IS_LIST

    def test_the_faq_is_rejected(self):
        assert classify_pdf_candidate(NOT_THE_LIST_PDF) == CANDIDATE_NOT_LIST

    def test_bytes_that_are_not_a_pdf_are_unreadable(self):
        assert classify_pdf_candidate(b'<html>404</html>') == CANDIDATE_UNREADABLE

    def test_a_permit_split_by_whitespace_still_counts(self):
        """r1 major 1：解析器清掉所有空白，驗證也必須——否則比解析嚴，誤殺真清單。"""
        spaced = '114 建字第 0040 號 https://drive.google.com/drive/folders/AAA'
        assert classify_pdf_candidate(pdf_with_text(spaced)) == CANDIDATE_IS_LIST

    def test_a_permit_broken_across_lines_still_counts(self):
        assert classify_pdf_candidate(
            pdf_with_text('114建字第', '0040號', 'https://drive.google.com/x')) == CANDIDATE_IS_LIST

    def test_a_permit_without_a_url_is_not_a_usable_list(self):
        """r1 major 2：問答集舉例引用建照號、但沒有對應網址——那不是可用清單。"""
        assert classify_pdf_candidate(
            pdf_with_text('案例：114建字第0040號')) == CANDIDATE_NOT_LIST

    def test_the_validator_and_the_parser_answer_the_same_question(self):
        """判定為清單 ⇔ 配對函式真的配得出東西（同一支函式，不會漂開）。"""
        for text in ('114 建字第 0040 號 https://drive.google.com/a',
                     '114建字第0040號https://drive.google.com/a'):
            assert pair_permits_with_urls(text)[0], text
            assert classify_pdf_candidate(pdf_with_text(text)) == CANDIDATE_IS_LIST, text
        for text in ('案例：114建字第0040號', '臺北市老舊公寓增設電梯問答集'):
            assert not pair_permits_with_urls(text)[0], text
            assert classify_pdf_candidate(pdf_with_text(text)) == CANDIDATE_NOT_LIST, text

    def test_a_truncated_response_is_unreadable_not_rejected(self):
        """r1 minor 3：截斷的回應重試下一次可能就完整了，不可以當成「候選不對」。"""
        assert classify_pdf_candidate(PERMIT_LIST_PDF[:300]) == CANDIDATE_UNREADABLE

    def test_a_permit_on_a_later_page_still_counts(self):
        """刻意不設「只掃前 N 頁」：前面有封面或目錄的清單不可以被誤殺。"""
        assert classify_pdf_candidate(
            pdf_with_text('封面', '目錄', '114建字第0041號https://drive.google.com/b')
        ) == CANDIDATE_IS_LIST

    def test_one_unreadable_page_does_not_abort_the_scan(self, monkeypatch):
        """單頁抽取失敗不代表整份不是清單——下游 `parse_pdf_list()` 也是這樣處理的。"""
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
                self.pages = [_Page('第一頁', boom=True),
                              _Page('114建字第0042號https://drive.google.com/c')]

        monkeypatch.setattr(sp.pypdf, 'PdfReader', _Reader)
        assert classify_pdf_candidate(b'reader has been replaced') == CANDIDATE_IS_LIST
        assert seen == ['第一頁', '114建字第0042號https://drive.google.com/c'], \
            '第 1 頁失敗後要繼續掃下一頁'

    def test_a_page_failure_with_no_match_is_unreadable(self, monkeypatch):
        """有頁面抽不出來又什麼都沒配到 → 不能斷言「確定不是清單」。"""
        class _Page:
            def extract_text(self):
                raise ValueError('這頁壞了')

        class _Reader:
            def __init__(self, stream):
                self.pages = [_Page()]

        monkeypatch.setattr(sp.pypdf, 'PdfReader', _Reader)
        assert classify_pdf_candidate(b'x') == CANDIDATE_UNREADABLE

    def test_a_reader_that_blows_up_is_unreadable(self, monkeypatch):
        def _boom(stream):
            raise Exception('壞掉的 PDF')
        monkeypatch.setattr(sp.pypdf, 'PdfReader', _boom)
        assert classify_pdf_candidate(b'%PDF-1.7 broken') == CANDIDATE_UNREADABLE
