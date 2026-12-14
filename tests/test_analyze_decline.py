"""Tests for analyze_decline pure helpers (PR #40)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from geobingan_sync.analyze_decline import _is_real_site, _months_back, find_decline_candidates


class TestMonthsBack:
    def test_within_year(self):
        assert _months_back(2026, 5, 1) == (2026, 4)

    def test_cross_year(self):
        assert _months_back(2026, 1, 3) == (2025, 10)

    def test_zero_no_op(self):
        assert _months_back(2026, 5, 0) == (2026, 5)


class TestIsRealSite:
    """過濾時間分類資料夾（115年1月、2026年03月、11502 等）。"""

    def test_real_site_keywords(self):
        assert _is_real_site('112建字第0126號揚昇君悅觀測報告')
        assert _is_real_site('建號112-0289基地觀測系統數據')
        assert _is_real_site('松智路新建工程')

    def test_time_organization_folder_rejected(self):
        assert not _is_real_site('115年1月')
        assert not _is_real_site('2026年03月')
        assert not _is_real_site('11502')
        assert not _is_real_site('115.01')
        assert not _is_real_site('115年')

    def test_empty(self):
        assert not _is_real_site('')


class TestFindDeclineCandidates:
    def _make_pdf(self, folder, name, modified='2026-03-15T00:00:00.000Z', folder_id='fid'):
        return {'folder_name': folder, 'name': name, 'modifiedTime': modified, 'folder_id': folder_id}

    def test_candidate_qualifies_when_prior_active_target_zero(self):
        # 構造：site A 在 2026-01/02/03 各 3 份，2026-04 = 0
        pdfs = []
        for day in [5, 10, 15]:
            pdfs.append(self._make_pdf('112建字第0001號A工程', f'A_115010{day}.pdf'))
            pdfs.append(self._make_pdf('112建字第0001號A工程', f'A_115020{day}.pdf'))
            pdfs.append(self._make_pdf('112建字第0001號A工程', f'A_115030{day}.pdf'))

        result = find_decline_candidates(pdfs, 2026, 4, top=10)
        assert len(result) == 1
        assert result[0]['folder'] == '112建字第0001號A工程'
        assert result[0]['prior_total'] == 9

    def test_time_folder_excluded(self):
        # 構造：時間分類資料夾「2026年03月」即使滿足數量條件也不該入選
        pdfs = []
        for d in ['1150301', '1150305', '1150310']:
            pdfs.append(self._make_pdf('2026年03月', f'X_{d}.pdf'))
            pdfs.append(self._make_pdf('2026年02月', f'X_{d.replace("03", "02")}.pdf'))
            pdfs.append(self._make_pdf('2026年01月', f'X_{d.replace("03", "01")}.pdf'))
        result = find_decline_candidates(pdfs, 2026, 4, top=10)
        assert result == []

    def test_target_with_recent_activity_excluded(self):
        # 4 月有報告 → 不算「歸零」
        pdfs = []
        for d in ['1150105', '1150205', '1150305', '1150405']:
            pdfs.append(self._make_pdf('112建字第0002號B工程', f'B_{d}.pdf'))
        result = find_decline_candidates(pdfs, 2026, 4, top=10, min_prior_per_month=1)
        assert result == []

    def test_top_limits_results(self):
        pdfs = []
        for i in range(10):
            for d in ['1150105', '1150115', '1150205', '1150215', '1150305', '1150315']:
                pdfs.append(self._make_pdf(f'112建字第000{i}號工程site{i}', f'f_{d}.pdf', folder_id=f'fid{i}'))
        result = find_decline_candidates(pdfs, 2026, 4, top=3)
        assert len(result) == 3


class TestTwoCitiesWithTheSamePermitNumberDoNotMerge:
    """🔴 2026-12-14 第二輪外部審查重現的情境。

    建照號碼只在一個城市內唯一。分組鍵若只有 `folder_name`，兩個城市有同名
    資料夾時會把月份計數加總、`folder_id` 被後一筆覆蓋，於是 **B 地的報告會蓋掉
    A 地的停報**——調查對象與數字一起失真，比不分析更糟。
    """

    SITE = '110建字第0001號某某新建工程觀測報告'

    def _reports(self, drive_id, months, day='15'):
        return [{'name': f'{self.SITE}-2026-{m:02d}-{day}.pdf',
                 'folder_name': self.SITE,
                 'folder_id': f'folder-of-{drive_id}',
                 'drive_id': drive_id,
                 'modifiedTime': f'2026-{m:02d}-{day}T00:00:00Z'}
                for m in months for _ in range(2)]

    def test_a_stopped_site_is_a_candidate_on_its_own(self):
        pdfs = self._reports('taipei', [8, 9, 10])      # 11 月歸零
        got = find_decline_candidates(pdfs, 2026, 11, top=5)
        assert [c['folder'] for c in got] == [self.SITE]

    def test_another_city_with_the_same_name_does_not_hide_it(self):
        """加進 B 地同名工地的一份 11 月報告，A 地的停報不可以消失。"""
        pdfs = self._reports('taipei', [8, 9, 10])
        pdfs += [{'name': f'{self.SITE}-2026-11-20.pdf',
                  'folder_name': self.SITE,
                  'folder_id': 'folder-of-other',
                  'drive_id': 'other-city',
                  'modifiedTime': '2026-11-20T00:00:00Z'}]
        got = find_decline_candidates(pdfs, 2026, 11, top=5)
        folders = [c['folder'] for c in got]
        assert self.SITE in folders, 'B 地的報告把 A 地的停報蓋掉了'
        taipei = [c for c in got if c.get('drive_id') == 'taipei']
        assert len(taipei) == 1, f'台北那筆要獨立存在，實際候選：{got}'

    def test_the_folder_link_points_at_the_right_city(self):
        pdfs = self._reports('taipei', [8, 9, 10])
        pdfs += [{'name': f'{self.SITE}-2026-11-20.pdf', 'folder_name': self.SITE,
                  'folder_id': 'folder-of-other', 'drive_id': 'other-city',
                  'modifiedTime': '2026-11-20T00:00:00Z'}]
        taipei = [c for c in find_decline_candidates(pdfs, 2026, 11, top=5)
                  if c.get('drive_id') == 'taipei'][0]
        assert taipei['folder_id'] == 'folder-of-taipei', \
            '連結指到別的城市去了（folder_id 被後一筆覆蓋）'

    def test_a_single_city_inventory_still_works_without_drive_id(self):
        """單一城市的清單沒有 drive_id 欄位，行為不可以改變。"""
        pdfs = [{'name': f'{self.SITE}-2026-{m:02d}-15.pdf', 'folder_name': self.SITE,
                 'folder_id': 'f1', 'modifiedTime': f'2026-{m:02d}-15T00:00:00Z'}
                for m in (8, 9, 10) for _ in range(2)]
        got = find_decline_candidates(pdfs, 2026, 11, top=5)
        assert [c['folder'] for c in got] == [self.SITE]
        assert got[0]['drive_id'] == ''
