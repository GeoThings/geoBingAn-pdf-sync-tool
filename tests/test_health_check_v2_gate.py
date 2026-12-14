"""v2（riskmap.today）不可用時，健檢要「不查」，不是每天報一次查不到。

2026-10-31 到 11-09 連續 10 天，健檢每天印一次
`解析積壓檢查失敗: 401 Client Error: Unauthorized`——因為 refresh token 在
10/30 18:03 到期，換不到 JWT。那既不是「積壓正常」也不是「積壓出事」，是
**量不到**。同一段時間真正該被看到的新訊號（未支援來源 42 案、其中 4 案近
14 天新增）排在三盞永久亮著的燈後面——這就是永久紅燈的代價。

這一檔釘住三件事：
  1. 「不再檢查」不可以被寫成「已恢復」——後者是斷言問題解決了。
  2. 「網路就緒」只由**告警通道**決定。
  3. `check_token` **刻意不閘門**：它是閘門自己的輸入，把它關掉等於把唯一還能
     動手的那盞燈關掉。

**2026-12-14 更新**：`SKIP` 唯一的生產者「解析積壓」已經隨 v2 一起拿掉
（slayer 於 ClickUp z956jf7zrd 指名），所以驗「它會回 SKIP」的那一組測試跟著
移除。`SKIP` 的**語意與渲染**仍然驗——那是共用基礎設施，而「量不到」這個狀態
一定會再出現（下一次是「JWT Token」退場的時候）。

同時移除的還有「被檢查對象」那一群 host：健檢不再對 v2 發任何請求，就沒有東西
要等它的 DNS。代價記在這裡，不要之後重新發明：**拿掉「API 連線」之後，
pdf-sync 不再有任何地方能分辨「v2 關站了」和「只是 token 過期」**——
2026-11-09 就是靠那一項才查出報告停更 10 天的真因是沒換 token、不是關站。
關站之後這個分辨沒有意義，關站之前有；是 slayer 選擇不要那個訊號。
"""
import base64
import json
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import health_check
from geobingan_sync.alert_state import AlertState, format_events, plan_alerts

T0 = datetime(2026, 11, 9, 8, 0)
REASON = 'riskmap token expired（已過期 9.6 天）；riskmap.today 即將關閉，見 ClickUp z956jf7zrd'


def _state(tmp_path):
    return AlertState(path=tmp_path / 'alert_state.json', namespace='healthcheck')


class _Send:
    def __init__(self, ok=True):
        self.ok, self.calls = ok, []

    def __call__(self, title, body, needs_attention):
        self.calls.append((title, body, needs_attention))
        return self.ok


def _token(payload_obj):
    p = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).decode().rstrip('=')
    return 'eyJhbGciOiJIUzI1NiJ9.' + p + '.sig'


def _explode(*a, **kw):
    raise AssertionError('v2 不可用時不應該發出任何請求')


# ---------- 1. SKIP 這個狀態本身 ----------

class TestSkipIsAThirdState:
    """生產者退場了，狀態還在。`skip` 不可以被當成 ok，也不可以被當成問題。"""

    def test_skip_is_neither_ok_nor_a_problem(self):
        assert health_check.SKIP not in ('ok', 'warning', 'error')

    def test_no_check_produces_skip_right_now(self):
        """釘住現況：目前沒有任何檢查會回 SKIP（唯一的生產者已隨 v2 移除）。

        這支會在「下一個量不到的檢查」被加進來時失敗——那時候請改成列出它，
        而不是把它刪掉：這一檔其餘的斷言全是為了那一刻而留的。

        **用原始碼判斷，不是把每支檢查叫起來跑**（2026-12-14 審查）：後者會在
        測試期 shell out 跑 `launchctl`、讀本機 `.env`、讀 CWD 的 `./state/`，
        結果取決於本機狀態——而這一檔問的是「程式碼裡還有沒有 SKIP 的生產者」。
        """
        import ast
        tree = ast.parse(open(health_check.__file__, encoding='utf-8').read())
        registered = {fn.__name__ for _name, fn in health_check.DEFAULT_CHECKS
                      if hasattr(fn, '__name__')}
        produced = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef) or node.name not in registered:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Name) and sub.id == 'SKIP':
                    produced.append(node.name)
                    break
        assert produced == [], f'有檢查會回 SKIP：{produced}——請更新這一檔的說明'


# ---------- 2. 「不再檢查」不是「已恢復」 ----------

class TestAStoppedCheckIsNotARecovery:

    def test_a_skipped_check_is_not_an_issue_and_is_not_notified(self, tmp_path):
        send = _Send()
        issues, events = health_check.run_health_check(
            checks=[('解析積壓', lambda: (health_check.SKIP, REASON))],
            notify=True, alert_state=_state(tmp_path), now=T0, send=send, network_wait=False)
        assert issues == [] and events == []
        assert send.calls == [], '刻意沒查不該發通知'

    def test_it_is_still_visible_in_the_report(self, tmp_path, capsys):
        health_check.run_health_check(
            checks=[('解析積壓', lambda: (health_check.SKIP, REASON))],
            notify=False, alert_state=_state(tmp_path), now=T0)
        out = capsys.readouterr().out
        assert '⏭️' in out and REASON in out, '不算問題 ≠ 藏起來'
        assert '1 項沒有檢查' in out and '解析積壓' in out.split('=' * 50)[-1], \
            '摘要也要數出來、點名是哪一項'

    def test_the_summary_never_claims_everything_passed_when_something_was_skipped(
            self, tmp_path, capsys):
        """沒查過的不算通過。（PR #127 review 的 minor：只有 ok／SKIP 時仍印「所有檢查通過」）"""
        health_check.run_health_check(
            checks=[('磁碟空間', lambda: ('ok', '20 GB 可用')),
                    ('解析積壓', lambda: (health_check.SKIP, REASON))],
            notify=False, alert_state=_state(tmp_path), now=T0)
        out = capsys.readouterr().out
        assert '所有檢查通過' not in out, '有項目沒跑就不可以宣稱全部通過'
        assert '已執行的檢查都沒有異常' in out
        assert '解析積壓' in out.split('=' * 50)[-1], '摘要要點名是哪幾項沒查'

    def test_the_summary_still_says_everything_passed_when_nothing_was_skipped(
            self, tmp_path, capsys):
        """反方向的對照：真的全部查過且沒事，那句話是真的，不可以被新寫法蓋掉。"""
        health_check.run_health_check(
            checks=[('磁碟空間', lambda: ('ok', '20 GB 可用'))],
            notify=False, alert_state=_state(tmp_path), now=T0)
        assert '所有檢查通過' in capsys.readouterr().out

    def test_a_skipped_check_does_not_dilute_the_problems_beside_it(self, tmp_path, capsys):
        """正式環境明天真正會走的那條路：**有問題、同時有一項被略過**。

        11/09 的實際燈號是 JWT ❌、上傳暫停 ❌、同步狀態 ⚠️、未支援來源 ⚠️，
        而解析積壓會被略過。這條路不走 `elif skipped` 那個分支，所以前面兩支
        測試都釘不到它——而它才是排程每天走的那一條。

        要釘住三件事：問題數不被略過的那項污染、略過的那項仍然看得見、
        而且**不會**被當成問題送進通知。
        """
        send = _Send()
        issues, _events = health_check.run_health_check(
            checks=[('JWT Token', lambda: ('error', 'Refresh Token 已過期 9.6 天')),
                    ('上傳暫停', lambda: ('error', '上傳已暫停 37.9 天')),
                    ('同步狀態', lambda: ('warning', '上次同步只完成一部分')),
                    ('未支援來源', lambda: ('warning', '42 案來源接不到')),
                    ('解析積壓', lambda: (health_check.SKIP, REASON))],
            notify=True, alert_state=_state(tmp_path), now=T0, send=send,
            network_wait=False)
        out = capsys.readouterr().out

        assert len(issues) == 4, '略過的那一項不可以被算進問題數'
        assert not any('解析積壓' in i for i in issues)
        assert '4 個問題需要關注' in out
        assert '所有檢查通過' not in out and '已執行的檢查都沒有異常' not in out, \
            '有問題時不可以講成沒事'

        tail = out.split('=' * 50)[-1]
        assert '1 項沒有檢查' in tail and '解析積壓' in tail, '有問題時也要看得到略過了什麼'

        assert len(send.calls) == 1
        _title, body, needs_attention = send.calls[0]
        assert needs_attention is True, '有 error 就要打擾人'
        assert '解析積壓' not in body, '沒查過的不該出現在告警裡（它不是問題也不是恢復）'
        for name in ('JWT Token', '上傳暫停', '同步狀態', '未支援來源'):
            assert name in body

    def test_a_light_that_was_on_is_closed_as_not_checked(self, tmp_path):
        st = _state(tmp_path)
        st.process({'解析積壓': ('warning', '401 Unauthorized')}, send=_Send(), now=T0)
        send = _Send()
        health_check.run_health_check(
            checks=[('解析積壓', lambda: (health_check.SKIP, REASON))],
            notify=True, alert_state=st, now=T0 + timedelta(days=1), send=send,
            network_wait=False)
        assert len(send.calls) == 1
        title, body, _ = send.calls[0]
        assert '不再檢查：解析積壓' in body and REASON in body
        assert '已恢復' not in body, '它不是好了，是我們不再問了'
        assert '不再檢查' in title and '已恢復' not in title

    def test_a_real_recovery_still_says_recovered(self, tmp_path):
        """反方向的對照：真的好了就要說「已恢復」，不可以被新寫法蓋掉。"""
        st = _state(tmp_path)
        st.process({'解析積壓': ('warning', '401 Unauthorized')}, send=_Send(), now=T0)
        send = _Send()
        health_check.run_health_check(
            checks=[('解析積壓', lambda: ('ok', '近期解析佇列正常'))],
            notify=True, alert_state=st, now=T0 + timedelta(days=1), send=send,
            network_wait=False)
        _title, body, _ = send.calls[0]
        assert '已恢復：解析積壓' in body and '不再檢查' not in body

    def test_the_closing_notice_is_sent_once(self, tmp_path):
        st = _state(tmp_path)
        st.process({'解析積壓': ('warning', '401')}, send=_Send(), now=T0)
        send = _Send()
        for day in (1, 2, 3):
            health_check.run_health_check(
                checks=[('解析積壓', lambda: (health_check.SKIP, REASON))],
                notify=True, alert_state=st, now=T0 + timedelta(days=day), send=send,
                network_wait=False)
        assert len(send.calls) == 1, '關燈只需要講一次'

    def test_plan_alerts_keeps_recovery_and_stop_apart(self):
        prev = {'甲': {'level': 'warning', 'message': 'x', 'first_seen': T0.isoformat(),
                       'last_sent': T0.isoformat(), 'last_seen': T0.isoformat()},
                '乙': {'level': 'error', 'message': 'y', 'first_seen': T0.isoformat(),
                       'last_sent': T0.isoformat(), 'last_seen': T0.isoformat()}}
        events, _ = plan_alerts(prev, {}, T0, skipped={'乙': '量不到'})
        by_key = {e.key: e for e in events}
        assert by_key['甲'].note == '' and by_key['乙'].note == '量不到'
        _title, body, needs_attention = format_events(events, T0)
        assert '已恢復：甲' in body and '不再檢查：乙（量不到）' in body
        assert needs_attention is True, 'error 那一盞被關掉要讓人知道一次'


# ---------- 3. 網路就緒只看告警通道 ----------

class TestReadinessIsAboutTheAlertChannelsOnly:
    """2026-11-09 分成兩群，2026-12-14 只剩通道這一群（v2 的檢查都拿掉了）。"""

    def test_readiness_is_decided_per_host_not_by_the_list_containing_one(self, monkeypatch):
        """逐 host 判斷，不是「清單裡有 clickup 就算就緒」。"""
        monkeypatch.setattr(health_check, 'alert_channel_hosts',
                            lambda: ['api.clickup.com', 'smtp.example.com'])
        dead = {'smtp.example.com'}

        def fake_wait(hosts, timeout=0):
            unresolved = [h for h in hosts if h in dead]
            return (not unresolved), unresolved

        ready, unresolved = health_check.wait_for_alert_network(wait=fake_wait)
        assert ready is False and unresolved == ['smtp.example.com']

    def test_an_unreachable_channel_still_fails_readiness(self, monkeypatch):
        monkeypatch.setattr(health_check, 'alert_channel_hosts', lambda: ['api.clickup.com'])
        ready, unresolved = health_check.wait_for_alert_network(
            wait=lambda hosts, timeout=0: (False, list(hosts)))
        assert ready is False and unresolved == ['api.clickup.com']

    def test_the_channels_get_the_whole_budget(self, monkeypatch):
        monkeypatch.setattr(health_check, 'alert_channel_hosts', lambda: ['api.clickup.com'])
        seen = []
        health_check.wait_for_alert_network(
            timeout=90.0,
            wait=lambda hosts, timeout=0: (seen.append((tuple(hosts), timeout)), (True, []))[1])
        assert seen == [(('api.clickup.com',), 90.0)]

    def test_v2_is_not_waited_for_at_all(self, monkeypatch):
        """關站後那台主機永遠解不到；健檢已經不打它，就不該再為它等 DNS。

        釘的是「不會被重新加回來」：只要有人再把被檢查對象塞進等待清單，
        這支就會看到一個不是告警通道的 host。
        """
        monkeypatch.setattr(health_check, 'alert_channel_hosts', lambda: ['api.clickup.com'])
        seen = []
        health_check.wait_for_alert_network(
            wait=lambda hosts, timeout=0: (seen.append(list(hosts)), (True, []))[1])
        waited = [h for group in seen for h in group]
        assert waited == ['api.clickup.com']
        assert not any('riskmap' in h for h in waited)

    def test_an_explicit_host_list_keeps_the_old_meaning(self):
        ready, unresolved = health_check.wait_for_alert_network(
            timeout=1.0, hosts=['nope.invalid'],
            wait=lambda hosts, timeout=0: (False, list(hosts)))
        assert ready is False and unresolved == ['nope.invalid']

    def test_alert_hosts_is_the_channels(self, monkeypatch):
        monkeypatch.setattr(health_check, 'alert_channel_hosts', lambda: ['api.clickup.com'])
        assert health_check.alert_hosts() == ['api.clickup.com']

    def test_nothing_to_wait_for_is_ready(self, monkeypatch):
        monkeypatch.setattr(health_check, 'alert_channel_hosts', lambda: [])
        assert health_check.wait_for_alert_network(wait=_explode) == (True, [])


# ---------- 4. 刻意不閘門的反例 ----------

class TestTheChecksThatMustNeverBeGated:
    """閘門開太大的反例。理由寫在各支，不是漏掉。

    2026-12-14：原本還有「API 連線」與「上傳暫停／解析預算」兩支反例，
    那三項檢查都已移除（見模組說明）。
    """

    def test_the_token_check_is_never_gated_by_the_token_being_dead(self, monkeypatch):
        """閘門自己的輸入就是 token 狀態。把這盞燈關掉，就沒有人會去換 token 了。"""
        import geobingan_sync.v2_guard as guard
        monkeypatch.setattr(guard, 'v2_unusable_reason', lambda *a, **k: REASON)
        monkeypatch.setenv('REFRESH_TOKEN', _token({'exp': 1_700_000_000}))
        level, msg = health_check.check_token()
        assert level == 'error' and health_check.SKIP != level
        assert '重新登入' in msg, '唯一還能動手的那盞燈要留著，而且要說怎麼動手'


# ---------- 5. 退場的檢查要關成「不再檢查」 ----------

class TestARetiredCheckIsNotARecovery:
    """🔴 2026-12-14 兩輪審查都抓到，而且抓在本檔第 2 節自稱釘住的那條上。

    把一項檢查從 `DEFAULT_CHECKS` 拿掉，只是讓它不再出現在 `current` 裡，而
    `plan_alerts` 對「上一輪有、這一輪沒有」的 key 一律發 `resolved`。於是升級後
    第一輪會貼「✅ 已恢復：上傳暫停」並且 @ 人——而 `.pause_upload` 還在。
    """

    def _state_with(self, tmp_path, keys):
        import json
        from geobingan_sync.alert_state import AlertState
        p = tmp_path / 'alert_state_healthcheck.json'
        p.write_text(json.dumps({
            k: {'level': 'error', 'message': f'{k} 的舊訊息',
                'first_seen': '2026-10-03T08:12:21', 'last_sent': '2026-12-10T08:10:53',
                'last_seen': '2026-12-14T08:13:39'} for k in keys
        }), encoding='utf-8')
        return AlertState(path=p, namespace='healthcheck')

    def test_a_retired_check_closes_as_not_checked(self, tmp_path, capsys):
        st = self._state_with(tmp_path, ['上傳暫停'])
        issues, events = health_check.run_health_check(
            checks=[('假檢查', lambda: ('ok', '好'))], notify=False,
            alert_state=st, now=T0, network_wait=False)
        resolved = [e for e in events if e.kind == 'resolved']
        assert len(resolved) == 1 and resolved[0].key == '上傳暫停'
        assert resolved[0].note, '沒有理由的 resolved 會被印成「✅ 已恢復」'
        assert '已退場' in resolved[0].note

    def test_the_message_says_not_checked_not_recovered(self, tmp_path):
        from geobingan_sync.alert_state import format_events
        st = self._state_with(tmp_path, ['上傳暫停'])
        _issues, events = health_check.run_health_check(
            checks=[('假檢查', lambda: ('ok', '好'))], notify=False,
            alert_state=st, now=T0, network_wait=False)
        title, body, _needs = format_events(events, T0)
        assert '已恢復' not in body and '已恢復' not in title
        assert '不再檢查：上傳暫停' in body

    def test_every_retired_check_has_a_reason(self):
        assert health_check.RETIRED_CHECKS, '退場清單空了，關燈的路就斷了'
        for name, reason in health_check.RETIRED_CHECKS.items():
            assert reason and 'v2' in reason, f'{name} 的理由要說清楚為什麼不再檢查'

    def test_a_retired_check_is_not_announced_forever(self, tmp_path, capsys):
        """舊狀態裡沒有它了就不要再印 ⏭️——否則又變成永遠亮著的燈。"""
        st = self._state_with(tmp_path, [])          # 關過一次之後的狀態
        health_check.run_health_check(
            checks=[('假檢查', lambda: ('ok', '好'))], notify=False,
            alert_state=st, now=T0, network_wait=False)
        out = capsys.readouterr().out
        assert '上傳暫停' not in out
        assert '所有檢查通過' in out, '沒有東西沒查到，就不該說「已執行的檢查」'

    def test_a_retired_name_added_back_is_left_alone(self, tmp_path, capsys):
        """萬一哪天又把它加回 DEFAULT_CHECKS，退場清單不可以蓋掉真的檢查結果。"""
        st = self._state_with(tmp_path, ['上傳暫停'])
        issues, events = health_check.run_health_check(
            checks=[('上傳暫停', lambda: ('error', '真的又在量了'))], notify=False,
            alert_state=st, now=T0, network_wait=False)
        out = capsys.readouterr().out
        assert '真的又在量了' in out
        assert '已退場' not in out
        assert [e.kind for e in events if e.key == '上傳暫停'] != ['resolved']
