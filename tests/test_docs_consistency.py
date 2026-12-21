"""文件與程式的一致性守門（PR #85 review 連三輪抓到同一類漂移）。

一、文件裡的指令範例，旗標必須真的存在。

第一輪：文件殘留月模型敘述。第二輪：retry_parse 的 docstring 寫了
`--pending-from`，而 argparse 只有 `--ids-file`，照著做會直接 unknown argument。

文件漂移不會讓測試變紅，只會讓照做的人踩坑，所以用測試釘住：掃過 README、
docs/ 與各 step 模組自己的 docstring，凡是 `python -m <模組> ... --flag` 形式的
範例，flag 都要在該模組的 argparse 裡找得到。用正規表示式讀原始碼取旗標，
不 import 模組（import 會觸發認證載入）。
"""
import os
import re
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# 模組 → 原始碼路徑
CLI_MODULES = {
    'geobingan_sync.steps.retry_parse': 'geobingan_sync/steps/retry_parse.py',
    'geobingan_sync.steps.drain_stuck': 'geobingan_sync/steps/drain_stuck.py',
    'geobingan_sync.steps.upload_pdfs': 'geobingan_sync/steps/upload_pdfs.py',
    'geobingan_sync.steps.sync_permits': 'geobingan_sync/steps/sync_permits.py',
    'geobingan_sync.steps.match_permits': 'geobingan_sync/steps/match_permits.py',
    'geobingan_sync.budget': 'geobingan_sync/budget.py',
}

DOCS = ['README.md', 'docs/architecture.md', 'docs/troubleshooting.md', '.env.example']

ALWAYS_VALID = {'--help', '-h'}


def _read(rel):
    with open(os.path.join(ROOT, rel), encoding='utf-8') as f:
        return f.read()


def _declared_flags(src_path):
    """從原始碼抽出 argparse 宣告的旗標（含 add_argument 的長短兩式）。"""
    src = _read(src_path)
    flags = set(re.findall(r"add_argument\(\s*'(--?[A-Za-z0-9][A-Za-z0-9-]*)'", src))
    return flags | ALWAYS_VALID


def _documented_usages():
    """回傳 (來源檔, 行號, 模組, 旗標) 清單。"""
    out = []
    sources = DOCS + list(CLI_MODULES.values())
    for doc in sources:
        for lineno, line in enumerate(_read(doc).split('\n'), 1):
            if '-m ' not in line:
                continue
            for mod in CLI_MODULES:
                if mod not in line:
                    continue
                # 只取模組名之後出現的旗標，避免撈到同一行其他東西
                tail = line.split(mod, 1)[1]
                for flag in re.findall(r'(?<![\w-])(--[a-z0-9][a-z0-9-]*)', tail):
                    out.append((doc, lineno, mod, flag))
    return out


def test_scanner_actually_finds_usages():
    """先確認掃描器抓得到東西，否則這支測試會因為掃不到而假綠。"""
    usages = _documented_usages()
    assert len(usages) >= 5, usages
    assert any(m == 'geobingan_sync.steps.retry_parse' for _, _, m, _ in usages)


def test_documented_flags_exist_in_argparse():
    declared = {mod: _declared_flags(path) for mod, path in CLI_MODULES.items()}
    bad = [f'{doc}:{ln}: `python -m {mod}` 不支援 {flag}'
           for doc, ln, mod, flag in _documented_usages()
           if flag not in declared[mod]]
    assert not bad, '文件示範了不存在的旗標：\n  ' + '\n  '.join(bad)


# ---------- 二、預算改日模型後，描述「現行機制」的月模型詞彙一律不得出現 ----------

# 這些詞只會用來描述**當下的**機制，日模型上線後沒有任何正當用法。
# 刻意不收「月上限」：architecture 需要寫「後端是每日 US$20，**不是月上限**」這種
# 對照歷史的敘述；把歷史說明一起禁掉會逼人改寫正確的文字。
STALE_MONTHLY_TERMS = [
    '跨月',
    'month_rolled_over',
    '月份守門',
    '新月份',
    '本月解析預算帳本',
    '月累計',
    '月額度',
    'MONTHLY_BUDGET_USD',
]

# 上面是逐字黑名單，補不完——「月累計」就是這樣漏掉的（我照著「剛改過什麼」列詞，
# 而不是照概念掃）。下面這條才是真正的規則：**預算語境裡不該有「月」**。
# 判準＝同一行同時出現「月」與某個預算詞。這樣「檔名日期超過 1 個月」（日期窗，
# 非預算）、「月度趨勢」（另一個功能）、「監測月報」（檔名格式）都不會被誤判。
BUDGET_WORDS = ['累計', '額度', '上限', '帳本', '預留', '結算', '消耗']

# 講「舊模型」的歷史敘述是正當的，靠這些標記辨識，不必逐條白名單。
HISTORY_MARKERS = ['舊', '不是', '非', '先前', '原本', '曾']

BUDGET_CODE = [
    'geobingan_sync/budget.py',
    'geobingan_sync/steps/upload_pdfs.py',
    'geobingan_sync/steps/retry_parse.py',
    'health_check.py',
]


def test_budget_context_never_says_month():
    """預算語境（同行同時提到「月」與預算詞）一律視為殘留，除非在講歷史。

    逐字黑名單補不完：`月累計結算失敗` 這句面向操作者的訊息就漏過了上一輪掃描。
    改用概念判準才擋得住整類，而不是擋住我恰好想到的那幾個詞。
    """
    bad = []
    for rel in BUDGET_CODE + DOCS:
        for lineno, line in enumerate(_read(rel).split('\n'), 1):
            if '月' not in line or not any(w in line for w in BUDGET_WORDS):
                continue
            if any(m in line for m in HISTORY_MARKERS):
                continue          # 「不是月上限」「舊月格式檔」這類歷史對照是正當的
            bad.append(f'{rel}:{lineno}: 預算語境出現「月」→ {line.strip()[:72]}')
    assert not bad, '日模型下預算語境不該再有「月」：\n  ' + '\n  '.join(bad)

BUDGET_SURFACE = [
    'geobingan_sync/budget.py',
    'geobingan_sync/steps/upload_pdfs.py',
    'geobingan_sync/steps/retry_parse.py',
    'health_check.py',
    'README.md',
    'docs/architecture.md',
    'docs/troubleshooting.md',
    '.env.example',
]


def test_no_stale_monthly_vocabulary_on_budget_surface():
    """預算相關的程式訊息、docstring、註解與文件都不得再講月模型。

    review 連三輪抓到的都是同一件事：機制已改成日，敘述還停在月。使用者照著
    troubleshooting 找「跨月」找不到，或照著 docstring 用不存在的旗標。程式能跑
    不代表描述是對的，所以用測試釘住。
    """
    bad = []
    for rel in BUDGET_SURFACE:
        for lineno, line in enumerate(_read(rel).split('\n'), 1):
            for term in STALE_MONTHLY_TERMS:
                if term in line:
                    bad.append(f'{rel}:{lineno}: 仍出現「{term}」→ {line.strip()[:70]}')
    assert not bad, '預算改日模型後仍殘留月模型敘述：\n  ' + '\n  '.join(bad)


def test_stale_term_scanner_reads_real_files():
    """防假綠：掃描清單裡的檔案都要真的讀得到且非空。"""
    for rel in BUDGET_SURFACE:
        assert len(_read(rel)) > 200, rel


@pytest.mark.parametrize('mod,expected', [
    ('geobingan_sync.steps.retry_parse', '--ids-file'),
    ('geobingan_sync.steps.upload_pdfs', '--catchup-days'),
])
def test_key_flags_are_declared(mod, expected):
    """釘住幾個關鍵旗標，避免改名後文件與程式一起漂走而測試仍綠。"""
    assert expected in _declared_flags(CLI_MODULES[mod])


# ---------- launchd 巡檢：每個 job 的「正常結束碼」要與 plist 一一對應 ----------

def test_launchd_job_list_matches_plists():
    """新增 plist 卻忘了加進巡檢 → 那個 job 鎖死不會被發現。"""
    import glob
    import re as _re
    src = _read('health_check.py')
    m = _re.search(r'jobs = \{(.+?)\}\n', src, _re.S)
    assert m, '找不到 jobs 定義'
    in_code = set(_re.findall(r"'([a-z]+)':", m.group(1)))
    on_disk = {os.path.basename(p).rsplit('.', 1)[0].split('.')[-1]
               for p in glob.glob(os.path.join(ROOT, 'launchd', '*.plist'))}
    assert in_code == on_disk, f'巡檢清單 {in_code} 與 launchd/ 的 {on_disk} 不一致'


def test_drainstuck_expected_code_is_the_dedicated_one():
    """只有「有意不放行」的專屬碼算正常；exit 4（查詢失敗）必須仍告警（review P1）。"""
    import re as _re
    from geobingan_sync.parser_health import EXIT_PARSER_HELD
    src = _read('health_check.py')
    m = _re.search(r"'drainstuck': \{([^}]*)\}", src)
    assert m, '找不到 drainstuck 的正常結束碼'
    assert 'EXIT_PARSER_HELD' in m.group(1) and EXIT_PARSER_HELD == 5
    assert '4' not in m.group(1), 'exit 4 不可列為正常，否則吞掉真正的查詢失敗'


# ---------- 三、文件講 drainstuck 的結束碼，必須與 health_check 的正常集合一致 ----------

# 「exit 4 是設計結果」這句話被 review 抓過兩次（#93 的 PR 內一次、#110 文件一次），
# 而且 #93 的 **commit 標題**至今仍寫著舊說法——我就是照標題抄進 README 的。
# 程式早就改對了（exit 4 不在正常集合），只有敘述留在舊版，所以用測試釘住。
def _drainstuck_normal_codes():
    """從 health_check.py 的 jobs 定義取 drainstuck 的正常結束碼（數字集合）。"""
    import re as _re
    from geobingan_sync.parser_health import EXIT_PARSER_HELD
    src = _read('health_check.py')
    m = _re.search(r"'drainstuck': \{([^}]*)\}", src)
    assert m, '找不到 drainstuck 的正常結束碼'
    names = {'EXIT_PARSER_HELD': EXIT_PARSER_HELD, 'EXIT_PAUSED': 6}
    out = set()
    for tok in (t.strip() for t in m.group(1).split(',')):
        if tok.isdigit():
            out.add(int(tok))
        elif tok in names:
            out.add(names[tok])
    return out


# 這些字樣代表**該子句**是在說「這個碼仍要告警／是失敗」，不是把它列為正常。
# ⚠️ 必須在子句層判斷，不可用整行：review 指出第一版把豁免條件寫在整行層級、
# 卻套用到該行每一個 exit code——同一行既講正常碼又講告警碼時（README 那句就是），
# 只要「exit 4 必須仍告警」還在，把正常碼誤寫成 exit 3 也會通過。
# 我自己的注回沒抓到，因為我同時改了兩件事（改碼 + 刪掉告警那句），紅是因為後者。
ALERTING_MARKERS = ['告警', '失敗', '另有其意', '不可列為正常', '必須仍']

# 中文句讀 + 破折號；exit code 與其說明必須落在同一子句才算有關聯
_CLAUSE_SPLIT = re.compile(r'[，。；：！？、\n]|——|—')

#: 文件裡的正規敘述，與 health_check.py 的 jobs 定義直接比對
_CANON_NORMAL = re.compile(r'drainstuck\s*正常結束碼＝\{([^}]*)\}')


def test_docs_state_drainstuck_normal_codes_exactly():
    """文件必須有一處用可精確比對的形式寫出正常集合，且與程式一致。

    靠散文關鍵字推論每個碼的語意本質上不可靠（見下一支測試的註解）。這一支不猜語意：
    直接比對集合，正常碼寫錯就紅，不管那一行的句子怎麼寫。
    """
    normal = _drainstuck_normal_codes()
    found = []
    for rel in DOCS:
        for m in _CANON_NORMAL.finditer(_read(rel)):
            found.append((rel, {int(t.strip()) for t in m.group(1).split(',') if t.strip().isdigit()}))
    assert found, ('文件缺少正規敘述「drainstuck 正常結束碼＝{...}」——'
                   '少了它，正常碼寫錯就只能靠散文關鍵字去猜')
    bad = [f'{rel}: 文件寫 {sorted(st)}，health_check 是 {sorted(normal)}'
           for rel, st in found if st != normal]
    assert not bad, '正規敘述與程式不一致：\n  ' + '\n  '.join(bad)


def test_docs_never_call_an_alerting_exit_code_normal_for_drainstuck():
    normal = _drainstuck_normal_codes()
    assert 5 in normal and 4 not in normal, f'前提變了，先更新這支測試: {normal}'
    bad = []
    for rel in DOCS:
        for lineno, line in enumerate(_read(rel).split('\n'), 1):
            if 'drainstuck' not in line:
                continue
            for clause in _CLAUSE_SPLIT.split(line):
                for code in re.findall(r'exit (\d+)', clause):
                    if int(code) in normal or any(m in clause for m in ALERTING_MARKERS):
                        continue
                    bad.append(f'{rel}:{lineno}: exit {code} 不在 drainstuck 正常集合 '
                               f'{sorted(normal)}，且同一子句沒說明它仍會告警 '
                               f'→ {clause.strip()[:56]}')
    assert not bad, 'drainstuck 結束碼敘述與 health_check 不一致：\n  ' + '\n  '.join(bad)


def test_the_env_example_never_parses_a_comment_as_a_value():
    """🔴 2026-12-21 第六輪外部審查（既有問題，不是那支 PR 改出來的）。

    python-dotenv 只有在 `#` **前面已經有值**時才剝掉行尾註解。所以
    `ALERT_SMTP_PASSWORD=                  # 16 碼應用程式密碼` 解析出來不是 `''`，
    而是 `'# 16 碼應用程式密碼'`——照 `.env.example` 原樣複製的新環境會得到：

      * `notify.py` 的 `sender = ALERT_EMAIL_FROM or ALERT_EMAIL_TO` 這條 fallback
        失效（From 變成一串註解）；
      * `if not (ALERT_EMAIL_TO and ALERT_SMTP_PASSWORD)` 被一個假密碼騙過去
        → SMTP 登入失敗 → 例外被吞、回 False ＝ **告警通道無聲死亡**，
        而且「沒設定」會被誤報成「設定了但寄不出去」。

    空值要留空就得把註解移到自己一行。這支釘住的是：**沒有任何一個值以 `#` 開頭**。
    """
    from dotenv import dotenv_values

    for rel in ('.env.example',):
        values = dotenv_values(os.path.join(ROOT, rel))
        bad = [k for k, v in values.items() if v and v.lstrip().startswith('#')]
        assert not bad, (
            f'{rel}：這些設定的「值」其實是行尾註解 {bad}——'
            f'dotenv 只在 `#` 前面有值時才剝註解，空值請把註解移到自己一行')
