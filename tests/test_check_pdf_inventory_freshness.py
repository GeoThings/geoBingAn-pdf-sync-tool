"""「清單沒更新」這件事本身要有燈，不可以只從另一個出口冒出來。

2026-10-02 到 2026-12-14，`state/pdf_inventory.json` 凍結了 74 天，而健檢 13 項
沒有任何一項會說這件事。它唯一的出口是月度趨勢那則
「2026-11 監測報告下滑 100%（0 份）」——一個看起來像真訊號的假警報，
晨報還照它誤列過兩次待辦（slayer 2026-12-13，ClickUp z956jf7zrd）。

判準刻意是**相對的**（清單的 last_scan vs 同步的 last_run），不是絕對天數：
  * 只看絕對天數 → 過年連假整週沒跑是正常的，卻會誤報；
  * 而「同步天天在跑、清單天天不動」這種真故障，要等兩週才亮。
要抓的形狀就是後者，那正是這次的樣子。
"""
import json
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import health_check

NOW = datetime(2026, 12, 14, 8, 13)


def _inv(tmp_path, last_scan, count=2, name='pdf_inventory.json'):
    p = tmp_path / name
    p.write_text(json.dumps({
        'last_scan': last_scan,
        'pdfs': [{'id': f'p{i}', 'name': f'110建字第0001號-2026-11-{i + 1:02d}.pdf',
                  'folder_name': '110建字第0001號'} for i in range(count)],
    }), encoding='utf-8')
    return str(p)


def _sync(tmp_path, last_run, name='sync_status.json'):
    p = tmp_path / name
    p.write_text(json.dumps({'last_run': last_run}), encoding='utf-8')
    return str(p)


class TestTheRealDefect:

    def test_the_2026_12_14_state_is_an_error(self, tmp_path):
        """正式環境當天的實際數字：清單 10/01 12:09、同步跑到 12/11。"""
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-10-01T12:09:00', count=39551),
            sync_path=_sync(tmp_path, '2026-12-11T10:00:05'),
            now=NOW)
        assert level == 'error'
        assert '2026-10-01' in msg and '2026-12-11' in msg
        assert '未取得 ≠ 0' in msg, '要講清楚這是量不到，不是真的 0'

    def test_it_names_how_far_behind(self, tmp_path):
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-10-01T12:09:00'),
            sync_path=_sync(tmp_path, '2026-12-11T10:00:05'), now=NOW)
        assert '71 天' in msg, f'要報落後幾天，實際訊息：{msg}'


class TestNormalOperation:

    def test_a_scan_from_the_last_round_is_ok(self, tmp_path):
        """健檢 08:00 比同步 10:00 早，所以正常情況看到的是上一輪的掃描。"""
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-11T10:02:00'),
            sync_path=_sync(tmp_path, '2026-12-11T10:00:05'), now=NOW)
        assert level == 'ok', msg
        assert '2 筆' in msg

    def test_a_long_weekend_does_not_fire(self, tmp_path):
        """連假整週沒跑：清單舊，但同步也一樣舊——這不是清單的問題。"""
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-04T10:02:00'),
            sync_path=_sync(tmp_path, '2026-12-04T10:00:05'), now=NOW)
        assert level == 'ok', msg

    def test_the_boundary_is_three_days(self, tmp_path):
        """週一早上看到的是上週五那次掃描（約 2.9 天），不可以亮。"""
        just_inside = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-11T10:02:00', name='a.json'),
            sync_path=_sync(tmp_path, '2026-12-14T10:00:05', name='sa.json'), now=NOW)
        assert just_inside[0] == 'ok', just_inside[1]

        just_outside = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-12-10T10:02:00', name='b.json'),
            sync_path=_sync(tmp_path, '2026-12-14T10:00:05', name='sb.json'), now=NOW)
        assert just_outside[0] == 'error', just_outside[1]


class TestMissingAndUnreadable:

    def test_a_missing_list_is_an_error_that_says_what_to_run(self, tmp_path):
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=str(tmp_path / 'nope.json'),
            sync_path=_sync(tmp_path, '2026-12-11T10:00:05'), now=NOW)
        assert level == 'error'
        assert 'refresh_pdf_inventory' in msg, '要講怎麼動手'

    def test_a_corrupt_list_is_an_error_not_a_green_light(self, tmp_path):
        p = tmp_path / 'bad.json'
        p.write_text('{ not json', encoding='utf-8')
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=str(p), sync_path=_sync(tmp_path, '2026-12-11T10:00:05'), now=NOW)
        assert level == 'error' and '讀取失敗' in msg

    def test_an_unreadable_sync_status_falls_back_to_the_absolute_window(self, tmp_path):
        """同步狀態讀不到是「同步狀態」那一項的事，這裡不可以因此變綠。"""
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-10-01T12:09:00'),
            sync_path=str(tmp_path / 'missing.json'), now=NOW)
        assert level == 'warning' and '74 天' in msg

    def test_a_stale_list_with_a_stale_sync_is_only_a_warning(self, tmp_path):
        """兩個都停了：主因是同步，不要兩盞燈講同一件事。"""
        level, msg = health_check.check_pdf_inventory_freshness(
            inventory_path=_inv(tmp_path, '2026-10-01T12:09:00'),
            sync_path=_sync(tmp_path, '2026-10-01T10:00:05'), now=NOW)
        assert level == 'warning'
        assert '同步狀態' in msg, '要把人指去真正的那一項'


def test_it_is_registered_in_the_default_checks():
    names = [n for n, _ in health_check.DEFAULT_CHECKS]
    assert '雲端硬碟清單' in names
    fn = dict(health_check.DEFAULT_CHECKS)['雲端硬碟清單']
    assert fn is health_check.check_pdf_inventory_freshness


class TestTheContentMustBeUsable:
    """🔴 2026-12-14 外部審查抓到，而且抓在這支檢查自己要擋的那條教訓上。

    原本寫 `len(inv.get('pdfs') or [])`，於是：
      * 缺 `pdfs` 或 `pdfs: null` → 「0 筆」＋**綠燈**
      * `pdfs: "invalid"`        → 「7 筆」＋**綠燈**（數的是字串長度）
    而月度趨勢那一端拿不到 list 就直接 return——「沒有分析，健檢卻正常」。
    檔案在、時間新鮮，不等於內容可用。**未取得 ≠ 0。**
    """

    def _fresh(self, tmp_path, payload, name):
        p = tmp_path / name
        p.write_text(json.dumps(payload), encoding='utf-8')
        s = tmp_path / ('sync_' + name)
        s.write_text(json.dumps({'last_run': '2026-12-14T07:00:00'}), encoding='utf-8')
        return health_check.check_pdf_inventory_freshness(
            inventory_path=str(p), sync_path=str(s), now=NOW)

    def test_a_missing_pdfs_key_is_not_zero(self, tmp_path):
        level, msg = self._fresh(tmp_path, {'last_scan': '2026-12-14T06:00:00'}, 'a.json')
        assert level == 'error' and '未取得 ≠ 0' in msg

    def test_a_null_pdfs_value_is_not_zero(self, tmp_path):
        level, msg = self._fresh(
            tmp_path, {'last_scan': '2026-12-14T06:00:00', 'pdfs': None}, 'b.json')
        assert level == 'error' and 'NoneType' in msg

    def test_a_string_is_not_counted_by_its_length(self, tmp_path):
        """`pdfs: "invalid"` 原本會報「7 筆」——那是字串長度，不是報告數。"""
        level, msg = self._fresh(
            tmp_path, {'last_scan': '2026-12-14T06:00:00', 'pdfs': 'invalid'}, 'c.json')
        assert level == 'error'
        assert '7 筆' not in msg and 'str' in msg

    def test_an_empty_list_is_not_a_green_light(self, tmp_path):
        """雲端硬碟不會真的一份報告都沒有：0 筆是沒量到。"""
        level, msg = self._fresh(
            tmp_path, {'last_scan': '2026-12-14T06:00:00', 'pdfs': []}, 'd.json')
        assert level == 'error' and '未取得 ≠ 0' in msg

    def test_a_null_name_with_a_good_folder_is_still_refused(self, tmp_path):
        """隔離 name 那一道：folder_name 是好的，只有 name 是 None。

        注入④ 當場抓到我的測試漏洞——原本那支的紀錄同時缺 folder_name，
        所以是被另一道擋下的，name 這一道其實沒被驗過。
        """
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': None, 'folder_name': '110建字第0001號'}]},
            'n1.json')
        assert level == 'error' and 'name' in msg and 'NoneType' in msg

    def test_a_null_folder_name_with_a_good_name_is_still_refused(self, tmp_path):
        """隔離 folder_name 那一道（注入⑤ 的對應）。"""
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': 'a-2026-11-01.pdf', 'folder_name': None}]},
            'n2.json')
        assert level == 'error' and 'folder_name' in msg

    def test_an_empty_name_is_refused(self, tmp_path):
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': '', 'folder_name': '110建字第0001號'}]},
            'n3.json')
        assert level == 'error' and '空字串' in msg

    def test_a_real_list_still_passes(self, tmp_path):
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': 'a-2026-11-01.pdf', 'folder_name': '110建字第0001號'},
                      {'name': 'b-2026-11-02.pdf', 'folder_name': '110建字第0001號'}]},
            'e.json')
        assert level == 'ok' and '2 筆' in msg


    def test_a_list_valued_drive_id_is_refused(self, tmp_path):
        """消費端拿 `(drive_id, folder_name)` 當 dict 鍵——list 不可雜湊，會 TypeError。"""
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': 'a.pdf', 'folder_name': '110建字第0001號', 'drive_id': []}]},
            't1.json')
        assert level == 'error' and 'drive_id' in msg

    def test_a_numeric_modified_time_is_refused(self, tmp_path):
        """候選分析取 `modified[:10]`——數字不能切片。"""
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': 'a.pdf', 'folder_name': '110建字第0001號',
                       'modifiedTime': 1}]},
            't2.json')
        assert level == 'error' and 'modifiedTime' in msg

    def test_those_fields_may_be_absent(self, tmp_path):
        """單一硬碟的紀錄沒有 drive_id，正式那兩份清單也沒有——不可以因此誤傷。"""
        level, msg = self._fresh(
            tmp_path,
            {'last_scan': '2026-12-14T06:00:00',
             'pdfs': [{'name': 'a-2026-11-01.pdf', 'folder_name': '110建字第0001號'}]},
            't3.json')
        assert level == 'ok', msg

    def test_the_consumers_really_crash_on_those_types(self):
        """釘住「為什麼這兩個要驗」：不是潔癖，是真的會炸。"""
        from geobingan_sync.analyze_decline import find_decline_candidates
        with pytest.raises(TypeError):
            find_decline_candidates(
                [{'name': 'a-2026-08-01.pdf', 'folder_name': '110建字第0001號',
                  'drive_id': []}], 2026, 11)
        with pytest.raises(TypeError):
            find_decline_candidates(
                [{'name': 'a-2026-08-01.pdf', 'folder_name': '110建字第0001號',
                  'modifiedTime': 1}], 2026, 11)


class TestTheElementsMustBeUsableToo:
    """🔴 2026-12-14 第二輪外部審查：結構驗證原本停在最外層。

    `pdfs: [null]` 會讓健檢回「ok、1 筆」，而同一份內容送進分月函式立刻
    `AttributeError: 'NoneType' object has no attribute 'get'`。
    **趨勢根本跑不起來，健檢卻說一切正常。**
    """

    def _fresh(self, tmp_path, pdfs, name):
        p = tmp_path / name
        p.write_text(json.dumps({'last_scan': '2026-12-14T06:00:00', 'pdfs': pdfs}),
                     encoding='utf-8')
        s = tmp_path / ('sync_' + name)
        s.write_text(json.dumps({'last_run': '2026-12-14T07:00:00'}), encoding='utf-8')
        return health_check.check_pdf_inventory_freshness(
            inventory_path=str(p), sync_path=str(s), now=NOW)

    def test_a_null_element_is_not_one_record(self, tmp_path):
        level, msg = self._fresh(tmp_path, [None], 'a.json')
        assert level == 'error'
        assert '1 筆' not in msg and 'NoneType' in msg

    def test_a_string_element_is_not_a_record(self, tmp_path):
        level, msg = self._fresh(
            tmp_path,
            [{'name': 'ok.pdf', 'folder_name': '110建字第0001號'}, 'bad'],
            'b.json')
        assert level == 'error' and '第 1 筆' in msg

    def test_the_analysers_would_really_crash_on_it(self):
        """釘住「為什麼這要算 error」：分析端是真的會炸，不是潔癖。"""
        from geobingan_sync.steps.weekly_snapshot import _bin_pdfs_by_report_month
        with pytest.raises(AttributeError):
            _bin_pdfs_by_report_month([None])

    def test_the_readers_refuse_instead_of_feeding_junk_forward(self, tmp_path,
                                                               monkeypatch, capsys):
        """讀取端回空／None，不要靜靜濾掉壞的那幾筆（那會變成假的下滑）。"""
        from geobingan_sync.steps import weekly_snapshot
        from geobingan_sync import analyze_decline
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text(json.dumps({
            'last_scan': '2026-12-14T06:00:00',
            'pdfs': [{'name': 'a.pdf', 'folder_name': '110建字第0001號'}, None],
        }), encoding='utf-8')

        monkeypatch.setattr(weekly_snapshot, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(weekly_snapshot, 'DRIVE_CACHE_FILE', str(tmp_path / 'none.json'))
        assert weekly_snapshot._load_pdf_inventory() == []

        monkeypatch.setattr(analyze_decline, 'PDF_INVENTORY_FILE', inv)
        monkeypatch.setattr(analyze_decline, 'DRIVE_CACHE_FILE', tmp_path / 'none.json')
        assert analyze_decline.load_pdfs() is None
        assert '不可用' in capsys.readouterr().out

    def test_the_rule_lives_in_one_place(self):
        """三個讀取端共用同一份判準，不各寫一套。"""
        from geobingan_sync.drive_inventory import inventory_problem
        assert inventory_problem(
            {'pdfs': [{'name': 'a.pdf', 'folder_name': '110建字第0001號'}]}) == ''
        assert 'NoneType' in inventory_problem({'pdfs': [None]})
        assert inventory_problem({'pdfs': []})
        assert inventory_problem({'pdfs': 'nope'})
        assert inventory_problem([])


class TestTheLegacyFallbackIsValidatedToo:
    """🔴 2026-12-14 第三輪外部審查抓到的既有旁路。

    inventory 壞掉、而 legacy 檔還在但已經沒有 `cache`（`upload_pdfs.load_state()`
    在 inventory 建立後就會把它移除）時，兩個讀取端原本都回 `[]`，於是衰退 CLI
    把「讀不到資料源」印成「無符合條件的候選」。**讀不到不是一個分析結論。**
    """

    def _broken(self, tmp_path, legacy_payload):
        inv = tmp_path / 'pdf_inventory.json'
        inv.write_text('{ not json', encoding='utf-8')
        legacy = tmp_path / 'uploaded.json'
        legacy.write_text(json.dumps(legacy_payload), encoding='utf-8')
        return inv, legacy

    def test_analyze_decline_returns_none_not_an_empty_conclusion(self, tmp_path,
                                                                  monkeypatch, capsys):
        from geobingan_sync import analyze_decline
        inv, legacy = self._broken(tmp_path, {'uploaded_files': []})
        monkeypatch.setattr(analyze_decline, 'PDF_INVENTORY_FILE', inv)
        monkeypatch.setattr(analyze_decline, 'DRIVE_CACHE_FILE', legacy)
        assert analyze_decline.load_pdfs() is None, \
            '回 [] 會讓 CLI 印出「無符合條件的候選」——那是把讀不到當成結論'
        assert '不可用' in capsys.readouterr().out

    def test_the_trend_reader_refuses_too(self, tmp_path, monkeypatch, capsys):
        from geobingan_sync.steps import weekly_snapshot
        inv, legacy = self._broken(tmp_path, {'uploaded_files': []})
        monkeypatch.setattr(weekly_snapshot, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(weekly_snapshot, 'DRIVE_CACHE_FILE', str(legacy))
        assert weekly_snapshot._load_pdf_inventory() == []
        assert '不可用' in capsys.readouterr().out

    def test_a_good_legacy_cache_still_works(self, tmp_path, monkeypatch):
        """升級後第一次 weekly sync 之前，legacy 仍是唯一資料源——不可以一併擋掉。"""
        from geobingan_sync import analyze_decline
        from geobingan_sync.steps import weekly_snapshot
        good = [{'name': 'a-2026-11-01.pdf', 'folder_name': '110建字第0001號'}]
        inv, legacy = self._broken(tmp_path, {'cache': {'pdfs': good}})
        monkeypatch.setattr(analyze_decline, 'PDF_INVENTORY_FILE', inv)
        monkeypatch.setattr(analyze_decline, 'DRIVE_CACHE_FILE', legacy)
        assert analyze_decline.load_pdfs() == good
        monkeypatch.setattr(weekly_snapshot, 'PDF_INVENTORY_FILE', str(inv))
        monkeypatch.setattr(weekly_snapshot, 'DRIVE_CACHE_FILE', str(legacy))
        assert weekly_snapshot._load_pdf_inventory() == good

    def test_a_legacy_cache_with_broken_records_is_refused(self, tmp_path, monkeypatch):
        from geobingan_sync import analyze_decline
        inv, legacy = self._broken(tmp_path, {'cache': {'pdfs': [{'name': None}]}})
        monkeypatch.setattr(analyze_decline, 'PDF_INVENTORY_FILE', inv)
        monkeypatch.setattr(analyze_decline, 'DRIVE_CACHE_FILE', legacy)
        assert analyze_decline.load_pdfs() is None

    def test_the_parser_really_crashes_on_a_null_name(self):
        """釘住「為什麼 name=None 要算 error」：parser 是真的會炸。"""
        from geobingan_sync.steps.weekly_snapshot import _bin_pdfs_by_report_month
        with pytest.raises(AttributeError):
            _bin_pdfs_by_report_month([{'name': None, 'folder_name': 'x'}])

    def test_a_malformed_legacy_file_does_not_crash(self, tmp_path, monkeypatch):
        """legacy 檔是 `[]`／`null`／`{"cache": [1]}` 時，驗證前就 .get() 會炸（minor）。"""
        from geobingan_sync import analyze_decline
        from geobingan_sync.steps import weekly_snapshot
        for shape in ([], None, {'cache': [1]}, {'cache': 'nope'}):
            inv, legacy = self._broken(tmp_path, shape)
            monkeypatch.setattr(analyze_decline, 'PDF_INVENTORY_FILE', inv)
            monkeypatch.setattr(analyze_decline, 'DRIVE_CACHE_FILE', legacy)
            assert analyze_decline.load_pdfs() is None, shape
            monkeypatch.setattr(weekly_snapshot, 'PDF_INVENTORY_FILE', str(inv))
            monkeypatch.setattr(weekly_snapshot, 'DRIVE_CACHE_FILE', str(legacy))
            assert weekly_snapshot._load_pdf_inventory() == [], shape
