"""步驟 2.5 失敗時不可以無聲降級（Q-226）。

2026-12-31 10:00 那輪實際發生的事：`riskmap.today` 兩次 ReadTimeout →
`build_registry()` 拋例外 → `run_weekly_sync.sh:378–380` 印一行
「⚠️ 名稱比對失敗，使用現有 registry 繼續」就往下走。然後**到此為止**——

  * `state/permit_registry.json` 停在 2026-12-29 10:14，整整少一輪；
  * 執行摘要只印「狀態: ✅ 成功」，沒有任何欄位講得出 2.5 的成敗；
  * `sync_status.json` 那筆 history 的 `errors` 是 `None`；
  * `health_check.py` 全檔 grep「registry」**零命中**，健檢永遠不會提它；
  * 快照趨勢還印「名稱覆蓋：→ 不變」——那個「不變」是**資料沒更新**造成的，
    不是現實沒變。讀的人會當成一切正常，比不印還糟。

降級設計沒有錯（2.5 掛掉不該拖垮整輪），錯的是降級之後**四個出口一起失聲**。
所以這支測的是：產生端有沒有把成敗寫下來、健檢亮不亮、摘要講不講得出來，以及
趨勢那兩行在資料沒更新時**不准說「不變」**。最後一項是本題核心，沒有它等於沒修。
"""
import json
import os
import pathlib
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import health_check
from geobingan_sync import permit_registry, step_results, step_round
from geobingan_sync.sync_status import format_match_line

#: 時鐘一律凍結：判燈不可以取決於今天幾號（feedback_tests_freeze_clock）。
NOW = datetime(2026, 12, 31, 10, 16)

#: registry 的「版本」＝ 全部 entry 裡最新的 `updated_at`。計數要跟這個值綁在
#: 一起，對不上就代表中間 registry 又被成功重建過、連續已經斷了。
V1 = '2026-12-29T10:14:18.604781'
V2 = '2026-12-31T10:12:00.000000'


def _registry(stamp, permits=3, named=2):
    """一份長得像正式 registry 的資料：扁平 dict、每筆帶 `updated_at`。"""
    out = {}
    for i in range(permits):
        out[f'11{i}建字第000{i}號'] = {
            'name': f'測試建案{i}' if i < named else '',
            'updated_at': stamp,
            'source_url': 'https://example.invalid/x',
        }
    return out


@pytest.fixture(autouse=True)
def _no_real_registry(monkeypatch, tmp_path_factory):
    """這一檔不得讀到正式／worktree 的 `state/permit_registry.json`。

    產生端與健檢都會讀它當版本，不擋的話測試結果會取決於本機今天有沒有跑過
    步驟 2.5（同 `test_inventory_step_result` 那支 `_no_real_inventory_file`）。
    **兩個常數都要改**：`match_permits.REGISTRY_FILE` 是匯入時抓下來的字串快照，
    只改 `permit_registry` 那一個的話 `build_registry()` 還是會寫到正式路徑。
    """
    fake = tmp_path_factory.mktemp('noreg') / 'permit_registry.json'  # 刻意不建立
    monkeypatch.setattr(permit_registry, 'REGISTRY_FILE', str(fake))
    from geobingan_sync.steps import match_permits
    monkeypatch.setattr(match_permits, 'REGISTRY_FILE', str(fake))


@pytest.fixture
def reg_path(monkeypatch, tmp_path):
    """可寫的 registry 路徑，並讓兩個常數都指過去。"""
    p = tmp_path / 'permit_registry.json'
    monkeypatch.setattr(permit_registry, 'REGISTRY_FILE', str(p))
    from geobingan_sync.steps import match_permits
    monkeypatch.setattr(match_permits, 'REGISTRY_FILE', str(p))
    return p


def _ver(path):
    """問 production 要目前的版本（發布收據的身分）。

    測試裡**不抄第二份判準**——抄了就會各自漂開，而漂開的那天測試還是綠的。
    """
    return permit_registry.version(str(path))


def _publish(reg_path, stamp=V1, now=None, **kw):
    """發布一次，**和正式流程同一個順序**：原子寫 registry，然後寫收據。

    替身要有真副作用。只把 registry 寫出來、不寫收據的替身，等於在測試裡製造
    一個正式流程不會出現的狀態（registry 動了、收據沒動），而那正是新判準用來
    分辨「有沒有重新發布」的依據。
    """
    data = _registry(stamp, **kw)
    reg_path.write_text(json.dumps(data), encoding='utf-8')
    permit_registry.write_receipt(
        registry_path=str(reg_path), permits=len(data),
        now=now or datetime.fromisoformat(stamp), run='測試')
    return permit_registry.version(str(reg_path))


def _write_result(base, **fields):
    """直接擺一份結果檔（模擬上一輪留下的帳）。"""
    payload = {'ok': False, 'pending': False, 'consecutive_failures': 0,
               'registry_version': V1, 'version_known': True, 'pid': None,
               'reason': None, 'permits': None, 'named': None,
               'republished': False}
    payload.update(fields)
    pathlib.Path(base).mkdir(parents=True, exist_ok=True)
    path = pathlib.Path(step_results.path_for(step_results.MATCH, str(base)))
    path.write_text(json.dumps(dict(payload, generated_at=NOW.isoformat())),
                    encoding='utf-8')
    return path


class TestTheRegistryVersion:
    """版本＝**發布收據**的身分。三態必須分得開，否則一次讀檔失敗就洗掉計數。

    這是第三版錨點。前兩版都是從 registry 的內容反推的，都被外部審查打掉：
    `max(updated_at)` 會被一筆未來的戳記釘死；「排除未來戳記」讓版本變成時間的
    函數（等著等著就自己「發布」了）；內容指紋則是拿「內容相同」當「沒發布過」
    ——一次什麼都沒走訪到的成功重建會被當成沒發布，而別的工具改到 registry 又會
    被當成發布過。收據由發布的人自己寫，記的就是發布這件事本身。
    """

    def test_no_receipt_is_a_confirmed_absence(self, reg_path):
        """還沒有任何發布紀錄。不是「問不出來」——新機器就是長這樣。"""
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        assert permit_registry.version(str(reg_path)) is None

    def test_a_broken_receipt_is_unknown_not_absent(self, reg_path):
        _publish(reg_path, V1)
        pathlib.Path(permit_registry.receipt_path(str(reg_path))).write_text(
            '{"seq": ', encoding='utf-8')
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

    def test_a_receipt_with_unusable_fields_is_unknown(self, reg_path):
        _publish(reg_path, V1)
        pathlib.Path(permit_registry.receipt_path(str(reg_path))).write_text(
            json.dumps({'seq': '一', 'published_at': V1}), encoding='utf-8')
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

    def test_every_publication_advances_the_version(self, reg_path):
        first = _publish(reg_path, V1)
        second = _publish(reg_path, V2)
        assert isinstance(first, str) and first != second

    def test_republishing_identical_content_still_advances(self, reg_path):
        """🔴 第三輪外部審查的第 2 項的正面：**真的發布過就算發布過。**

        一次什麼都沒走訪到的成功重建（來源全空）內容不會變。內容指紋會把它當成
        「沒發布」，於是帳本維持連續失敗、快照卻說這輪是新的，兩個出口打架。
        收據記的是發布這件事，所以內容一樣也看得出來發布過。
        """
        first = _publish(reg_path, V1)
        second = _publish(reg_path, V1)          # 一模一樣的內容
        assert first != second

    def test_editing_the_registry_without_publishing_is_not_a_publication(
            self, reg_path):
        """🔴 第三輪第 2 項的反面＋第四輪第 3 項：**別人改到 registry 不算發布。**

        `tools/cleanup_stale_folders.py --apply` 之類的工具會改到 registry。
        內容指紋會把那當成「步驟 2.5 發布過」而洗掉真的連續失敗。收據綁在它認證
        的那份 registry 上，所以這種情況回「問不出版本」——不是發布過，也不是
        沒發布過，是**證據和產物對不上**，判準在它恢復一致之前不作數。
        """
        _publish(reg_path, V1)
        reg_path.write_text(json.dumps(_registry(V2, permits=9)),
                            encoding='utf-8')     # 只改內容，沒有發布
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

    def test_a_receipt_without_a_binding_is_not_trusted(self, reg_path):
        """🔴 第五輪外部審查的第 2 項：**綁定不能是選配。**

        原本寫成「有 digest 才驗」，於是少了這個欄位（或空字串、null、非字串）的
        收據整個繞過檢查，拿到一個看起來有效的發布身分——正好是綁定要擋的那些
        情況。
        """
        _publish(reg_path, V1)
        rp = pathlib.Path(permit_registry.receipt_path(str(reg_path)))
        for bad in (None, '', 0, [], {'a': 1}):
            data = json.loads(rp.read_text(encoding='utf-8'))
            if bad is None:
                data.pop('registry_digest')
            else:
                data['registry_digest'] = bad
            rp.write_text(json.dumps(data), encoding='utf-8')
            assert permit_registry.version(str(reg_path)) \
                is step_round.UNKNOWN_VERSION, f'{bad!r} 竟然被採信'

    def test_an_unreadable_registry_cannot_certify_itself(self, reg_path):
        """registry 讀不出來時 digest() 回 None，不可以和收據上的值「對上」。"""
        _publish(reg_path, V1)
        reg_path.write_text('{ 壞掉', encoding='utf-8')
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

    def test_a_restored_registry_with_a_newer_receipt_is_not_trusted(
            self, reg_path):
        """🔴 第四輪外部審查的第 3 項：還原舊 registry、留著新收據。

        收據不看 registry 的話，舊資料會頂著一個當期的發布紀錄亮綠燈。
        """
        old_bytes = json.dumps(_registry(V1)).encode('utf-8')
        _publish(reg_path, V1)
        _publish(reg_path, V2)                    # 之後又發布過
        reg_path.write_bytes(old_bytes)           # 把舊的那份還原回去
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

    def test_the_version_does_not_change_merely_because_time_passes(
            self, reg_path, monkeypatch):
        """第二版的毛病：版本變成時間的函數，等到某個時刻過去就自己「發布」了。"""
        import geobingan_sync.permit_registry as m
        _publish(reg_path, V1)
        at_ten = permit_registry.version(str(reg_path))

        class _Later(datetime):
            @classmethod
            def now(cls, tz=None):
                return cls(2027, 6, 1, 0, 0)
        monkeypatch.setattr(m, 'datetime', _Later)
        assert permit_registry.version(str(reg_path)) == at_ten

    def test_the_version_does_not_come_from_the_file_mtime(self, reg_path):
        """改 mtime 不可以改變版本——別的程式碰同一個檔、校時、備份還原都會動它。"""
        before = _publish(reg_path, V1)
        os.utime(permit_registry.receipt_path(str(reg_path)), (0, 0))
        os.utime(str(reg_path), (0, 0))
        assert permit_registry.version(str(reg_path)) == before

    def test_a_deleted_receipt_restarts_without_faking_a_publication(
            self, reg_path):
        """收據被刪掉時 seq 從 1 重算——只會「版本沒前進」，不會假平安。

        重算後的版本如果剛好等於帳本記的那一版，走的是「自稱成功卻沒確認到新
        版本」那條：計數維持原值、不歸零。
        """
        first = _publish(reg_path, V1)
        os.remove(permit_registry.receipt_path(str(reg_path)))
        assert permit_registry.version(str(reg_path)) is None
        again = _publish(reg_path, V1)
        assert again == first                     # seq 重新從 1 算

    def test_the_displayed_publish_time_comes_from_the_receipt(self, reg_path):
        _publish(reg_path, V1)
        assert permit_registry.last_rebuilt(str(reg_path), now=NOW) == \
            datetime.fromisoformat(V1)

    def test_the_displayed_publish_time_survives_bad_input(self, reg_path):
        """🔴 第三輪外部審查的第 8 項：這個值只是裝飾，不可以反過來讓健檢爆掉。

        `now` 帶時區、或收據裡是個不合法／極端的時間字串，都只能讓它回 None
        （訊息裡不印日期），不能拋例外——外層的例外處理會把整盞燈變成 error。
        """
        _publish(reg_path, V1)
        rp = pathlib.Path(permit_registry.receipt_path(str(reg_path)))
        aware = datetime.fromisoformat('2026-12-31T10:00:00+08:00')
        assert permit_registry.last_rebuilt(str(reg_path), now=aware) is not None
        for bad in ('2026-12-31T09:99:99', '0001-01-01T00:00:00+23:59',
                    '', 'not-a-time'):
            rp.write_text(json.dumps({'seq': 1, 'published_at': bad}),
                          encoding='utf-8')
            assert permit_registry.last_rebuilt(str(reg_path), now=NOW) is None

    def test_a_future_publish_time_is_not_displayed(self, reg_path):
        _publish(reg_path, V1, now=datetime(2099, 1, 1))
        assert permit_registry.last_rebuilt(str(reg_path), now=NOW) is None
        # 但版本照樣有效：判燈不看時間大小，只看相不相等
        assert isinstance(permit_registry.version(str(reg_path)), str)


class TestTheStatsSayUnavailableNotZero:
    """**未取得 ≠ 0**：摺成 0 就是 `step_results` 檔頭那三個 grep 計數的翻版。"""

    def test_a_broken_file_gives_none_not_zero(self, reg_path):
        reg_path.write_text('{"a": ', encoding='utf-8')
        assert permit_registry.stats(str(reg_path)) == {'permits': None,
                                                        'named': None}

    def test_a_missing_file_gives_none_not_zero(self, tmp_path):
        assert permit_registry.stats(str(tmp_path / 'nope.json')) == {
            'permits': None, 'named': None}

    def test_a_real_registry_is_counted(self, reg_path):
        reg_path.write_text(json.dumps(_registry(V1, permits=5, named=3)),
                            encoding='utf-8')
        assert permit_registry.stats(str(reg_path)) == {'permits': 5, 'named': 3}


class TestTheLedgerIsSharedWithStepOneAndAHalf:
    """帳本只有一份——規則複製第二份就一定會漂開（這支就是為了擋那件事）。"""

    def test_both_steps_use_the_same_module(self):
        from geobingan_sync.steps import match_permits, refresh_pdf_inventory
        assert match_permits._LEDGER.__class__ is step_round.RoundLedger
        assert refresh_pdf_inventory._LEDGER.__class__ is step_round.RoundLedger
        assert match_permits._LEDGER is not refresh_pdf_inventory._LEDGER

    def test_the_producer_and_the_lamp_share_one_stats_reader(self):
        """🔴 第一輪外部審查的第 5 項：我加的別名被同名函式整個遮蔽掉了。

        `registry_stats = permit_registry.stats` 之後十幾行就是一個
        `def registry_stats(...)`，行為雖然一樣，但「產生端與健檢共用同一份判準」
        這句話是假的——commit 訊息和架構文件都這樣寫了。
        """
        from geobingan_sync.steps import match_permits
        assert match_permits.registry_stats is permit_registry.stats
        assert match_permits.registry_version is permit_registry.version

    def test_the_two_steps_write_to_different_files(self):
        assert step_results.path_for(step_results.MATCH) != \
            step_results.path_for(step_results.INVENTORY)
        assert step_results.path_for(step_results.MATCH).endswith(
            'step_result_match.json')

    def test_the_inventory_schema_field_names_did_not_change(self):
        """步驟 1.5 的結果檔**已經在正式環境裡**（2026-12-31 10:07 首次產生）。

        欄位改名等於新版讀不到舊帳，連續次數會在升級那一刻悄悄歸零。
        """
        from geobingan_sync.steps import refresh_pdf_inventory
        assert refresh_pdf_inventory._LEDGER.version_field == 'inventory_scan'
        assert refresh_pdf_inventory._LEDGER.known_field == 'scan_known'


class TestTheCounterCountsRounds:
    """連續輪數的加減規則（與步驟 1.5 同一套，這裡驗它在步驟 2.5 也成立）。"""

    def test_a_failure_adds_one(self, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=1,
                      registry_version=_publish(reg_path, V1))
        out = match_permits.record_result(False, reason='ReadTimeout',
                                         began_with=1, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2
        assert out['reason'] == 'ReadTimeout'
        assert out['ok'] is False

    def test_a_rebuild_zeroes_it(self, reg_path, tmp_path):
        """版本從 V1 變成 V2＝中間真的重建過＝連續斷掉。"""
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=2,
                      registry_version=_publish(reg_path, V1))
        _publish(reg_path, V2)                   # 這一輪真的重新發布過
        out = match_permits.record_result(True, began_with=2, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 0
        assert out['registry_version'] == _ver(reg_path)

    def test_a_self_claimed_success_without_a_new_version_keeps_the_count(
            self, reg_path, tmp_path):
        """🔴 第三輪審查那條：`ok=True` 不可以無條件歸零。

        版本沒動代表 registry 其實沒有被重建，這一輪不算成功也不算又失敗一輪。
        """
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=2,
                      registry_version=_publish(reg_path, V1))
        out = match_permits.record_result(True, began_with=2, base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2

    def test_an_unreadable_version_does_not_wipe_the_count(self, reg_path,
                                                          tmp_path):
        """🔴 第三輪審查那條的另一半：讀不到版本是「不知道」，不是「變了」。"""
        from geobingan_sync.steps import match_permits
        kept = _publish(reg_path, V1)
        pathlib.Path(permit_registry.receipt_path(str(reg_path))).write_text(
            '{"seq": ', encoding='utf-8')
        _write_result(tmp_path, consecutive_failures=2, registry_version=kept)
        out = match_permits.record_result(False, reason='boom', began_with=2,
                                         base=str(tmp_path),
                                         registry_path=str(reg_path))
        assert out['consecutive_failures'] == 3
        assert out['registry_version'] == kept    # 沿用，不寫成 None
        assert out['version_known'] is True

    def test_a_killed_round_is_counted_by_the_next_one(self, reg_path, tmp_path):
        """看門狗 SIGKILL：try/except 兩條出口都不會走，要由下一輪開頭回頭認定。"""
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=1,
                      registry_version=_publish(reg_path, V1),
                      pending=True, pid=999999)   # 早就不存在的 PID
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2
        assert out['pending'] is True
        assert out['pid'] == os.getpid()

    def test_a_round_still_running_is_not_counted(self, reg_path, tmp_path):
        """手動重跑不可以把**還在跑的**排程那一輪判成失敗（假告警比漏報更傷）。"""
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=2,
                      registry_version=_publish(reg_path, V1),
                      pending=True, pid=os.getpid())   # 自己＝還在跑
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2


class TestPartialCityPublication:
    """🔴 第一輪外部審查的第 1 項：產物由**多次寫入**組成時，版本前進不等於完成。

    `main()` 是 `for city in cities: build_registry(city=city)`，而
    `build_registry()` 每次呼叫結尾都各存一次檔。城市 A 存完、城市 B 逾時時版本
    已經前進，原本的規則（版本一動就歸零，與 ok 無關）會把連續失敗寫成 0——
    摘要每一輪都報失敗，健檢卻永遠綠燈，B 的名稱一直是舊的。

    目前 cities.json 只開了台北，所以這是潛伏的；開第二個城市那天才會現形，
    而且現形的方式是「一盞永遠不亮的燈」，沒有人會發現。
    """

    def _two_cities(self, monkeypatch):
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli',
                            lambda arg: [{'id': 'taipei'}, {'id': 'tainan'}])

    def test_city_b_failing_after_city_a_published_still_counts(
            self, monkeypatch, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits
        self._two_cities(monkeypatch)
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        _publish(reg_path, V1)
        seen = []

        def per_city(city=None):
            seen.append(city)
            if len(seen) == 1:
                # 城市 A 成功：registry 原子寫回去＋寫收據（同正式流程）
                _publish(reg_path, V2)
                return
            raise RuntimeError('ReadTimeout: riskmap.today')
        monkeypatch.setattr(match_permits, 'build_registry', per_city)

        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['consecutive_failures'] == 1      # 修正前是 0
        assert data['registry_version'] == _ver(reg_path)

    def test_it_keeps_adding_up_until_the_lamp_turns(self, monkeypatch, reg_path,
                                                     tmp_path):
        """連續兩輪都是「A 成功、B 逾時」→ 健檢要轉 ⚠️（原本永遠綠燈）。"""
        from geobingan_sync.steps import match_permits
        self._two_cities(monkeypatch)
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        _publish(reg_path, V1)
        V3 = '2026-12-31T10:30:00.000000'
        stamps = [V2, V3]

        def per_city(city=None):
            # city 是 resolve_city() 的 dict（build_registry(city: dict)），
            # 不是 id 字串——替身要長得跟正式呼叫一樣。
            if city.get('id') == 'taipei':
                _publish(reg_path, stamps.pop(0))
                return
            raise RuntimeError('ReadTimeout: riskmap.today')
        monkeypatch.setattr(match_permits, 'build_registry', per_city)

        assert match_permits.main([]) == 1
        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['consecutive_failures'] == 2
        # 而且計數記的版本就是現在這一版，所以健檢會採信它
        assert data['registry_version'] == _ver(reg_path)
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '連續 2 輪' in msg

    def test_a_killed_partial_round_is_counted_by_the_next_one(
            self, monkeypatch, reg_path, tmp_path):
        """同一個洞在**下一輪開頭**也有：被看門狗殺掉前城市 A 已經存過檔。"""
        from geobingan_sync.steps import match_permits
        before = _publish(reg_path, V1)
        _publish(reg_path, V2)                   # 被殺掉前城市 A 已經發布過
        _write_result(tmp_path, consecutive_failures=1,
                      registry_version=before,
                      pending=True, pid=999999, ok=False)
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 2      # 修正前是 0

    def test_gaining_a_baseline_does_not_discard_recorded_failures(
            self, reg_path, tmp_path):
        """🔴 第二輪外部審查的第 3 項：「沒有基準」那條 return 0 排在最前面。

        它排在「回頭認定被殺掉那一輪」和 `zero_requires_ok` 之前，所以對這種步驟
        會把**明確記下來的失敗**也一起丟掉：部署後版本一開始讀不出來，累積了 2 輪
        失敗，再一輪發布完城市 A 就被殺掉——下一輪開頭直接回 0，全部消失。
        """
        from geobingan_sync.steps import match_permits
        _publish(reg_path, V2)
        _write_result(tmp_path, consecutive_failures=2, registry_version=None,
                      version_known=False, pending=True, pid=999999, ok=False)
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 3      # 修正前是 0

    def test_a_recorded_success_zeroes_when_the_baseline_returns(
            self, reg_path, tmp_path):
        """🔴 第三輪外部審查的第 1 項：產生端與健檢對「復原」的判定要一致。

        累積 3 輪失敗、期間讀不到版本，然後一輪**成功發布**但收尾時讀不到版本
        （紀錄是 ok=True、version_known=False）。版本恢復可讀之後，健檢回 0 輪、
        產生端卻維持 3 輪——兩邊各說各話，接著一次失敗就變成「連續 4 輪」，而
        實際上從那次成功之後只失敗過 1 輪。
        """
        from geobingan_sync.steps import match_permits
        _publish(reg_path, V1)
        _write_result(tmp_path, ok=True, consecutive_failures=3,
                      registry_version=None, version_known=False,
                      republished=True)
        # 健檢那一側：版本對不上、但那筆帳說成功 → 視為已復原
        assert health_check._match_failure_streak(
            str(tmp_path), current_version=_ver(reg_path))[0] == 0
        # 產生端這一側必須給同一個答案
        out = match_permits.begin_round(base=str(tmp_path), now=NOW,
                                        registry_path=str(reg_path))
        assert out['consecutive_failures'] == 0      # 修正前是 3
        after = match_permits.record_result(False, reason='ReadTimeout',
                                           began_with=0, base=str(tmp_path),
                                           registry_path=str(reg_path))
        assert after['consecutive_failures'] == 1    # 修正前是 4

    def test_step_one_and_a_half_still_discards_an_unverifiable_streak(self):
        """反向對照：步驟 1.5 的第七輪審查結論刻意不動。

        那邊沒有基準時被終止的那一輪**也許其實已經成功了**（一次原子發布，無從
        得知），沿用舊帳會對著一份剛更新的產物告警；這裡的步驟 2.5 則是逐城市
        多次寫入，失敗是明確記下來的，不是無法確認。
        """
        from geobingan_sync.steps import match_permits, refresh_pdf_inventory
        inv_prev = {'consecutive_failures': 2, 'scan_known': False,
                    'inventory_scan': None, 'pending': True, 'pid': 999999,
                    'ok': False}
        assert refresh_pdf_inventory._LEDGER.concluded_failures(
            inv_prev, '2026-12-31T10:07:00') == 0
        match_prev = {'consecutive_failures': 2, 'version_known': False,
                      'registry_version': None, 'pending': True, 'pid': 999999,
                      'ok': False}
        assert match_permits._LEDGER.concluded_failures(
            match_prev, 'abc123def4567890') == 3

    def test_step_one_and_a_half_keeps_the_original_rule(self):
        """反向對照：步驟 1.5 的產物是**一次原子發布**，語意刻意不改。

        那邊「版本前進了」本身就是「這一輪確實發布過」的證據（七輪審查打出來的
        結論），不該因為這支 PR 而變嚴。
        """
        from geobingan_sync.steps import match_permits, refresh_pdf_inventory
        assert refresh_pdf_inventory._LEDGER.zero_requires_ok is False
        assert match_permits._LEDGER.zero_requires_ok is True


class TestThePublicationBoundary:
    """🔴 第四輪外部審查的第 11 項：前面那些測試都用 `_publish()` 自己寫收據，

    所以**把收據寫入從 `commit_registry_with_deaths()` 整個拿掉，它們照樣全綠**
    ——那等於沒有釘住「正式流程真的會發收據」這件事。這一組跑真正的提交函式。
    """

    def test_the_real_commit_issues_a_receipt(self, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits as mp
        registry = {'114建字第0001號': {'name': 'x', 'updated_at': V1,
                                     'gov_pdf_url_status': 'alive'}}
        assert permit_registry.version(str(reg_path)) is None
        mp.commit_registry_with_deaths(
            registry, {}, registry_file=str(reg_path),
            deaths_file=str(tmp_path / 'deaths.json'), now=NOW)
        v = permit_registry.version(str(reg_path))
        assert isinstance(v, str)
        assert permit_registry.last_rebuilt(str(reg_path), now=NOW) == NOW

    def test_two_commits_advance_the_version(self, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits as mp
        reg = {'114建字第0001號': {'name': 'x', 'updated_at': V1}}
        mp.commit_registry_with_deaths(reg, {}, registry_file=str(reg_path),
                                       deaths_file=str(tmp_path / 'd.json'),
                                       now=NOW)
        first = permit_registry.version(str(reg_path))
        mp.commit_registry_with_deaths(reg, {}, registry_file=str(reg_path),
                                       deaths_file=str(tmp_path / 'd.json'),
                                       now=NOW)
        assert permit_registry.version(str(reg_path)) != first

    def test_a_receipt_that_cannot_be_written_does_not_fail_the_commit(
            self, reg_path, tmp_path, monkeypatch, capsys):
        """registry 已經原子換上去了，收據寫不出來不該把它變成失敗——但要出聲。"""
        from geobingan_sync.steps import match_permits as mp

        def boom(**kw):
            raise PermissionError('receipt')
        monkeypatch.setattr(permit_registry, 'write_receipt', boom)
        mp.commit_registry_with_deaths(
            {'114建字第0001號': {'name': 'x', 'updated_at': V1}}, {},
            registry_file=str(reg_path),
            deaths_file=str(tmp_path / 'd.json'), now=NOW)
        assert json.loads(reg_path.read_text(encoding='utf-8'))   # registry 在
        assert '發布收據寫不出來' in capsys.readouterr().out


class TestAnErrorAfterTheRegistryWasPublished:
    """🔴 第四輪外部審查的第 5 項：**「發布完之後才出錯」不是「沒更新」。**

    `build_registry()` 在原子提交 registry（和收據）之後還會寫 URL 404 的 CSV。
    那個檔案寫不出來時整步拋例外，於是一輪確實把 registry 全部更新完的執行被記成
    失敗；連三輪就報「連續 3 輪沒更新 registry」——對著一份每輪都在更新的產物告警。
    """

    def test_the_streak_does_not_grow(self, monkeypatch, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        _publish(reg_path, V1)

        def publish_then_fail(city=None):
            _publish(reg_path, V2)               # registry ＋ 收據都換上去了
            raise PermissionError('url_404.csv')  # 之後才失敗
        monkeypatch.setattr(match_permits, 'build_registry', publish_then_fail)

        assert match_permits.main([]) == 1       # 回傳碼仍然是失敗
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['consecutive_failures'] == 0  # 修正前是 1
        assert data['republished'] is True
        assert data['ok'] is False
        # 健檢因此是綠的——registry 確實是新的
        assert health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))[0] == 'ok'

    def test_an_unreadable_version_at_the_start_is_not_movement(
            self, monkeypatch, reg_path, tmp_path):
        """🔴 第五輪外部審查的第 1 項：**拿版本字串前後比對會自己騙自己。**

        這一輪開頭收據和 registry 對不上（別的工具改到 registry、還沒重新發布），
        所以版本讀到 UNKNOWN；`build_registry()` 在**還沒提交任何東西**之前就失敗，
        而它失敗前把 registry 復原了，於是收尾時版本又讀得回原本那份收據——
        `UNKNOWN != '1@…'` 在舊版會被算成「這個城市發布過了」，整輪記成「已全部
        發布、只是之後出錯」：計數歸零、`republished=True`、日誌還印「已經全部更新
        完」。這裡不替換 `registry_version`，直接做出那個真實狀態。
        """
        from geobingan_sync.steps import match_permits
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        v = _publish(reg_path, V1)
        good = reg_path.read_bytes()
        # 綁定壞掉 → 這一輪開頭版本問不出來
        reg_path.write_text(json.dumps(_registry(V2, permits=9)),
                            encoding='utf-8')
        assert permit_registry.version(str(reg_path)) \
            is step_round.UNKNOWN_VERSION

        def restore_then_fail(city=None):
            reg_path.write_bytes(good)        # 綁定恢復一致，但什麼都沒發布
            raise RuntimeError('ReadTimeout')
        monkeypatch.setattr(match_permits, 'build_registry', restore_then_fail)

        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['republished'] is False        # 舊版是 True
        assert data['consecutive_failures'] == 1   # 舊版是 0
        assert permit_registry.version(str(reg_path)) == v

    def test_the_very_first_publication_counts(self, monkeypatch, reg_path,
                                               tmp_path):
        """第一次執行（還沒有任何收據）就發布完才出錯，也要算成已發布。

        `sequence()` 把「收據不存在」回 `None` 的話，這一輪的發布會數不到——方向
        和第四輪第 5 項同一種錯（對一份剛更新過的產物說「沒更新」）。
        """
        from geobingan_sync.steps import match_permits
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        assert permit_registry.sequence(str(reg_path)) == 0

        def publish_then_fail(city=None):
            _publish(reg_path, V2)
            raise PermissionError('url_404.csv')
        monkeypatch.setattr(match_permits, 'build_registry', publish_then_fail)
        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['republished'] is True
        assert data['consecutive_failures'] == 0

    def test_an_unreadable_receipt_is_not_counted_as_zero(self, monkeypatch,
                                                          reg_path, tmp_path):
        """反向對照：收據在、但讀不出來時不可以當成 0。

        當成 0 的話，之後讀到的序號會被整碗算成「這一輪發的」。
        """
        _publish(reg_path, V1)
        rp = pathlib.Path(permit_registry.receipt_path(str(reg_path)))
        rp.write_text('{ 壞掉', encoding='utf-8')
        assert permit_registry.sequence(str(reg_path)) is None

    def test_a_city_that_failed_before_publishing_still_counts(
            self, monkeypatch, reg_path, tmp_path):
        """反向對照：拋例外之前沒發布過的，照樣要算進去。"""
        from geobingan_sync.steps import match_permits
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        _publish(reg_path, V1)

        def fail_first(city=None):
            raise RuntimeError('ReadTimeout')
        monkeypatch.setattr(match_permits, 'build_registry', fail_first)
        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['consecutive_failures'] == 1
        assert data['republished'] is False

    def test_one_city_published_out_of_two_is_not_complete(
            self, monkeypatch, reg_path, tmp_path):
        """兩個城市只發布了一個，不算「全部發布完」。"""
        from geobingan_sync.steps import match_permits
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli',
                            lambda arg: [{'id': 'taipei'}, {'id': 'tainan'}])
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        _publish(reg_path, V1)

        def per_city(city=None):
            if city.get('id') == 'taipei':
                _publish(reg_path, V2)
                return
            raise RuntimeError('ReadTimeout')
        monkeypatch.setattr(match_permits, 'build_registry', per_city)
        assert match_permits.main([]) == 1
        data = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert data['consecutive_failures'] == 1
        assert data['republished'] is False


class TestEvidenceThatDisappears:
    """🔴 第四輪外部審查的第 2 項：**`None` 不是一個發布身分。**"""

    def test_a_receipt_removed_mid_round_is_not_a_publication(
            self, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits
        began = _publish(reg_path, V1)
        _write_result(tmp_path, consecutive_failures=3, registry_version=began,
                      pending=True, pid=os.getpid())
        os.remove(permit_registry.receipt_path(str(reg_path)))
        out = match_permits.record_result(True, began_with=3, base=str(tmp_path),
                                          registry_path=str(reg_path))
        assert out['republished'] is False       # 修正前是 True
        assert out['consecutive_failures'] == 3  # 修正前是 0

    def test_the_same_applies_when_there_was_no_baseline(self, reg_path,
                                                         tmp_path):
        from geobingan_sync.steps import match_permits
        _write_result(tmp_path, consecutive_failures=2, registry_version=None,
                      version_known=False, pending=True, pid=os.getpid())
        out = match_permits.record_result(True, began_with=2, base=str(tmp_path),
                                          registry_path=str(reg_path))
        assert out['republished'] is False
        assert out['consecutive_failures'] == 2


class TestTheStepEntryPoint:
    """`main()` 的兩條出口都要留下資料，而且回傳碼維持原樣。"""

    def _patch_cities(self, monkeypatch):
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli',
                            lambda arg: [{'id': 'taipei'}])

    def test_a_failure_is_recorded_and_still_returns_nonzero(
            self, monkeypatch, reg_path, tmp_path, capsys):
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))

        def boom(city=None):
            raise RuntimeError('ReadTimeout: riskmap.today')
        monkeypatch.setattr(match_permits, 'build_registry', boom)

        assert match_permits.main([]) == 1
        data = json.loads(pathlib.Path(
            step_results.path_for(step_results.MATCH, str(tmp_path))).read_text())
        assert data['ok'] is False
        assert 'ReadTimeout' in data['reason']
        assert data['consecutive_failures'] == 1
        out = capsys.readouterr()
        assert '名稱比對失敗' in out.out
        assert '連續 1 輪' in out.out
        # traceback 要留著（步驟 1.5 刻意不留，這一步的 build_registry 是三百多行、
        # 打三個外部來源，少了 frame 就只知道逾時卻不知道逾時在哪一段），而且走
        # stderr 才不會混進 stdout 的結論行。
        assert 'Traceback' in out.err and 'Traceback' not in out.out

    def test_a_success_records_the_counts(self, monkeypatch, reg_path, tmp_path,
                                          capsys):
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))

        def rebuild(city=None):
            # 替身要有真副作用：真正的 build_registry 收尾一定會經過
            # commit_registry_with_deaths()——原子寫 registry、接著寫發布收據。
            # 只回 True 的替身會讓「ok 就歸零」那條捷徑反而被測試保護著
            # （🔴 步驟 1.5 第三輪審查踩過這個坑）。
            _publish(reg_path, V2, permits=4, named=3)
        monkeypatch.setattr(match_permits, 'build_registry', rebuild)

        assert match_permits.main([]) == 0
        data = json.loads(pathlib.Path(
            step_results.path_for(step_results.MATCH, str(tmp_path))).read_text())
        assert data['ok'] is True
        assert data['consecutive_failures'] == 0
        assert data['permits'] == 4 and data['named'] == 3
        assert data['registry_version'] == _ver(reg_path)
        assert 'registry 4 筆' in capsys.readouterr().out

    def test_the_round_is_marked_pending_before_the_work_starts(
            self, monkeypatch, reg_path, tmp_path):
        """寫前先記：被 SIGKILL 時那兩條出口都不會走。"""
        from geobingan_sync.steps import match_permits
        self._patch_cities(monkeypatch)
        reg_path.write_text(json.dumps(_registry(V1)), encoding='utf-8')
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        seen = {}

        def killed(city=None):
            seen['file'] = json.loads(pathlib.Path(step_results.path_for(
                step_results.MATCH, str(tmp_path))).read_text())
            raise KeyboardInterrupt
        monkeypatch.setattr(match_permits, 'build_registry', killed)
        with pytest.raises(KeyboardInterrupt):
            match_permits.main([])
        assert seen['file']['pending'] is True
        assert seen['file']['pid'] == os.getpid()


class TestTheSummaryLine:
    """摘要要講得出 2.5 的成敗——12/31 那輪它完全沒有欄位。"""

    def test_a_success_shows_the_counts(self):
        assert format_match_line({'ok': True, 'republished': True,
                                  'permits': 634, 'named': 512}) == \
            '比對: ✅ registry 634 筆、512 筆有名稱'

    def test_a_success_without_publication_evidence_is_not_a_tick(self):
        """🔴 第四輪外部審查的第 6 項：「做完了」和「確認發布過了」是兩件事。

        registry 換上去了、但發布收據寫不出來時，健檢的連續計數**維持不動**
        （沒有確認到新版本），於是一則警告可以跨過好幾輪成功的重建一直掛著，
        而每一輪的摘要都印「✅」說一切正常。
        """
        line = format_match_line({'ok': True, 'republished': False,
                                  'permits': 634, 'named': 512})
        assert line.startswith('比對: ⚠️ 已重建（registry 634 筆、512 筆有名稱）')
        assert '沒有確認到新的發布紀錄' in line

    def test_an_error_after_a_complete_publication_says_so(self):
        """🔴 第四輪外部審查的第 5 項的另一半：印「❌ 未更新」是錯的。"""
        line = format_match_line({'ok': False, 'republished': True,
                                  'permits': 634, 'named': 512,
                                  'reason': 'PermissionError: url_404.csv'})
        assert 'registry 已更新' in line
        assert '發布完成之後出錯' in line
        assert '未更新（' not in line

    def test_a_failure_shows_the_reason_and_streak(self):
        line = format_match_line({'ok': False, 'reason': 'ReadTimeout',
                                  'consecutive_failures': 2})
        assert line == '比對: ❌ 未更新（ReadTimeout），連續 2 輪'

    def test_a_single_failure_does_not_claim_a_streak(self):
        assert format_match_line({'ok': False, 'reason': 'ReadTimeout',
                                  'consecutive_failures': 1}) == \
            '比對: ❌ 未更新（ReadTimeout）'

    def test_not_written_and_not_given_are_different(self):
        assert format_match_line(None) != format_match_line()
        assert '沒有提供' in format_match_line()
        assert '沒有寫下結果' in format_match_line(None)

    def test_a_success_without_counts_does_not_print_zero(self):
        assert format_match_line({'ok': True, 'republished': True}) == \
            '比對: ✅ registry 筆數未取得'


class TestTheHealthCheckLamp:
    """健檢在 12/31 之前對 registry **完全沒有任何一項**。"""

    def _ok_registry(self, reg_path, stamp=V1):
        """發布一次（registry ＋ 收據），和正式流程同一個順序。"""
        return _publish(reg_path, stamp, permits=634, named=512)

    def test_it_is_registered(self):
        names = [n for n, _ in health_check.DEFAULT_CHECKS]
        assert '名稱比對' in names

    def test_no_result_file_is_quiet(self, reg_path, tmp_path):
        """第一次跑完之前結果檔本來就不存在，拿它當失敗會讓新機器一上線就紅。"""
        self._ok_registry(reg_path)
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert 'registry 2026-12-29 發布、634 筆、其中 512 筆有名稱' == msg

    def test_two_rounds_warn(self, reg_path, tmp_path):
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=2,
                      registry_version=_ver(reg_path), reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning'
        assert '連續 2 輪沒更新 registry' in msg and 'ReadTimeout' in msg

    def test_three_rounds_are_an_error(self, reg_path, tmp_path):
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=3,
                      registry_version=_ver(reg_path), reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'
        assert '連續 3 輪' in msg

    def test_one_round_is_still_green(self, reg_path, tmp_path):
        """12/31 那次是對方站台的一次抖動；單輪就告警只會製造雜訊。"""
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=1,
                      registry_version=_ver(reg_path), reason='ReadTimeout')
        status, _ = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'

    def test_a_counter_from_a_successful_round_about_another_version_is_stale(
            self, reg_path, tmp_path):
        """帳自己說成功、而且版本對不上＝中間重建過＝連續已斷，不該出聲。

        這條擋的是最傷的那種假告警：訊息裡同時印著「registry 12-31 重建」和
        「連續 3 輪沒更新」，自相矛盾，讀的人會從此不信這盞燈。
        """
        older = self._ok_registry(reg_path, stamp=V1)
        self._ok_registry(reg_path, stamp=V2)    # 之後又發布過一次
        _write_result(tmp_path, ok=True, consecutive_failures=3,
                      registry_version=older)
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert '連續' not in msg

    def test_a_failed_counter_about_another_version_still_counts(
            self, reg_path, tmp_path):
        """🔴 第二輪外部審查的第 1 項：產生端收緊了，這一側原本整個被繞過。

        城市 A 發布完、行程被殺掉時版本已經前進，產生端算出連續 3 輪，這裡卻
        因為「版本對不上」回 0——早上的健檢照樣綠燈。部分發布不可以作廢已經
        記下來的失敗，所以版本對不上只有在**那筆帳自己說成功**時才算復原。
        """
        older = self._ok_registry(reg_path, stamp=V1)
        self._ok_registry(reg_path, stamp=V2)
        _write_result(tmp_path, ok=False, consecutive_failures=3,
                      registry_version=older, reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'
        assert '連續 3 輪' in msg

    def test_an_unreadable_counter_says_so(self, reg_path, tmp_path):
        """安全網自己壞掉要出聲，不可以摺成 0（未取得 ≠ 0）。"""
        self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures='兩輪',
                      registry_version=_ver(reg_path))
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning'
        assert '讀不出連續失敗次數' in msg

    def test_a_malformed_entry_is_an_error_not_a_green_lamp(self, reg_path,
                                                             tmp_path):
        """🔴 第三輪外部審查的第 3 項：`{"p": null}` 原本回「1 筆、0 筆有名稱」

        然後亮綠燈——而下游 `.get()` 在那個 None 上會炸。內容不可用就是不可用
        （**未取得 ≠ 0**）。
        """
        reg_path.write_text(json.dumps({'114建字第0001號': None}),
                            encoding='utf-8')
        permit_registry.write_receipt(registry_path=str(reg_path), permits=1,
                                      now=NOW, run='測試')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'
        assert '未取得 ≠ 0' in msg
        assert permit_registry.stats(str(reg_path)) == {'permits': None,
                                                        'named': None}

    def test_an_empty_registry_is_an_error(self, reg_path, tmp_path):
        reg_path.write_text('{}', encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error' and '空的' in msg

    def test_a_registry_with_no_receipt_yet_is_quiet(self, reg_path, tmp_path):
        """收據還不存在（這套剛上線、步驟 2.5 還沒成功發布過）→ 不出聲。

        同「結果檔不存在 → 不出聲」：拿它當失敗，新機器、新分支一上線就會紅。
        """
        reg_path.write_text(json.dumps(_registry(V1, permits=634, named=512)),
                            encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert '還沒有發布紀錄' in msg

    def test_an_unreadable_receipt_says_the_criterion_is_off(self, reg_path,
                                                             tmp_path):
        self._ok_registry(reg_path)
        pathlib.Path(permit_registry.receipt_path(str(reg_path))).write_text(
            '{"seq": ', encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '發布收據讀不出來' in msg

    def test_recorded_failures_count_even_without_a_receipt(self, reg_path,
                                                            tmp_path):
        """🔴 第四輪外部審查的第 1 項：**先算連續輪數，再談版本。**

        「收據不存在就安靜」原本排在讀計數之前，於是這套上線後只要步驟 2.5 一直
        失敗（從來沒成功發布過、所以沒有收據），帳本明明記著 1、2、3 輪，健檢卻
        直接回綠燈——12-31 那次事故可以在部署之後原封不動地繼續下去。
        """
        reg_path.write_text(json.dumps(_registry(V1, permits=634, named=512)),
                            encoding='utf-8')     # 有 registry、沒有收據
        _write_result(tmp_path, consecutive_failures=3, registry_version=None,
                      version_known=False, reason='ReadTimeout')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'                  # 修正前是 ok
        assert '連續 3 輪' in msg

    def test_a_dead_pending_round_is_visible_immediately(self, reg_path,
                                                         tmp_path):
        """🔴 第四輪外部審查的第 9 項：產生端算 2 輪、健檢算 1 輪。

        被看門狗殺掉的那一輪要由下一輪開頭回頭認定，所以健檢原本要等到**下一輪
        開始**才看得到；如果沒有下一輪（例如排程也壞了），那則告警永遠不會出現。
        現在健檢直接用帳本自己的判定（只讀不寫）。
        """
        v = self._ok_registry(reg_path)
        _write_result(tmp_path, consecutive_failures=1, registry_version=v,
                      pending=True, pid=999999, reason='上一輪被終止')
        fails, _, problem = health_check._match_failure_streak(
            str(tmp_path), current_version=v)
        assert problem is None
        assert fails == 2                         # 修正前是 1
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '連續 2 輪' in msg

    def test_a_missing_registry_is_an_error(self, tmp_path):
        status, msg = health_check.check_name_registry(
            registry_path=str(tmp_path / 'nope.json'), result_base=str(tmp_path))
        assert status == 'error'
        assert '步驟 3' in msg

    def test_a_broken_registry_is_an_error(self, reg_path, tmp_path):
        reg_path.write_text('{"a": ', encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'error'

    def test_a_registry_without_stamps_still_works_but_omits_the_date(
            self, reg_path, tmp_path):
        """舊格式（沒有 updated_at）：判準照常，只是訊息裡沒有重建日期。

        前一版拿 `max(updated_at)` 當版本時這種檔案只能回「問不出版本」，整段
        期間的絕對判準都不作數；改成內容指紋之後判準不挑 schema。
        """
        reg_path.write_text(json.dumps({'114建字第0001號': {'name': 'x'}}),
                            encoding='utf-8')
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'ok'
        assert '重建' not in msg and 'registry 1 筆' in msg

    def test_the_lamp_does_not_import_the_google_client(self):
        """健檢是安全網，不該為了讀一個 JSON 而相依 requests／google／dotenv。

        `steps.match_permits` 在模組層就匯入那三者，所以判準住在只用標準庫的
        `permit_registry`，兩邊共用同一份（不是抄兩份）。

        用**另開一個行程實際匯入**來量，不是 grep 原始碼：這一檔自己的測試行程
        早就因為 `import health_check` 而把那些模組載進 `sys.modules` 了，而字面
        比對的防倒退網本來就擋不住（改個寫法就繞過，而且這支檔案的 docstring 裡
        正好就寫著那幾個字）。
        """
        import subprocess
        root = pathlib.Path(__file__).resolve().parent.parent
        probe = ('import sys; import geobingan_sync.permit_registry as m; '
                 "print(','.join(n for n in ('requests', 'googleapiclient', "
                 "'google.oauth2', 'dotenv') if n in sys.modules) or 'none')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=str(root),
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == 'none', f'多載了：{out.stdout.strip()}'

    def test_the_lamp_as_health_check_actually_calls_it(self, tmp_path):
        """🔴 第五輪外部審查的第 4 項：上一支只匯入 `permit_registry`。

        判準現在還經過 `match_ledger`，而「讓 `check_name_registry()` 去 import
        `match_permits`」這種退步它也照樣是綠的。這一支在另一個行程裡**實際呼叫
        健檢那個函式**，再看載進來什麼。

        `dotenv` 不列入：那是 `health_check.py:26` 自己為了讀 `.env`（Token 判準
        要用）載的，**在這支改動之前就在了**；這裡要擋的是判準這條路**另外**拖進
        來的重相依。上面那支已經證明 `permit_registry` 不碰它，`match_ledger`
        同樣不碰（兩者都只用標準庫）。
        """
        import subprocess
        root = pathlib.Path(__file__).resolve().parent.parent
        reg = tmp_path / 'permit_registry.json'
        reg.write_text(json.dumps(_registry(V1, permits=2, named=1)),
                       encoding='utf-8')
        probe = (
            'import sys, json; import health_check as h; '
            f'print(h.check_name_registry(registry_path={str(reg)!r}, '
            f'result_base={str(tmp_path)!r})[0]); '
            "print(','.join(n for n in ('requests', 'googleapiclient', "
            "'google.oauth2', 'geobingan_sync.steps.match_permits') "
            "if n in sys.modules) or 'none')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=str(root),
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        status, loaded = out.stdout.strip().splitlines()[:2]
        assert status in ('ok', 'warning', 'error')   # 真的跑到了
        assert loaded == 'none', f'健檢這條路多載了：{loaded}'

    def test_the_control_match_permits_really_does_pull_them_in(self):
        """反向對照：確認上面那支量得到東西，不是因為探針失效才回 none。"""
        import subprocess
        root = pathlib.Path(__file__).resolve().parent.parent
        probe = ('import sys; import geobingan_sync.steps.match_permits as m; '
                 "print(','.join(n for n in ('requests', 'googleapiclient', "
                 "'google.oauth2', 'dotenv') if n in sys.modules) or 'none')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=str(root),
                             capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() != 'none' 


class TestTheTrendMustNotSayUnchangedWhenItIsStale:
    """本題核心：registry 沒重建時，來自它的兩行不准說「不變」。"""

    def _diff(self, **over):
        base = {'period': '2026-12-29 → 2026-12-31', 'total_change': 0,
                'pdfs_change': 21, 'ai_change': 0, 'named_change': 0,
                'alerts_change': 0, 'new_permits': [],
                # 基準那一端預設也是重建過的，否則下面每一條都會先撞上
                # 「上一輪的基準不是用重建過的 registry 算的」
                'prev_registry_fresh': True}
        base.update(over)
        return base

    def test_a_stale_registry_is_reported_as_not_updated(self):
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=False))
        assert '名稱覆蓋：未更新' in out
        assert '監測警戒：未更新' in out

    def test_the_mapping_sourced_lines_are_untouched(self):
        """建案數／雲端報告／AI 分析來自 mapping，不受步驟 2.5 影響。

        （mapping 自己慢一輪是另一件事——步驟 3 寫它，而快照跑在步驟 3 之前，
        見 Q-233；這支 PR 只負責 registry 那一側說實話。）
        """
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=False))
        assert '雲端報告：↑21' in out
        assert '建案數：→ 不變' in out
        assert 'AI 分析：→ 不變' in out

    def test_a_stale_baseline_is_reported_too(self):
        """🔴 第三輪外部審查的第 7 項：**兩端都要可用。**

        昨天那份快照如果是用沒重建的 registry 算出來的，今天就算成功重建，
        相減出來的也不是「昨天到今天的變化」。
        """
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=True,
                                     prev_registry_fresh=False))
        assert '名稱覆蓋：未更新（上一輪的基準' in out
        assert '監測警戒：未更新（上一輪的基準' in out
        # 來自 mapping 的三行不受影響
        assert '雲端報告：↑21' in out

    def test_an_unknown_baseline_is_reported_too(self):
        """升級前存的舊快照沒有這個欄位——那也是「基準不可用」，不是可用。"""
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=True,
                                     prev_registry_fresh=None))
        assert '名稱覆蓋：未更新（上一輪的基準' in out

    def test_a_fresh_registry_still_says_unchanged(self):
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh=True))
        assert '名稱覆蓋：→ 不變' in out

    def test_no_round_boundary_is_reported_as_unknown(self):
        """🔴 第一輪外部審查：**我原本寫了一筆測試去保護錯誤的印法。**

        原本「不知道」走一般箭頭，理由寫成「不知道就不要猜」。可是印「→ 不變」
        本身就是在猜——而且猜的正是這支 PR 要消滅的那個假安心。不知道要說不知道。
        """
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff())
        assert '名稱覆蓋：更新狀態未取得（沒有本輪起點' in out
        assert '監測警戒：更新狀態未取得（沒有本輪起點' in out
        assert '不變' not in out.split('名稱覆蓋')[1].split('\n')[0]

    def test_a_round_with_no_result_at_all_is_reported_as_unknown(self):
        """有本輪起點卻讀不到結果（例如模組匯入就失敗，根本沒進 begin_round）。"""
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh='unwritten'))
        assert '名稱覆蓋：更新狀態未取得（步驟 2.5 這輪沒寫下結果' in out
        assert '監測警戒：更新狀態未取得（步驟 2.5 這輪沒寫下結果' in out

    def test_the_mapping_sourced_lines_stay_normal_when_unknown(self):
        """不知道只影響來自 registry 的兩行，來自 mapping 的三行照常。"""
        from geobingan_sync.steps.weekly_snapshot import format_diff
        out = format_diff(self._diff(registry_fresh='unwritten'))
        assert '雲端報告：↑21' in out
        assert '建案數：→ 不變' in out

    def test_the_snapshot_records_the_state(self, monkeypatch, tmp_path,
                                            reg_path):
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        v = _publish(reg_path, V1)
        _write_result(tmp_path, ok=False, consecutive_failures=1,
                      registry_version=v)
        assert weekly_snapshot._registry_fresh_this_round() is False
        # 讀的是帳本記下的 republished，不是 ok——「自稱成功但確認不到發布」
        # 的那一輪，兩者會不一樣（🔴 第三輪外部審查的第 2 項）。
        _write_result(tmp_path, ok=True, consecutive_failures=2,
                      republished=False, registry_version=v)
        assert weekly_snapshot._registry_fresh_this_round() is False
        _write_result(tmp_path, ok=True, consecutive_failures=0,
                      republished=True, registry_version=v)
        assert weekly_snapshot._registry_fresh_this_round() is True

    def test_a_registry_changed_after_the_step_is_not_fresh(self, monkeypatch,
                                                            tmp_path, reg_path):
        """🔴 第五輪外部審查的第 3 項：**發布過 ≠ 現在這份就是它發布的那一版。**

        步驟 2.5 收尾之後、快照跑之前被還原或被別的工具改掉，`republished` 仍然
        是 True，而這份快照量到的已經不是它認證的那份資料了。
        """
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        v = _publish(reg_path, V1)
        _write_result(tmp_path, ok=True, consecutive_failures=0,
                      republished=True, registry_version=v)
        assert weekly_snapshot._registry_fresh_this_round() is True
        reg_path.write_text(json.dumps(_registry(V2, permits=9)),
                            encoding='utf-8')     # 收據沒跟著動 → 綁定壞掉
        assert weekly_snapshot._registry_fresh_this_round() == 'superseded'

    def test_a_result_from_a_previous_round_is_not_this_round(self, monkeypatch,
                                                              tmp_path):
        """沿用上一輪那筆 ✅ 會把今天沒更新報成更新了。"""
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.setenv('SYNC_RUN_STARTED', datetime(2026, 12, 31, 10, 0)
                           .isoformat())
        path = _write_result(tmp_path, ok=True, consecutive_failures=0,
                             republished=True)
        stale = json.loads(path.read_text())
        stale['generated_at'] = datetime(2026, 12, 30, 10, 0).isoformat()
        path.write_text(json.dumps(stale), encoding='utf-8')
        # 有本輪起點、卻沒有屬於這一輪的結果：是異常，不是「沒有邊界」那種不知道
        assert weekly_snapshot._registry_fresh_this_round() == 'unwritten'

    def test_without_a_round_boundary_it_is_unknown(self, monkeypatch, tmp_path):
        from geobingan_sync.steps import weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        monkeypatch.delenv('SYNC_RUN_STARTED', raising=False)
        _write_result(tmp_path, ok=True)
        assert weekly_snapshot._registry_fresh_this_round() is None


class TestTheWholeLineReachesTheSummary:
    """環境變數 → 讀結果檔 → 執行摘要，整條跑一次。

    🔴 為什麼要有這一組：用「留一不給」驗回歸時發現，把
    `record_sync_result.py` 的改動整個抽掉，上面那 50 筆**照樣全綠**——
    `read_match()` 與 `end_run(match=...)` 中間少接一條線，正式摘要裡仍然沒有
    「比對:」那一行，而沒有任何測試會知道。那正是這支 PR 在修的同一種病
    （unit test ≠ production），差點自己也犯一次。

    不碰對外通道：通知那兩支換成 no-op。
    """

    def _run(self, monkeypatch, capsys, tmp_path, payload, written_at,
             run_started):
        from geobingan_sync.steps import record_sync_result
        from geobingan_sync.sync_status import SyncStatus
        if payload is not None:
            step_results.write(step_results.MATCH, payload, now=written_at)
        monkeypatch.setattr(record_sync_result, 'SyncStatus',
                            lambda: SyncStatus(state_dir=str(tmp_path)))
        monkeypatch.setattr(record_sync_result, 'send_success', lambda **k: None)
        monkeypatch.setattr(record_sync_result, 'notify_sync_outcome',
                            lambda *a, **k: None)
        monkeypatch.setenv('SYNC_STATUS', 'success')
        monkeypatch.setenv('SYNC_RUN_STARTED', run_started)
        monkeypatch.setenv('SYNC_DURATION_SECONDS', '971')
        monkeypatch.setenv('SYNC_UPLOAD_SKIPPED', 'paused')
        record_sync_result.main()
        return capsys.readouterr().out

    def test_a_good_round_says_how_many(self, monkeypatch, capsys, tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'republished': True, 'permits': 634,
                         'named': 512, 'consecutive_failures': 0},
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '比對: ✅ registry 634 筆、512 筆有名稱' in out

    def test_a_failed_round_is_no_longer_invisible(self, monkeypatch, capsys,
                                                   tmp_path):
        """🔴 這就是 2026-12-31 10:00：整輪 ✅ 成功，而 2.5 其實掛了。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': False, 'consecutive_failures': 1,
                         'reason': 'RuntimeError: ReadTimeout'},
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '狀態: ✅ 成功' in out          # 整輪仍然是成功（降級是刻意的）
        assert '比對: ❌ 未更新（RuntimeError: ReadTimeout）' in out

    def test_a_result_from_a_previous_round_is_reported_as_unavailable(
            self, monkeypatch, capsys, tmp_path):
        """沿用上一輪那筆 ✅ 會把今天沒更新報成更新了，所以過期要講「未取得」。"""
        out = self._run(monkeypatch, capsys, tmp_path,
                        {'ok': True, 'permits': 634, 'named': 512},
                        datetime(2026, 12, 30, 10, 12), '2026-12-31T10:00:06')
        # 指名那一句：少了 `match=` 參數時走的是「呼叫端沒有提供」那條，
        # 只斷言共通前綴的話，接線被抽掉也會綠（實測過，所以改成這樣）。
        assert '比對: 未取得（步驟 2.5 這輪沒有寫下結果，或本輪起點不明）' in out
        assert '634' not in out

    def test_no_result_file_is_reported_as_unavailable(self, monkeypatch, capsys,
                                                       tmp_path):
        out = self._run(monkeypatch, capsys, tmp_path, None,
                        datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert '比對: 未取得（步驟 2.5 這輪沒有寫下結果，或本輪起點不明）' in out

    def _history(self, tmp_path):
        return json.loads((tmp_path / 'sync_status.json').read_text(
            encoding='utf-8'))['history'][-1]

    def test_the_degradation_is_kept_in_the_history(self, monkeypatch, capsys,
                                                    tmp_path):
        """🔴 第一輪外部審查的第 4 項：摘要只印在 stdout，歷史裡查不到。

        `state/step_result_match.json` 每輪覆寫，所以下一輪一跑完，「那天整輪
        ✅ 成功、但步驟 2.5 其實掛了」就再也查不出來——2026-12-31 那次是翻 22 週的
        log 才還原的。
        """
        self._run(monkeypatch, capsys, tmp_path,
                  {'ok': False, 'consecutive_failures': 2,
                   'reason': 'RuntimeError: ReadTimeout'},
                  datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        entry = self._history(tmp_path)
        assert entry['status'] == 'success'          # 整輪仍然算成功（降級是刻意的）
        assert entry['degraded_steps']['match'] == {
            'reason': 'RuntimeError: ReadTimeout', 'consecutive_failures': 2,
            'republished': False}

    def test_a_good_round_adds_no_noise_to_the_history(self, monkeypatch, capsys,
                                                       tmp_path):
        self._run(monkeypatch, capsys, tmp_path,
                  {'ok': True, 'republished': True, 'permits': 634,
                   'named': 512, 'consecutive_failures': 0},
                  datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        # 這個 harness 裡步驟 1.5 確實沒寫結果，所以 inventory 會（正確地）留下
        # 一筆；要驗的是成功的那一步**不會**被記成降級。
        assert 'match' not in self._history(tmp_path).get('degraded_steps', {})

    def test_a_success_without_evidence_is_kept_in_the_history(
            self, monkeypatch, capsys, tmp_path):
        """做完了、但沒有確認到新的發布紀錄：整輪仍算成功，但要留在歷史裡。"""
        self._run(monkeypatch, capsys, tmp_path,
                  {'ok': True, 'republished': False, 'permits': 634,
                   'named': 512, 'consecutive_failures': 2},
                  datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        assert self._history(tmp_path)['degraded_steps']['match'] == {
            'reason': '沒有確認到新的發布紀錄', 'republished': False}

    def test_a_round_that_wrote_nothing_is_kept_too(self, monkeypatch, capsys,
                                                    tmp_path):
        """沒寫下結果也是一種降級（步驟 2.5 可能連 begin_round 都沒走到）。"""
        self._run(monkeypatch, capsys, tmp_path, None,
                  datetime(2026, 12, 31, 10, 12), '2026-12-31T10:00:06')
        # 兩步都沒寫（這個 harness 本來就沒給步驟 1.5 的結果），兩筆都要留著
        assert self._history(tmp_path)['degraded_steps'] == {
            'inventory': {'unwritten': True}, 'match': {'unwritten': True}}


class TestTheSnapshotFileItself:
    """🔴 第三輪外部審查的第 10 項：前面那些只呼叫了判定用的小函式。

    「快照有記下狀態」原本只證明那個 helper 會回傳值——把欄位從真正的快照序列化
    裡拿掉，那些斷言照樣全綠。這一組跑真正的 `save_snapshot()`，看落在磁碟上的
    那份 JSON。
    """

    @pytest.fixture
    def snap_env(self, monkeypatch, tmp_path, reg_path):
        from geobingan_sync.steps import weekly_snapshot as w
        state = tmp_path
        (state / 'permit_system_mapping.json').write_text(json.dumps({
            '114建字第0001號': {'status': 'ok', 'drive_count': 3,
                              'system_count': 1}}), encoding='utf-8')
        monkeypatch.setattr(w, 'STATE_DIR', str(state))
        monkeypatch.setattr(w, 'SNAPSHOT_DIR', str(tmp_path / 'snapshots'))
        # save_snapshot 從 STATE_DIR 讀 registry，所以 registry 要放在那裡
        monkeypatch.setattr(permit_registry, 'REGISTRY_FILE',
                            str(state / 'permit_registry.json'))
        from geobingan_sync.steps import match_permits
        monkeypatch.setattr(match_permits, 'REGISTRY_FILE',
                            str(state / 'permit_registry.json'))
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        return w, state

    def test_the_saved_snapshot_records_the_freshness(self, snap_env,
                                                      monkeypatch, tmp_path):
        w, state = snap_env
        v = _publish(state / 'permit_registry.json', V1)
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        _write_result(tmp_path, ok=False, consecutive_failures=1,
                      republished=False, registry_version=v)
        snap = w.save_snapshot()
        on_disk = json.loads((pathlib.Path(w.SNAPSHOT_DIR) /
                              f'{snap["date"]}.json').read_text(encoding='utf-8'))
        assert on_disk['registry_fresh'] is False
        assert snap['registry_fresh'] is False

    def test_a_report_run_reuses_it_instead_of_remeasuring(self, snap_env,
                                                           monkeypatch,
                                                           tmp_path):
        """🔴 第三輪外部審查的第 6 項：週五下午那支會把早上的狀態覆寫成「不知道」。"""
        w, state = snap_env
        v = _publish(state / 'permit_registry.json', V1)
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        _write_result(tmp_path, ok=False, consecutive_failures=1,
                      republished=False, registry_version=v)
        w.save_snapshot()                      # 早上那一次（有本輪起點）
        monkeypatch.delenv('SYNC_RUN_STARTED', raising=False)   # 下午那一次沒有

        def _must_not_run():
            raise AssertionError('報表不該重新量一次')
        monkeypatch.setattr(w, 'save_snapshot', _must_not_run)
        again = w.snapshot_for_report()
        assert again['registry_fresh'] is False     # 修正前會被覆寫成 None

    def test_a_snapshot_measured_against_another_registry_is_not_trusted(
            self, snap_env, monkeypatch, tmp_path):
        """🔴 第四輪外部審查的第 8 項：沿用的新鮮度不可以替別的資料背書。

        早上量到「這輪重建過」，下午 registry 又被發布過（或被改過）；報表讀的是
        **現在**的 registry，卻沿用早上那份 `registry_fresh: True`。
        """
        w, state = snap_env
        reg = state / 'permit_registry.json'
        v = _publish(reg, V1)
        monkeypatch.setenv('SYNC_RUN_STARTED', NOW.isoformat())
        _write_result(tmp_path, ok=True, consecutive_failures=0,
                      republished=True, registry_version=v)
        saved = w.save_snapshot()
        assert saved['registry_fresh'] is True
        assert isinstance(saved['registry_version'], str)
        _publish(reg, V2)                      # 之後又發布過一次
        reused = w.snapshot_for_report()
        assert reused['registry_fresh'] == 'superseded'

    def test_it_saves_one_when_today_has_none(self, snap_env, monkeypatch,
                                              tmp_path):
        w, state = snap_env
        _publish(state / 'permit_registry.json', V1)
        monkeypatch.delenv('SYNC_RUN_STARTED', raising=False)
        snap = w.snapshot_for_report()
        assert snap['registry_fresh'] is None       # 沒有本輪起點＝不知道

    def test_the_report_entry_point_does_not_remeasure(self):
        """輔助守門：報表的進入點不該再直接呼叫 save_snapshot()。

        這條是字面比對（跑真正的 main() 要連 Drive 與 ClickUp 一起替身化），
        所以它只是上面那組行為測試的輔助，不是證據本身。
        """
        import inspect
        from geobingan_sync.steps import generate_weekly_report as g
        src = inspect.getsource(g.main)
        assert 'snapshot_for_report()' in src
        assert 'save_snapshot()' not in src


class TestTheProductionWiring:
    """單元測試過了不代表正式流程接上了（feedback_unit_test_call_site_gap）。

    `registry_fresh` 要靠 `SYNC_RUN_STARTED` 才判斷得出來，而 shell 原本只在
    **收尾那段**才 export 它——快照跑在那之前，所以不接這條線的話這整個修正在
    正式環境是個 no-op。
    """

    SHELL = pathlib.Path(__file__).resolve().parent.parent / 'run_weekly_sync.sh'

    def _fragment(self, marker):
        """把某一行命令連同它的續行整段取出來。"""
        lines = self.SHELL.read_text(encoding='utf-8').splitlines()
        idx = [i for i, l in enumerate(lines) if marker in l]
        assert len(idx) == 1, f'{marker} 找到 {len(idx)} 行'
        start = idx[0]
        while start > 0 and lines[start - 1].rstrip().endswith('\\'):
            start -= 1
        return '\n'.join(lines[start:idx[0] + 1])

    def _snapshot_fragment(self):
        return self._fragment('steps.weekly_snapshot')

    def _probe(self, tmp_path, fragment, extra_env=None):
        """用一個假的 python3 把收到的 SYNC_RUN_STARTED 寫出來。"""
        import subprocess
        bin_dir = tmp_path / 'bin'
        bin_dir.mkdir(exist_ok=True)
        probe = tmp_path / 'probe.txt'
        fake = bin_dir / 'python3'
        fake.write_text('#!/bin/sh\nprintf "%s" "${SYNC_RUN_STARTED-未設定}" '
                        '> "$PROBE"\n', encoding='utf-8')
        fake.chmod(0o755)
        env = {'PATH': f'{bin_dir}:{os.environ.get("PATH", "")}',
               'RUN_STARTED_ISO': '2026-12-31T10:00:06',
               'LOG_FILE': str(tmp_path / 'log.txt'), 'PROBE': str(probe)}
        env.update(extra_env or {})
        # 原文照抽（要測的就是那幾行本身），只在它是 `if …; then` 的開頭時補上
        # 空的主體與 fi，否則單獨拿出來語法不完整、整段不會執行。
        if fragment.lstrip().startswith('if '):
            fragment += '\n    :\nfi'
        out = subprocess.run(['bash', '-c', fragment], env=env,
                             cwd=str(tmp_path), capture_output=True, text=True,
                             timeout=60)
        return out, probe

    def test_the_weekly_report_also_receives_the_round_boundary(self, tmp_path):
        """🔴 第二輪外部審查的第 5 項：週報內部會**再呼叫一次** save_snapshot()。

        沒有本輪起點的話，它會把前面那次記下來的 registry_fresh 覆寫成「不知道」
        ——那一天的已知失敗狀態就此消失（週一才會發生，所以更難發現）。
        """
        frag = self._fragment('steps.generate_weekly_report')
        out, probe = self._probe(tmp_path, frag)
        assert probe.read_text(encoding='utf-8') == '2026-12-31T10:00:06', out.stderr

    def test_the_snapshot_really_receives_the_round_boundary(self, tmp_path):
        """🔴 第一輪外部審查：原本這條只檢查附近幾行裡有沒有那個變數名

        ——連一句提到它的註解都能滿足。現在**真的把那段 shell 跑起來**，用一個
        假的 python3 把收到的環境變數寫出來，證明值真的傳進去了。
        """
        import subprocess
        bin_dir = tmp_path / 'bin'
        bin_dir.mkdir()
        probe = tmp_path / 'probe.txt'
        fake = bin_dir / 'python3'
        fake.write_text('#!/bin/sh\nprintf "%s" "${SYNC_RUN_STARTED-未設定}" '
                        '> "$PROBE"\n', encoding='utf-8')
        fake.chmod(0o755)
        env = {'PATH': f'{bin_dir}:{os.environ.get("PATH", "")}',
               'RUN_STARTED_ISO': '2026-12-31T10:00:06',
               'LOG_FILE': str(tmp_path / 'log.txt'),
               'PROBE': str(probe)}
        out = subprocess.run(['bash', '-c', self._snapshot_fragment()],
                             env=env, cwd=str(tmp_path), capture_output=True,
                             text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert probe.read_text(encoding='utf-8') == '2026-12-31T10:00:06'

    def test_a_comment_alone_would_not_satisfy_this_guard(self, tmp_path):
        """反向對照：確認上面那條量得到差別，不是怎麼改都會過。"""
        import subprocess
        bin_dir = tmp_path / 'bin'
        bin_dir.mkdir()
        probe = tmp_path / 'probe.txt'
        fake = bin_dir / 'python3'
        fake.write_text('#!/bin/sh\nprintf "%s" "${SYNC_RUN_STARTED-未設定}" '
                        '> "$PROBE"\n', encoding='utf-8')
        fake.chmod(0o755)
        stripped = ('# SYNC_RUN_STARTED 這一行只是註解\n'
                    'python3 -m geobingan_sync.steps.weekly_snapshot --notify '
                    '2>&1 | tee -a "$LOG_FILE" || true')
        env = {'PATH': f'{bin_dir}:{os.environ.get("PATH", "")}',
               'RUN_STARTED_ISO': '2026-12-31T10:00:06',
               'LOG_FILE': str(tmp_path / 'log.txt'), 'PROBE': str(probe)}
        subprocess.run(['bash', '-c', stripped], env=env, cwd=str(tmp_path),
                       capture_output=True, text=True, timeout=60)
        assert probe.read_text(encoding='utf-8') == '未設定'

    def test_the_global_export_still_happens_only_at_the_end(self):
        """0040號那本帳（Q-195）吃同一個環境變數，所以刻意不全域提早 export。"""
        src = self.SHELL.read_text(encoding='utf-8')
        assert src.count('export SYNC_RUN_STARTED') == 1

    def test_the_step_is_run_as_a_module_so_main_is_used(self):
        src = self.SHELL.read_text(encoding='utf-8')
        assert 'python3 -m geobingan_sync.steps.match_permits' in src


class TestTheWeeklyReportPdf:
    """週報 PDF 是第五個出口（🔴 第二輪外部審查的第 5 項）。

    那張趨勢小表裡的「警戒」來自 registry，其餘三格來自 mapping。原本直接印
    箭頭，於是步驟 2.5 失敗時 PDF 上會印一個「警戒 0」——跟快照當初印
    「→ 不變」是同一種謊，只是換了一個出口，而且這個出口會上傳到 ClickUp。
    """

    STATS = {'period_end': '2026-12-31', 'period_start': '2026-12-24',
             'report_date': '2026-12-31', 'statuses': {}, 'total': 634,
             'total_ai': 10, 'total_pdfs': 44402, 'updated': [],
             'danger_alerts': [], 'warning_alerts': []}
    TREND = {'total_change': 0, 'pdfs_change': 21, 'ai_change': 0,
             'named_change': 0, 'alerts_change': 0, 'new_permits': [],
             'period': 'p', 'prev_registry_fresh': True}

    def _cell(self, state, prev=True):
        import re
        from geobingan_sync.steps.generate_weekly_report import generate_html
        html = generate_html(dict(self.STATS, registry_fresh=state,
                                  trend=dict(self.TREND, registry_fresh=state,
                                             prev_registry_fresh=prev)),
                             'sync')
        m = re.search(r'警戒 (.{0,80}?)</td>', html)
        assert m, '找不到警戒那一格'
        return m.group(1)

    def test_a_stale_registry_does_not_print_a_zero(self):
        assert '未更新' in self._cell(False)
        assert '>0<' not in self._cell(False)

    def test_an_unknown_state_does_not_print_a_zero(self):
        assert '更新狀態未取得' in self._cell('unwritten')
        assert '更新狀態未取得' in self._cell(None)

    def test_a_fresh_registry_prints_the_number(self):
        assert '>0<' in self._cell(True)

    def _cards(self, state, with_trend=True):
        import re
        from geobingan_sync.steps.generate_weekly_report import generate_html
        stats = dict(self.STATS, registry_fresh=state)
        if with_trend:
            stats['trend'] = dict(self.TREND, registry_fresh=state,
                                  prev_registry_fresh=True)
        html = generate_html(stats, 'sync')
        return re.findall(r'<div class="num">([^<]*)</div><div class="label">'
                          r'(🔴 行動值|⚠️ 警戒值)', html), html

    def test_the_big_alert_cards_do_not_print_a_stale_zero(self):
        """🔴 第三輪外部審查的第 5 項：趨勢那一格修好了，**卡片還在說謊。**

        那兩個數字比趨勢醒目得多，而且整份 PDF 會上傳到 ClickUp：步驟 2.5 失敗、
        registry 裡本來就沒有警戒時，卡片會印「🔴 行動值 0」「⚠️ 警戒值 0」，
        讀的人會當成「本週沒有任何超標」。
        """
        cards, html = self._cards(False)
        assert [n for n, _ in cards] == ['—', '—']
        assert '沿用上一輪、不是現況' in html

    def test_the_cards_are_guarded_even_without_a_trend(self):
        """沒有前一份快照時 trend 是 None，卡片照樣會印數字——所以新鮮度要

        獨立於 trend 傳下去（這就是為什麼 stats 自己帶一份）。
        """
        cards, html = self._cards(False, with_trend=False)
        assert [n for n, _ in cards] == ['—', '—']
        assert '沿用上一輪、不是現況' in html

    def test_a_fresh_round_prints_the_real_numbers(self):
        cards, html = self._cards(True)
        assert [n for n, _ in cards] == ['0', '0']
        assert '沿用上一輪' not in html

    def test_a_stale_baseline_is_not_rendered_as_a_change(self):
        """🔴 第四輪外部審查的第 7 項：趨勢是相減，**兩端都要新鮮**。

        文字版第三輪就改了，PDF 這一側還在只看今天這一端——同樣的輸入，文字說
        「基準不可用」，PDF 卻印「警戒 0」。
        """
        cell = self._cell(True, prev=False)
        assert '未更新（基準那一輪沒重建）' in cell
        assert '>0<' not in cell

    def test_the_alert_sections_stop_demanding_immediate_action(self):
        """🔴 第四輪外部審查的第 10 項：卡片變成「—」了，標題還在催人處理。

        清單本身是上一輪的舊資料，標題卻寫著「需立即評估」「持續監控」——卡片
        旁那句註說的是「數字」，不涵蓋這兩段清單。
        """
        import re
        from geobingan_sync.steps.generate_weekly_report import generate_html
        stats = dict(self.STATS, registry_fresh=False,
                     danger_alerts=[{'permit': '114建字第0001號', 'name': 'A',
                                     'details': ['x 超過行動值'],
                                     'date': '2026-12-20'}],
                     warning_alerts=[{'permit': '114建字第0002號', 'name': 'B',
                                      'details': ['y 超過警戒值'],
                                      'date': '2026-12-20'}])
        html = generate_html(stats, 'sync')
        assert '需立即評估' not in html
        assert '持續監控' not in html
        assert html.count('上一輪的清單') == 2
        assert '舊資料' in html

    def test_a_fresh_round_keeps_the_action_headings(self):
        """反向對照：資料是新的時候，標題照常要求處理。"""
        from geobingan_sync.steps.generate_weekly_report import generate_html
        stats = dict(self.STATS, registry_fresh=True,
                     danger_alerts=[{'permit': '114建字第0001號', 'name': 'A',
                                     'details': ['x 超過行動值'],
                                     'date': '2026-12-20'}])
        html = generate_html(stats, 'sync')
        assert '需立即評估' in html
        assert '上一輪的清單' not in html

    def test_the_clickup_summary_carries_the_same_caveat(self):
        """上傳到 ClickUp 的摘要也是一個出口（它不含 PDF 裡那句註）。"""
        from geobingan_sync.steps.generate_weekly_report import registry_caveat
        assert registry_caveat(True) == ''
        assert '沿用上一輪、不是現況' in registry_caveat(False)
        assert '未取得' in registry_caveat(None)
        assert '未取得' in registry_caveat('unwritten')

    def test_the_mapping_sourced_cells_are_untouched(self):
        import re
        from geobingan_sync.steps.generate_weekly_report import generate_html
        html = generate_html(dict(self.STATS,
                                  trend=dict(self.TREND, registry_fresh=False)),
                             'sync')
        assert re.search(r'雲端 <span[^>]*>\+21</span>', html)
        assert '建案 <span' in html


class TestTheDecemberThirtyFirstIncident:
    """把那天四個失聲的出口一次驗完（回歸網）。"""

    def test_all_four_outlets_now_speak(self, monkeypatch, reg_path, tmp_path):
        from geobingan_sync.steps import match_permits, weekly_snapshot
        monkeypatch.setattr(step_results, '_BASE', str(tmp_path))
        # 本輪起點要用**真實時鐘**往回推：這一支跑的是真正的 `main()`，結果檔的
        # `generated_at` 是真時鐘寫的，而 `step_results.read()` 會把「本輪開始之前
        # 寫的」當成不算數（那條規則是對的——沿用上一輪的檔會把舊數字報成今天的）。
        # 寫死 10:16 等於帶了一個時區假設：CI 跑在 UTC，真時鐘是 04:37，比 10:16
        # 早，整筆結果就被判定成「未取得」。本機 +08 看不到這件事。
        monkeypatch.setenv('SYNC_RUN_STARTED',
                           (datetime.now() - timedelta(minutes=5)).isoformat())
        _publish(reg_path, V1, permits=634, named=512)
        import geobingan_sync.city_config as cc
        monkeypatch.setattr(cc, 'get_cities_for_cli', lambda arg: [{'id': 'taipei'}])

        def read_timeout(city=None):
            raise RuntimeError('ReadTimeout: HTTPSConnectionPool(host='
                               "'riskmap.today', port=443)")
        monkeypatch.setattr(match_permits, 'build_registry', read_timeout)

        # 第一輪失敗
        assert match_permits.main([]) == 1
        result = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))

        # 出口 1：結果檔
        assert result['ok'] is False and result['consecutive_failures'] == 1
        # 出口 2：執行摘要
        line = format_match_line(result)
        assert line.startswith('比對: ❌ 未更新（RuntimeError: ReadTimeout')
        assert 'riskmap.today' in line
        # 出口 3：快照趨勢不再說「不變」
        assert weekly_snapshot._registry_fresh_this_round() is False
        diff = {'period': 'p', 'total_change': 0, 'pdfs_change': 21,
                'ai_change': 0, 'named_change': 0, 'alerts_change': 0,
                'new_permits': [], 'registry_fresh': False}
        assert '名稱覆蓋：未更新' in weekly_snapshot.format_diff(diff)
        # 出口 4：健檢（單輪仍綠，第二輪才轉 ⚠️）
        assert health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))[0] == 'ok'

        # 第二輪也失敗 → 健檢轉 ⚠️
        assert match_permits.main([]) == 1
        again = step_results.read_carryover(step_results.MATCH, base=str(tmp_path))
        assert again['consecutive_failures'] == 2
        status, msg = health_check.check_name_registry(
            registry_path=str(reg_path), result_base=str(tmp_path))
        assert status == 'warning' and '連續 2 輪' in msg
