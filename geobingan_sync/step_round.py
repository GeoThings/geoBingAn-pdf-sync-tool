"""「這一輪到底有沒有更新那份產物」——兩個降級步驟共用同一份帳本。

## 為什麼要這一層（2026-12-31，Q-226）

步驟 1.5（雲端硬碟清單）和步驟 2.5（建案名稱比對）是同一種形狀的步驟：**刻意
不拖垮整輪**。1.5 逾時了，報告照樣進雲端硬碟；2.5 逾時了，列管表照樣沿用現有
registry。降級本身是對的，錯的是降級之後沒有人知道——

- 2026-12-24 步驟 1.5 第一次逾時，摘要只印「狀態: ✅ 成功」，要翻日誌第 1026 行
  才看得到（`pdf-sync/Z-1228-1` 就是為這件事做的）。
- 2026-12-31 步驟 2.5 因 `riskmap.today` 兩次 ReadTimeout 失敗，`permit_registry.json`
  停在 12/29，而整輪仍記 `success`、健檢完全沒有這一項、快照趨勢還印
  「名稱覆蓋：→ 不變」——那個「不變」是資料沒更新造成的假安心（Q-226）。

兩邊要記的帳一模一樣，差別只在「產物的版本」從哪裡讀。所以帳本只有一份：
**複製第二份的結果一定是兩份慢慢漂開，而且漂掉不會有人知道**，那正是本專案
一再踩到的無聲錯誤（見 `step_results` 檔頭那三個 grep 計數）。

## 這本帳在數什麼

數的是「**確認沒有產出新版本**的輪次」。版本是產物自己的值（清單是它的
`last_scan`、registry 是全部 entry 的 `max(updated_at)`），牆鐘完全不參與判斷：
連假時牆鐘會讓相對判準整段凍結，那就是 Z-1228-1 要修的病。

下面每一條規則都標了它是哪一輪外部審查打出來的，**不要在沒有反例的情況下改動**
——每一條都對應一個實際重現過的假告警或漏報。
"""
import os
import subprocess


#: 讀不到版本時用的哨兵。`None` 不行：那同時代表「確認沒有版本」和「問不出來」，
#: 第五輪外部審查實測過這兩者混用會把真的連續失敗洗掉（詳見 `resolve_version`）。
class _Unknown:
    def __repr__(self):                                            # pragma: no cover
        return '<UNKNOWN_VERSION>'


UNKNOWN_VERSION = _Unknown()

#: 原因字串會直接進健檢告警與執行摘要，所以不讓整段 traceback 或換行跑進去。
REASON_MAX = 160


def short_reason(text, limit: int = REASON_MAX) -> str:
    one_line = ' '.join(str(text).split())
    if len(one_line) > limit:
        return one_line[:limit - 1] + '…'
    return one_line


def is_zombie(pid: int) -> bool:
    """那個 PID 是不是已經退出、只是還沒被父行程回收（zombie）。

    macOS 沒有 /proc，所以問 `ps`。問不出來就回 False（當它還活著）——那是
    安全的方向：寧可晚一輪認定，也不要把還在工作的輪次判成失敗。

    🔴 第五輪外部審查：原本「沒有 stdout 就當它結束了」。可是本機實測
    `ps -o state= -p <不存在的 PID>` 正是 rc=1 ＋ 空輸出，而 ps 因權限或不支援
    參數而失敗時**長得一模一樣**——於是查詢失敗會把還在工作的那一輪算成失敗
    （注入 rc=1、stderr='operation not permitted' 已重現）。用再問一次 kill 來
    分辨：行程真的不在了才算結束，問不出來就保守地當它還在跑。
    """
    try:
        out = subprocess.run(['ps', '-o', 'state=', '-p', str(pid)],
                             capture_output=True, text=True, timeout=5)
    except Exception:                                               # noqa: BLE001
        return False
    state = (out.stdout or '').strip()
    if out.returncode != 0 or not state:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True               # 它真的在這兩步之間消失了
        except OSError:
            pass
        return False
    # 本機實測：活著是 rc=0 ＋ 'S'，zombie 是 rc=0 ＋ 'Z'，回收後是 rc=1 ＋ 空。
    return state[0].upper() == 'Z'


def round_is_over(prev: dict) -> bool:
    """上一筆 `pending` 的那一輪，真的已經結束了嗎？

    🔴 第三輪外部審查：原本「看到 pending 就當它失敗」。可是排程那一輪還在跑、
    有人又手動跑一次 CLI 的時候，後者會把**還在工作中**的前者判成失敗——已失敗
    2 輪時這會直接寫成 3，健檢報出假的 error。「看到 pending」只有在**確定那個
    行程已經終止**時才能推出失敗，所以紀錄裡帶著寫它的 PID，這裡去問一下。

    PID 不在紀錄裡（舊版寫的）就只能沿用舊行為——當它已經結束。重開機後 PID
    被別的程式重用時會誤判成「還在跑」而少算一輪，那是安全的方向（寧可晚亮）。

    🔴 第四輪外部審查：`os.kill(pid, 0)` 成功**不代表那個行程還活著**——已經
    退出、但父行程還沒 `wait()` 回收的 zombie 也會成功（以真實子行程重現）。
    工作逾時死掉卻還沒被回收時，下一輪會以為它還在跑，不計前一輪的失敗，然後用
    自己的 PID 蓋掉唯一那筆 pending——前一輪之後就算被回收也補不回來了。
    """
    pid = prev.get('pid')
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return True
    if pid == os.getpid():
        return False                  # 就是自己這一輪，當然還沒結束
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True                   # 行程不在了＝那一輪沒跑完就死了
    except PermissionError:
        return False                  # 還在，只是不是我們能訊號的
    except OSError:
        return True
    return is_zombie(pid)


class RoundLedger:
    """一個降級步驟的輪次帳本。

    `version_field`／`known_field` 刻意可設定，不統一改名：步驟 1.5 的結果檔
    **已經在正式環境裡**（2026-12-31 10:07 首次產生，欄位是 `inventory_scan`／
    `scan_known`）。把欄位改名等於讓新版讀不到舊帳，連續次數會在升級那一刻悄悄
    歸零——又是一次無聲的錯。
    """

    def __init__(self, step: str, version_field: str, known_field: str,
                 read_version, label: str, lamp: str,
                 reason_max: int = REASON_MAX, zero_requires_ok: bool = False):
        self.step = step
        self.version_field = version_field
        self.known_field = known_field
        self._read_version = read_version
        self.label = label            # 例如「步驟 1.5」，只用在訊息裡
        self.lamp = lamp              # 對應的健檢項目名稱，只用在訊息裡
        self.reason_max = reason_max
        # 🔴 第一輪外部審查（Q-226）：產物由**多次寫入**組成的步驟要設 True。
        # 步驟 1.5 的產物是一次原子發布，所以「版本前進了」本身就是「這一輪確實
        # 發布過」的證據，與呼叫端自稱成功與否無關（維持 False＝原本的語意）。
        # 步驟 2.5 不是：`main()` 是 `for city in cities: build_registry(city)`，
        # 每個城市各存一次檔。城市 A 存完、城市 B 拋例外時版本已經前進，於是
        # `record_result(False)` 會把連續失敗寫成 0——B 的名稱一直是舊的，摘要每輪
        # 都報失敗，健檢卻永遠綠燈。設 True 之後，失敗的那一輪不論版本有沒有動
        # 都不歸零（只有「確認發布」＋「這一步自己說成功」同時成立才歸零）。
        self.zero_requires_ok = zero_requires_ok

    # ── 讀 ────────────────────────────────────────────────────────────────
    def previous(self, base: str = None) -> dict:
        from geobingan_sync import step_results
        prev = step_results.read_carryover(self.step, base=base)
        return prev if isinstance(prev, dict) else {}

    def resolve_version(self, version, prev: dict):
        """把這一輪讀到的版本和前一筆記的合併成 `(要存的值, 是不是確定的)`。

        🔴 第五輪外部審查：版本欄位原本用 `null` 同時代表「確認沒有版本」和
        「問不出來」。觸發序列：升級後還沒有結果檔、既有產物 S 剛好讀不到版本 →
        連失敗兩輪 → 存成 `版本: null, consecutive_failures: 2` → 產物恢復可讀、
        **仍然是 S** → 下一輪因為 `None != S` 而歸零（實測 2 → 0）。期間根本沒有
        產出新版本。所以「確不確定」要自己佔一個欄位。
        """
        if version is not UNKNOWN_VERSION:
            return version, True                   # 讀到了，或確認不存在
        return prev.get(self.version_field), \
            bool(prev.get(self.known_field, True)) and self.version_field in prev

    def concluded_failures(self, prev: dict, version) -> int:
        """到目前為止，**已經有結論**的連續失敗輪數。

        * 上一筆還掛著 `pending`、而且那個行程已經結束＝那一輪沒跑完＝它也沒更新
          產物，要算進去（還在跑的不算，見 `round_is_over`）；
        * 只有在**兩邊的版本都確定、而且不一樣**時才歸零——那代表中間有人成功
          產出過，連續斷了。讀不出版本時不歸零：那是「不知道」，不是「變了」。

        🔴 第二輪審查的第 1 項是少了歸零這半（成功寫了產物卻沒來得及收尾，下一輪
        從舊計數繼續加，「實際只失敗 1 輪」被報成「連續 4 輪」）；🔴 第三輪審查的
        第 1 項則是歸零條件太寬（讀檔失敗被當成版本變動，把真的連續失敗洗掉）。
        """
        fails = prev.get('consecutive_failures')
        if not isinstance(fails, int) or isinstance(fails, bool) or fails < 0:
            fails = 0
        if (prev and isinstance(version, str) and version
                and not prev.get(self.known_field, True)
                # 🔴 第二輪外部審查的第 3 項：這條 `return 0` 排在「回頭認定被殺掉
                # 那一輪」和 `zero_requires_ok` 之前，所以對產物由多次寫入組成的
                # 步驟，它會把**明確記下來的失敗**也一起丟掉：部署後版本一開始
                # 讀不出來（version_known=False），累積了 2 輪失敗，再一輪發布完
                # 城市 A 就被殺掉——下一輪開頭這裡直接回 0，兩輪失敗加那一輪全部
                # 消失。對這種步驟，取得基準不該清掉有紀錄的失敗，所以跳過這條，
                # 讓它走下面正常的加總（那邊的歸零本來就要求 `ok`）。
                #
                # 🔴 第三輪外部審查的第 1 項：但「那筆帳自己說成功」是例外——
                # 那不是無法確認的輪次，是**記錄在案的成功**（成功發布、只是收尾
                # 時讀不到版本）。原本無條件跳過會讓產生端算出 3 輪、健檢算出
                # 0 輪，兩邊各說各話，接著一次失敗就變成「連續 4 輪」。
                and not (self.zero_requires_ok and not prev.get('ok'))):
            # 🔴 第七輪外部審查：從「沒有基準」變成「讀得到版本」的那一刻，之前
            # 累積的那段**無法確認連續性**，不可以直接綁到這個版本上。被終止的
            # 那一輪也許其實已經成功了（無從得知），沿用舊帳就會對著一份剛更新的
            # 產物告警。丟掉那段的代價是零：版本問不出來的期間健檢本來就在報
            # 「產物不可用」，而且計數會從這一輪重新累積。
            return 0
        if prev.get('pending') and round_is_over(prev):
            fails += 1
        version_moved = (prev and isinstance(version, str) and version
                         and prev.get(self.known_field, True)
                         and prev.get(self.version_field) != version)
        # 🔴 第一輪外部審查（Q-226）：`zero_requires_ok` 的步驟在這裡也要收緊，
        # 否則「被看門狗殺掉前城市 A 已經存檔」一樣會在下一輪開頭被歸零。對這種
        # 步驟，版本前進只有在**那一筆紀錄自己說成功**時才算連續斷掉。
        if version_moved and (prev.get('ok') or not self.zero_requires_ok):
            return 0                  # 兩邊都確定且不同＝中間成功產出過，連續斷掉
        return fails

    # ── 寫 ────────────────────────────────────────────────────────────────
    def write(self, ok: bool, reason=None, fails: int = 0, pending: bool = False,
              version=None, version_known: bool = True, pid: int = None,
              extra: dict = None, base: str = None, now=None,
              republished: bool = False) -> dict:
        """原子寫入這一輪的帳。回寫進去的那份 dict（呼叫端要印連續輪數）。"""
        from geobingan_sync import step_results
        payload = {
            'ok': bool(ok),
            # pending 與 ok 不可以同時成立：收尾那一筆把 pending 關掉，否則下一輪
            # 會把一個已經有結論的輪次再算一次。
            'pending': bool(pending) and not ok,
            'consecutive_failures': fails,
            # 這一輪有沒有**確認產物重新發布過**。消費端（快照趨勢、週報）要讀
            # 這個欄位，不要自己從 `ok` 再推一次——推第二次就會和帳本漂開
            # （🔴 第三輪外部審查的第 2 項：帳本判定「沒發布、維持 3 輪」，快照
            # 卻只看 `ok` 就說「這輪是新的」，兩個出口互相矛盾）。
            'republished': bool(republished),
            # 版本沿用開頭那次讀到的值，並用 known_field 標明那個值確不確定。
            self.version_field: None if version is UNKNOWN_VERSION else version,
            self.known_field: bool(version_known) and version is not UNKNOWN_VERSION,
            'pid': pid,
            'reason': None if ok else short_reason(reason or '原因未記錄',
                                                   self.reason_max),
        }
        payload.update(extra or {})
        try:
            step_results.write(self.step, payload, now=now, base=base)
        except Exception as e:                                      # noqa: BLE001
            # 寫不進去不該把成功的那一輪變成當掉，但也不可以無聲：這一輪的
            # 計數沒更新，健檢的絕對判準就會停在原地。
            print(f"⚠️  {self.label} 的結果沒寫成資料（{type(e).__name__}: {e}）"
                  f"——健檢的「{self.lamp}」這輪不會更新連續失敗次數")
        return payload

    def begin(self, base: str = None, now=None, reason: str = None,
              version_source=None, extra: dict = None) -> dict:
        """進工作之前**先把這一輪記成進行中**（寫前先記），跑完再用結果覆寫。

        🔴 第一輪外部審查：原本只在工作回傳或拋例外之後才寫。可是看門狗
        （`lib/watchdog.sh`）是對整個行程樹發 SIGTERM、寬限後 SIGKILL——**卡死
        被殺掉時那兩條出口一條都不會走**，計數就不會加。於是「連續 N 輪沒更新」
        這盞燈，對最該抓的那種卡死永遠不亮。

        🔴 第二輪外部審查：進行中那一輪**不可以當場就算成失敗**。原本開頭就加
        一，於是已失敗 2 輪時，第三輪才剛開始、健檢就報「連續 3 輪」——那輪隨後
        成功也來不及，假告警已經寄出去了。現在開頭只記 `pending`、計數不動。
        """
        prev = self.previous(base)
        version = self._read_version(version_source)
        fails = self.concluded_failures(prev, version)
        # 讀不到版本時沿用前一筆記的，不可以寫成 None：下一輪會把 None 讀成
        # 「沒有版本」而誤判成版本變動，連續次數就被洗掉了。
        value, known = self.resolve_version(version, prev)
        return self.write(ok=False, pending=True, fails=fails, base=base, now=now,
                          version=value, version_known=known, pid=os.getpid(),
                          extra=extra,
                          reason=reason or '這一輪還沒跑完（行程被終止或當掉'
                                           '就會停在這裡）')

    def conclude(self, ok: bool, reason=None, began_with: int = None,
                 extra: dict = None, base: str = None, now=None,
                 version_source=None, published_all: bool = False) -> dict:
        """收尾：把這一輪的結論寫下來。**判準是「產物這一輪有沒有前進」。**

        四條分支，刻意分開（🔴 第三輪審查的第 4 項：原本 `ok=True` 會無條件
        歸零，等於計數實際數的是「版本沒變**而且**呼叫端沒說成功」，和講好的
        定義不符）：

        * 確認產出了新版本（兩邊版本都確定且不同） → 歸零
        * **還沒有基準**、但這一步說成功了而且現在讀得到版本 → 歸零
          （`ok` 的意思就是這一輪的寫入成功了，此刻讀到的版本就是它寫的。）
        * 自稱成功、但版本沒動或讀不到 → 維持原值（不加也不歸零）
        * 其餘                       → 加一

        `began_with` 是 `begin()` 當下算出的已結論失敗輪數。沒給就當場重算，
        而且**不會把自己這一輪的 pending 再算一次**——靠紀錄裡的 PID 認得出那是
        自己寫的（🔴 第三輪審查的第 3 項：原本重算會多加一輪）。
        """
        prev = self.previous(base)
        began_version = prev.get(self.version_field)
        began_known = bool(prev.get(self.known_field, True))
        version = self._read_version(version_source)
        if began_with is None:
            began_with = self.concluded_failures(prev, version)

        # 🔴 第四輪外部審查的第 2 項：**`None` 不是一個發布身分。**
        # 原本只排除 UNKNOWN，於是「收據（或產物）在這一輪中途不見了」會讓
        # `None != 舊版本` 成立而被當成「發布了新版本」——計數歸零、`republished`
        # 寫成 True、快照說這輪是新的，而其實連證據都沒有了。證據消失是證據消失。
        has_identity = isinstance(version, str) and bool(version)
        confirmed = (has_identity and began_known
                     and version != began_version
                     # 見 `zero_requires_ok`：產物由多次寫入組成時，版本前進只能
                     # 證明「有一部分發布了」，不能證明這一輪完成了。
                     and (ok or not self.zero_requires_ok))
        # 🔴 第七輪外部審查：沒有基準可比的時候，原本連「這一步自己說成功了、而且
        # 現在讀得到版本」都不歸零——於是一個**真的產出了新版本**的輪次會被寫成
        # 「連續 2 輪沒更新」，健檢對著一份剛更新的產物報假告警。
        unverifiable_success = (ok and has_identity and not began_known)
        # 🔴 第四輪外部審查的第 5 項：**「發布完之後才出錯」不是「沒更新」。**
        # `build_registry()` 在原子提交 registry（和收據）之後還會寫 URL 404 的
        # CSV；那個檔案寫不出來時整步拋例外，於是一輪**確實把 registry 全部更新
        # 完**的執行被記成失敗，連三輪就報「registry 連續 3 輪沒更新」——對著一份
        # 每輪都在更新的產物告警。呼叫端確認「所有要跑的城市都發布過了」時用
        # `published_all=True` 告訴帳本：這一輪的產物是新的，錯在別的地方。
        published_complete = bool(published_all) and has_identity
        if confirmed or unverifiable_success or published_complete:
            fails = 0
        elif ok:
            fails = began_with        # 自稱成功卻沒有確認到新版本：不加也不歸零
        else:
            fails = began_with + 1
        value, known = self.resolve_version(version, prev)
        return self.write(ok=ok, reason=reason, fails=fails, base=base, now=now,
                          version=value, version_known=known, extra=extra,
                          republished=bool(confirmed or unverifiable_success
                                           or published_complete))
