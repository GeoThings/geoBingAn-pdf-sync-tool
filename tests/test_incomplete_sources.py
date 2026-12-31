"""Q-232：某個來源整個沒取到，不可以變成「沒有告警」。

`build_registry()` 每一輪會**無條件清掉每筆的 `live_alerts`** 再用這次抓到的資料
重填（那段註解寫的是「避免殘留錯誤匹配」，本身沒錯）。於是來源 6 只要回空字典，
產物就被改寫成「全部建案都沒有告警」，而讀它的有三處：週報的 🔴 行動值／⚠️ 警戒值
（`generate_weekly_report.py:72`）、步驟 3 的監測追蹤報告
（`generate_permit_tracking_report.py:861`）、快照的監測警戒
（`weekly_snapshot.py:146`）。

原本三個 API 來源的失敗都是靜默的：
- 來源 6 `except Exception: print; return {}`，呼叫端完全不知道。
- 來源 4／5 分頁中途碰到非 200 就 `break`，把「前幾頁」當成全部。

修法沿用 `pdf-sync/Z-1023-1` 的同一個判斷（量不到的不記成 0，改成讓這一步失敗）：
來源各自回報完整性，`build_registry()` 在**還沒動到任何產物**的位置擋下來，這一輪
不發布，registry 維持上一輪那份由完整來源建出來的資料。失敗由
`pdf-sync/Z-1231-1` 的四個出口各說一次。
"""
import json
import os
import pathlib
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from geobingan_sync import permit_registry, step_results        # noqa: E402
from geobingan_sync.steps import match_permits as mp            # noqa: E402

PRIOR = {
    '114建字第0001號': {
        'name': '有告警的那一案', 'updated_at': '2026-12-29T10:14:18.604781',
        'live_alerts': {'danger': [{'level': '行動值', 'detail': '傾斜 0.004',
                                    'date': '2026-12-28', 'sensor': 'TI-01',
                                    'tone': 'danger'}]},
    },
}


class _Response:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


@pytest.fixture
def api(monkeypatch):
    """把 `_session.get` 換掉，並且不要真的去要 token。"""
    monkeypatch.setattr(mp, 'get_api_token', lambda: 'T')
    calls = []

    def setup(responder):
        def fake_get(url, **kw):
            calls.append(url)
            return responder(url, len(calls))
        monkeypatch.setattr(mp._session, 'get', fake_get)
        return calls
    return setup


# ───────────────────── 來源各自回報完整性 ─────────────────────

class TestEachSourceReportsItsOwnCompleteness:

    def test_an_exception_in_the_alerts_fetch_is_reported(self, api):
        def boom(url, n):
            raise RuntimeError('ReadTimeout')
        api(boom)
        data, problem = mp.fetch_live_alerts()
        assert data == {}
        assert problem == 'RuntimeError: ReadTimeout'   # 修正前：只有 {}

    def test_a_non_200_in_the_alerts_fetch_is_reported(self, api):
        api(lambda url, n: _Response(503))
        data, problem = mp.fetch_live_alerts()
        assert data == {} and problem == 'HTTP 503'

    def test_a_good_alerts_fetch_has_no_problem(self, api):
        api(lambda url, n: _Response(200, {
            'summary': {'danger': 1, 'warning': 0},
            'alerts': [{'project': '有告警的那一案', 'level': '行動值',
                        'tone': 'danger', 'detail': '傾斜 0.004',
                        'updatedAt': '2026-12-31', 'sensor': 'TI-01'}]}))
        data, problem = mp.fetch_live_alerts()
        assert problem is None
        assert list(data) == ['有告警的那一案']

    def test_partial_project_pages_are_not_the_whole_thing(self, api):
        """第 1 頁拿到了、第 2 頁掛掉：拿到的是下限，不是全部。"""
        def responder(url, n):
            if n == 1:
                return _Response(200, {'results': [{'project_name': 'A'}],
                                       'next': 'page2'})
            return _Response(500)
        api(responder)
        projects, problem = mp.fetch_api_projects()
        assert len(projects) == 1                      # 真的拿到了第 1 頁
        assert problem == 'HTTP 500（停在第 2 頁）'      # 但不完整

    def test_a_complete_project_fetch_has_no_problem(self, api):
        api(lambda url, n: _Response(200, {'results': [{'project_name': 'A'}]}))
        projects, problem = mp.fetch_api_projects()
        assert len(projects) == 1 and problem is None

    def test_the_reports_bridge_reports_exhausted_retries(self, api):
        api(lambda url, n: _Response(401))
        bridge, problem = mp.fetch_api_report_categories()
        assert bridge == {}
        assert problem == '401 重試超過上限（停在第 1 頁）'

    def test_the_reports_bridge_reports_a_non_200(self, api):
        api(lambda url, n: _Response(502))
        bridge, problem = mp.fetch_api_report_categories()
        assert bridge == {} and problem == 'HTTP 502（停在第 1 頁）'

    def test_an_empty_but_complete_reports_fetch_is_not_a_problem(self, api):
        """200 ＋ 空結果是「真的沒有」，不是「沒取到」——兩者不可以混為一談。"""
        api(lambda url, n: _Response(200, {'results': []}))
        bridge, problem = mp.fetch_api_report_categories()
        assert bridge == {} and problem is None


# ───────────────────── 擋在發布之前 ─────────────────────

def _stub_sources(monkeypatch, reg_path, *, projects=([], None),
                  reports=({}, None), alerts=({}, None)):
    """只把六個來源與 Drive 初始化換成替身；`build_registry` 本身維持真的。"""
    class _Creds:
        @staticmethod
        def from_service_account_file(*a, **k):
            return object()

    class _SvcAccount:
        Credentials = _Creds

    monkeypatch.setattr(mp, 'service_account', _SvcAccount)
    monkeypatch.setattr(mp, 'build', lambda *a, **k: object())
    # gov 來源要**真的含這筆建案**，否則它不會進 `all_permits`、合併迴圈就不會
    # 走訪它，`live_alerts` 也不會被清掉——那樣「上一輪的告警還在」會因為錯的
    # 理由而成立（替身沒有重現真正的副作用）。
    monkeypatch.setattr(
        mp, 'fetch_gov_pdf_data',
        lambda city=None: ({'114建字第0001號': {'source_url': 'https://x/'}},
                           mp.ListMembership(frozenset({'114建字第0001號'}), True)))
    monkeypatch.setattr(mp, 'fetch_source_folder_names',
                        lambda g, svc, prior_registry=None:
                        ({}, {}, '2026-12-31T10:00:00'))
    monkeypatch.setattr(mp, 'fetch_drive_pdf_names', lambda svc: ({}, True))
    monkeypatch.setattr(mp, 'fetch_api_projects', lambda: projects)
    monkeypatch.setattr(mp, 'fetch_api_report_categories', lambda: reports)
    monkeypatch.setattr(mp, 'fetch_live_alerts', lambda: alerts)
    monkeypatch.setattr(mp, '_write_url_404_csv', lambda reg, membership, **k: None)


def _build(monkeypatch, reg_path, **kw):
    """裝好替身之後跑真正的 `build_registry()`，含真正的
    `commit_registry_with_deaths()`（所以產物與發布收據都是真的）。"""
    _stub_sources(monkeypatch, reg_path, **kw)
    return mp.build_registry()


@pytest.fixture
def reg_path(monkeypatch, tmp_path):
    p = tmp_path / 'permit_registry.json'
    p.write_text(json.dumps(PRIOR, ensure_ascii=False), encoding='utf-8')
    monkeypatch.setattr(permit_registry, 'REGISTRY_FILE', str(p))
    monkeypatch.setattr(mp, 'REGISTRY_FILE', str(p))
    monkeypatch.setattr(mp, 'load_existing_registry', lambda: json.loads(
        p.read_text(encoding='utf-8')))
    monkeypatch.setattr(mp, 'FOLDER_DEATHS_FILE', str(tmp_path / 'deaths.json'))
    return p


class TestAnIncompleteSourceDoesNotPublish:

    def test_the_round_stops_before_touching_the_registry(self, monkeypatch,
                                                          reg_path):
        before = reg_path.read_bytes()
        with pytest.raises(mp.SourceIncomplete) as e:
            _build(monkeypatch, reg_path, alerts=({}, 'HTTP 503'))
        assert '來源 6' in str(e.value)
        assert 'HTTP 503' in str(e.value)
        # 產物一個位元組都沒動
        assert reg_path.read_bytes() == before
        # 也沒有留下發布紀錄
        assert permit_registry.version(str(reg_path)) is None

    def test_the_previous_alerts_survive(self, monkeypatch, reg_path):
        """這題真正的傷害：上一輪的告警被改寫成「沒有告警」。"""
        with pytest.raises(mp.SourceIncomplete):
            _build(monkeypatch, reg_path, alerts=({}, 'HTTP 503'))
        kept = json.loads(reg_path.read_text(encoding='utf-8'))
        assert kept['114建字第0001號']['live_alerts']['danger'][0]['detail'] \
            == '傾斜 0.004'

    def test_an_incomplete_project_fetch_also_stops_the_round(self, monkeypatch,
                                                              reg_path):
        with pytest.raises(mp.SourceIncomplete) as e:
            _build(monkeypatch, reg_path,
                   projects=([], 'HTTP 500（停在第 2 頁）'))
        assert '來源 4' in str(e.value)

    def test_an_incomplete_reports_fetch_also_stops_the_round(self, monkeypatch,
                                                              reg_path):
        with pytest.raises(mp.SourceIncomplete) as e:
            _build(monkeypatch, reg_path, reports=({}, '401 重試超過上限'))
        assert '來源 5' in str(e.value)

    def test_every_incomplete_source_is_named(self, monkeypatch, reg_path):
        with pytest.raises(mp.SourceIncomplete) as e:
            _build(monkeypatch, reg_path, projects=([], 'HTTP 500'),
                   reports=({}, 'HTTP 502'), alerts=({}, 'HTTP 503'))
        msg = str(e.value)
        assert '來源 4' in msg and '來源 5' in msg and '來源 6' in msg

    def test_the_reverse_control_all_complete_publishes(self, monkeypatch,
                                                        reg_path):
        """反向對照：三個來源都完整時照樣發布，而且發布收據會前進。"""
        before = reg_path.read_bytes()
        _build(monkeypatch, reg_path, alerts=({}, None))
        assert reg_path.read_bytes() != before          # 真的重寫了
        assert isinstance(permit_registry.version(str(reg_path)), str)

    def test_a_complete_but_empty_alert_fetch_does_clear_the_field(
            self, monkeypatch, reg_path):
        """反面：真的「這次沒有任何告警」時，欄位就該被清掉。

        這是 `(資料, 問題)` 兩個值一起傳的意義——空字典本身不是問題，
        「空字典而且沒取到」才是。
        """
        _build(monkeypatch, reg_path, alerts=({}, None))
        after = json.loads(reg_path.read_text(encoding='utf-8'))
        assert 'live_alerts' not in after['114建字第0001號']


class TestTheStepSpeaksUp:
    """失敗要走到四個出口，不是只有例外訊息。"""

    def test_the_result_names_the_source_and_does_not_claim_publication(
            self, monkeypatch, reg_path, tmp_path, capsys):
        import geobingan_sync.city_config as cc
        import health_check
        from geobingan_sync.sync_status import format_match_line
        monkeypatch.setattr(cc, 'get_cities_for_cli',
                            lambda arg: [{'id': 'taipei'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))

        # 不替換 `build_registry`：裝好來源替身之後跑**真正的** main()，
        # 讓例外真的從 build_registry 內部的那道關卡拋出來。
        _stub_sources(monkeypatch, reg_path, alerts=({}, 'HTTP 503'))

        assert mp.main([]) == 1
        result = step_results.read_carryover(step_results.MATCH,
                                            base=str(tmp_path))
        # 出口 1：結果檔
        assert result['ok'] is False
        assert result['republished'] is False
        assert '來源 6' in result['reason']
        assert result['consecutive_failures'] == 1
        # 出口 2：執行摘要
        assert format_match_line(result).startswith('比對: ❌ 未更新（SourceIncomplete')
        # 出口 4：健檢（單輪仍綠，第二輪才轉 ⚠️，同 Q-226 的門檻）
        assert health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))[0] == 'ok'
        assert mp.main([]) == 1
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '連續 2 輪' in msg
