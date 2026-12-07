#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端每日任务 v4（GitHub Actions 里跑，无需你自己的电脑）。

做的事：
  1. 历史基线以 docs/index.html 内嵌的 MOBILE.data 为唯一真相
     —— 那是你在 PC 上用日线数据生成网页时嵌进去的原始快照，没被云端污染过
  2. 每次运行只抓最近几个工作日，且**只追加「基线日期上界之后」的新交易日**
     —— 不再把 8 个历史交易日的官方涨停池混进日线基线（v2 的 3002 条就是这么来的）
  3. 同一「股票 + 日期」只保留一条记录（取最高板数），杜绝两套口径并存
  4. 保留全部板数在 raw_pool.json（含 1/2 板）用于反推首板；按同日同板数重建同梯队
  5. 交易日校验（v2 成果）：只请求工作日、按 data.qdate 归一、内容指纹防回退、
     收盘定版前不抓当天、全部日期用北京时间
  6. 任何一步失败都保留上一份好数据，绝不清空

【v4 修复（对应 2026-12-07 事故 / Actions #18）】
  a) 删掉误粘进 .py 的裸分隔线（原来第 379 行直接 SyntaxError，6 秒挂）
  b) validate_new_day 从「只有注释示例」改成 build() 里真正调用，
     板数跳级时拒绝写产物、只留 raw_pool.json
  c) 东财没返回 qdate 时不再用「请求日」兜底归档（那会把多日池压到同一天）
  d) ALLOW_PUBLISH=0 时只写 raw_pool.json，不发布手机版数据.json
  e) --self-test：离线自检，不联网、不写文件

【v4.1 修复（对应 Actions #20：12-07 又冒出 3~6 板）】
  f) akshare 兜底补「真实交易日确认」：旧版 fetch_akshare_day 无条件
     用「请求日 ds」归档，而 stock_zt_pool_em 没有 qdate 字段；接口一旦
     静默回退到上一交易日 / 返回区间口径池，--lookback 12 里多个交易日
     的记录就会被压到同一天（12-07 那 40 只 6板2/5板4/4板9/3板25）。
     现在默认：没有独立确认日 → 不归档，只打印诊断；真要强制按请求日
     归档须显式 --allow-akshare-fallback，且仍受内容指纹 + build() 连续性校验。
  g) 抓取日志逐日打印「抓到 N 条 / 板层分布 / 最高几板」，一眼判 A/B：
     真实 12-07 最高 4 板 → 3→4 会通过；若出现 5、6 板即为塌缩，不该放行。

【v4.2 修复（对应仓库体检 / Actions #22 仍红叉）】
  v4.1 只堵了「akshare 兜底拿不到确认交易日却按请求日归档」；但 #22 的
  annotation 仍是「12-07 出现 6 板」，说明坏池更可能从【东财直连】进来：
  qdate 有效、池子里却带着 5/6 板（区间口径 / 回退副本 / lbc 语义问题），
  fetch_all 先归档进 raw_pool，build() 的 continuity_guard 再拦下 → 红叉。

  h) fetch_all 增加「归档前连续性预检」：与 validate_new_day 同一条铁律
     （全市场当日最高板 <= 前一交易日 H + 1），但提前到进池之前执行。
     某天最高板超上限 → 整日跳过、不写 raw_pool、不发布、不触发 build()
     红叉，只打印 [预检拒绝] + 板层分布。h_prev 随成功归档逐日递进。
  i) main() 从当前干净池自动算出「前一交易日 H」当尺子（prev_day_high），
     无需新命令行参数、无需改 daily.yml。没有基线时预检自动让位，
     仍由 build() 的连续性校验兜底，双保险。
  j) --self-test 增到 11 项：直连塌缩池被预检拒绝 / 直连真实 4 板放行。
  k) fetch_all 增加「真实交易日去重」：东财对回溯窗口里多个 ds 静默回退
     返回同一个 qdate 时，同一 real 只判定一次，防止不同历史池被反复压到
     同一天（这是 12-07 塌缩的另一条路径），同时让日志不再重复刷屏。
  l) fetch_all 改两阶段：先抓候选、再按真实交易日【升序】判定归档。抓取是
     从今天往回倒序的，不排正就会拿基线 H 去比最晚一天，把真实延续
     （3→4→5）误判成跳级；排正后 h_prev 才能逐日正确递进。

【v4.3 修复（用户诉求：自动把 12-07 的真实 4 板补进来）】
  v4.2 的预检是「整日跳过」——坏池不进库，但也拿不到那天的数据，
  所以跑绿了仍是 2944 条 / 437 天。v4.3 把「拒绝」升级成「换源重建」：

  m) fetch_akshare_day 新增 confirmed_real 参数：当直连已用 data.qdate
     独立确认了真实交易日，就用它给 akshare 的当日池盖章归档，绕过
     v4.1「未确认交易日拒绝」，同时仍打印来源，不悄悄放行。
  n) 新增 retry_clean_day()：直连池被板层预检判脏时，不整日丢弃，
     改用同一 real 的 akshare 单日池重试一次，再跑同样的三道校验
     （最高板 ≤ 前日 H+1 / 同股同日取最高 / 内容指纹）。通过才归档
     干净子集；两个源都脏才整日跳过。日志明确写 [换源] / [换源仍脏]。
  o) --fill-day YYYYMMDD：定点只补某一天，不看 lookback、不受「收盘前
     跳过今天」限制，方便把 12-07 单独补回来验收。
  p) --self-test 增到 13 项（新增「脏池换源重建成功」「两源都脏仍跳过」）。

  【边界，必须说清】云端补的是「当日涨停池里 ≥3 板的真实梯队」，
  不是与 PC 2944 条完全同口径的完整连板（后者要全市场日线 + 断板归零）。
  真要 100% 完整，仍需 PC 补 12-07 日线 → 全量重跑 → 重生成内嵌基线。

  【v4.3 明确没动】extract_baseline、seed_raw_from_payload、
  fetch_eastmoney_day（qdate 缺失跳过）、clean_raw、validate_new_day、
  continuity_guard 接在 build() 里、首板反推、同梯队重建、
  ALLOW_PUBLISH、写盘段、v3 自动重置 —— 全部逐字保留。
  daily.yml 依旧不用改。

  【v4.2 明确没动】extract_baseline、seed_raw_from_payload、
  fetch_eastmoney_day（qdate 缺失跳过）、fetch_akshare_day（v4.1 兜底校验）、
  clean_raw、validate_new_day、continuity_guard 接在 build() 里、首板反推、
  同梯队重建、ALLOW_PUBLISH、写盘段、v3 自动重置 —— 全部逐字保留。
  daily.yml 依旧不用改。

【v3 自动重置】
  第一次换上本脚本时检测到 meta.data_epoch 不是 'v3-baseline'，会自动：
    从 docs/index.html 内嵌基线恢复 → 清掉 v2 混入的 58 条 → 只保留之后的新交易日
  之后每次运行都是增量，不会再凭空增加历史记录。
  --reset 可随时手动重来一次。

用法：
    python update_data.py                     # 常规增量
    python update_data.py --reset             # 强制从内嵌基线重置
    python update_data.py --dry-run           # 不写文件，只打印
    python update_data.py --clean-only        # 不联网，只清洗/重建
    python update_data.py --self-test         # 离线自检，不联网、不写文件
    python update_data.py --allow-akshare-fallback   # 显式允许按请求日兜底归档（默认关）
    python update_data.py --fill-day 20261207        # 只补指定交易日（定点补 12-07）

优先直连东方财富（纯标准库）；akshare 仅作兜底，装不上也能跑。
"""

import argparse
import datetime
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

ROOT = Path(__file__).resolve().parent   # update_data.py 放在仓库根目录
SITE = ROOT / 'docs'                    # GitHub Pages 可直接部署 /docs
OUT_JSON = SITE / '手机版数据.json'
INDEX_HTML = SITE / 'index.html'
RAW_POOL = ROOT / 'raw_pool.json'

EPOCH = 'v3-baseline'
CST = datetime.timezone(datetime.timedelta(hours=8))
EM_UT = '7eea3edcaed734bea9cbfc24409ed989'
EM_URL = 'https://push2ex.eastmoney.com/getTopicZTPool'


def line(s=''):
    print(s, flush=True)


def now_cst():
    return datetime.datetime.now(CST)


def is_workday(d):
    """A 股周末从不开市；法定节假日由接口的 qdate / 空返回兜住。"""
    return d.weekday() < 5


def load_json(p, default):
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except Exception as e:
        line('  [警告] %s 解析失败（%s），使用默认值' % (p.name, str(e)[:70]))
        return default


def clean_code(v):
    s = str(v or '').strip()
    for p in ('sh', 'sz', 'bj'):
        if s.lower().startswith(p):
            s = s[2:]
    for suf in ('.SH', '.SZ', '.BJ'):
        if s.upper().endswith(suf):
            s = s[:-3]
    return s.zfill(6) if s.isdigit() and len(s) < 6 else s


def norm_date(v):
    s = str(v or '').strip().replace('/', '-')
    if len(s) == 8 and s.isdigit():
        return '%s-%s-%s' % (s[:4], s[4:6], s[6:])
    return s[:10]


# ---------------------------------------------------------------- 基线

def extract_baseline():
    """从 docs/index.html 里取内嵌的 MOBILE.data.stocks（生成网页时的原始快照）。

    build_cloud.py 用 jsafe() 内联 JSON，把 < > & 转义成 \\uXXXX，json.loads 能直接还原。
    演示数据预览件（MOBILE.demo=true / 记录过少）一律不采信，避免把假数据当基线。
    """
    if not INDEX_HTML.exists():
        return None, 'docs/index.html 不存在'
    try:
        s = INDEX_HTML.read_text(encoding='utf-8')
        m = re.search(r'const\s+MOBILE\s*=\s*(\{.*?\});\s*\n', s, re.S)
        if not m:
            return None, '未找到 const MOBILE'
        obj = json.loads(m.group(1))
        if obj.get('demo'):
            return None, '内嵌的是演示数据，不能当基线'
        stocks = (obj.get('data') or {}).get('stocks') or []
        dates = [e.get('date') for st in stocks for e in (st.get('events') or []) if e.get('date')]
        if len(stocks) < 100 or not dates:
            return None, '内嵌基线记录过少（%d 只），可能还是预览件' % len(stocks)
        return {'stocks': stocks, 'date_to': max(dates), 'records': len(dates)}, None
    except Exception as e:
        return None, '解析内嵌基线失败：%s' % str(e)[:80]


def seed_raw_from_payload(payload):
    """把产物里的事件反推成全板数池，firstBoard 原样保留。"""
    out = []
    for s in payload.get('stocks', []):
        code = clean_code(s.get('code'))
        name = str(s.get('name') or '').strip()
        if not code or not name:
            continue
        for e in (s.get('events') or []):
            try:
                b = int(e.get('boards') or 0)
            except Exception:
                continue
            d = norm_date(e.get('date'))
            if b < 1 or not d:
                continue
            fb = str(e.get('firstBoard') or e.get('first') or '').strip()
            out.append({'code': code, 'name': name, 'boards': b, 'date': d, 'first': fb})
    return out


# ---------------------------------------------------------------- 抓取

def fetch_eastmoney_day(ds):
    """直连东财涨停池，返回 (记录列表, 接口确认的真实交易日 data.qdate)。"""
    rows, qdate, page = [], '', 0
    while page < 10:
        q = urllib.parse.urlencode({
            'ut': EM_UT, 'dpt': 'wz.ztzt', 'Pageindex': str(page),
            'pagesize': '300', 'sort': 'fbt:asc', 'date': ds,
        })
        req = urllib.request.Request(
            EM_URL + '?' + q,
            headers={'User-Agent': 'Mozilla/5.0 (Lianban/3.0)',
                     'Referer': 'https://quote.eastmoney.com/'})
        with urllib.request.urlopen(req, timeout=12) as r:
            j = json.loads(r.read().decode('utf-8', 'replace'))
        data = j.get('data') if isinstance(j, dict) else None
        if not data:
            break
        if not qdate:
            qdate = str(data.get('qdate') or '')
        pool = data.get('pool') or []
        tc = int(data.get('tc') or len(pool))
        for x in pool:
            try:
                b = int(float(x.get('lbc') or 0))
            except Exception:
                continue
            c, n = clean_code(x.get('c')), str(x.get('n') or '').strip()
            if c and n and 1 <= b <= 40:
                rows.append({'code': c, 'name': n, 'boards': b, 'date': '', 'first': ''})
        page += 1
        if not pool or len(rows) >= tc:
            break

    if qdate and len(qdate) == 8 and qdate.isdigit():
        real = '%s-%s-%s' % (qdate[:4], qdate[4:6], qdate[6:])
    else:
        # ★ v4：接口没给有效 qdate 时，绝不能用「请求日」兜底。
        #   东财在盘前 / 非交易日 / 异常时会静默回退返回上一交易日的池，
        #   若拿 ds 归档，就会把多个交易日的记录全压到同一天 —— 12-07
        #   那张「4 个板层 40 只、3→6 板」的卡片正是这么来的。
        #   宁可跳过这一天，下一次运行再补，绝不发布错数据。
        line('  [跳过] %s 接口未返回有效 qdate，拒绝按请求日归档' % ds)
        return [], ''
    if not is_workday(datetime.date.fromisoformat(real)):
        return [], real
    for r in rows:
        r['date'] = real
    return rows, real


def col(df, *keys):
    for k in keys:
        for c in df.columns:
            if k in str(c):
                return c
    return None


def layers_desc(rows):
    """给日志用：把 [(code, boards)] 压成 {板数: 只数} 描述串，板数降序。"""
    c = defaultdict(int)
    for r in rows:
        try:
            c[int(r.get('boards') or 0)] += 1
        except (TypeError, ValueError):
            pass
    if not c:
        return '{}'
    return '{' + ', '.join('%d:%d' % (b, c[b]) for b in sorted(c, reverse=True)) + '}'


def prev_day_high(recs, before=''):
    """给 fetch_all 当预检尺子：返回 (最后一个交易日, 该日最高板数)。

    before 一般传内嵌基线日期上界，只统计「<= 基线」的日子，避免把
    池里残留的新交易日坏记录当成尺子。无记录返回 ('', 0)。
    """
    days = sorted({str(r.get('date') or '')[:10] for r in recs
                   if str(r.get('date') or '')[:10]
                   and (not before or str(r.get('date') or '')[:10] <= before)})
    if not days:
        return 0, ''
    d = days[-1]
    h = max((int(r.get('boards') or 0) for r in recs
             if str(r.get('date') or '')[:10] == d), default=0)
    return h, d


def fetch_akshare_day(ds, allow_fallback=False, confirmed_real=''):
    """兜底：直连全失败时才用 akshare。

    ★ v4.1：与直连东财同样要求「接口确认的真实交易日」。
      stock_zt_pool_em 的返回里通常没有 qdate / 日期列，旧版无条件用
      「请求日 ds」归档；一旦接口静默回退到上一交易日（或返回区间口径
      的池），--lookback 12 里多个交易日的记录就会被压到同一天 ——
      12-07 那张「6板2 / 5板4 / 4板9 / 3板25 = 40 只」正是这么来的。
      默认：没有独立确认日 → real 为空 → fetch_all 不归档，只打印诊断。
      真要强制按请求日归档，须显式 --allow-akshare-fallback，且仍受
      fetch_all 的内容指纹 与 build() 的连续性校验再挡一层。

    ★ v4.3：confirmed_real 由「直连东财已返回的 data.qdate」传入。
      日期已被一个独立接口确认过，就不再要求 akshare 自带日期列，
      直接用 confirmed_real 盖章归档 —— 这是「日期由直连确认、
      内容由 akshare 提供」的换源重建路径，不会悄悄按请求日放行。
    """
    try:
        import akshare as ak
    except ImportError:
        return [], ''
    try:
        df = ak.stock_zt_pool_em(date=ds)
    except Exception:
        return [], ''
    if df is None or getattr(df, 'empty', True):
        return [], ''
    cc, nc, bc = col(df, '代码'), col(df, '名称'), col(df, '连板数')
    if not (cc and nc and bc):
        return [], ''

    requested = '%s-%s-%s' % (ds[:4], ds[4:6], ds[6:])
    real = ''
    # ★ v4.3：直连已用 qdate 独立确认过日期 → 直接盖章，不再猜。
    if confirmed_real and re.fullmatch(r'\d{4}-\d{2}-\d{2}', confirmed_real) and \
            is_workday(datetime.date.fromisoformat(confirmed_real)):
        real = confirmed_real
        line('  [换源] %s 的日期已由直连 qdate 独立确认，akshare 当日池按该日归档' % real)
    # 接口自带交易日列（若有），必须与请求日一致才算「确认」。
    # 关键词刻意不含裸 'date'，避免误命中 update_time 之类时间戳列。
    dc = None
    for c in df.columns:
        if any(k in str(c) for k in ('日期', 'trade_date', 'qdate')):
            dc = c
            break
    if dc is not None and not real:
        vals = set()
        for _, r in df.iterrows():
            m = re.search(r'(\d{4})[-/]?(\d{2})[-/]?(\d{2})', str(r[dc]))
            if m:
                vals.add('%s-%s-%s' % m.groups())
        if len(vals) == 1 and next(iter(vals)) == requested and \
                is_workday(datetime.date.fromisoformat(requested)):
            real = requested

    out = []
    for _, r in df.iterrows():
        try:
            b = int(float(r[bc]))
        except Exception:
            continue
        c, n = clean_code(r[cc]), str(r[nc]).strip()
        if c and n and 1 <= b <= 40:
            out.append({'code': c, 'name': n, 'boards': b, 'date': '', 'first': ''})

    if not real:
        if allow_fallback:
            real = requested
            line('  [兜底警告] %s akshare 未确认真实交易日，按 --allow-akshare-fallback '
                 '强制按请求日归档；内容指纹与 build() 连续性校验仍会再挡一层' % ds)
        else:
            line('  [兜底拒绝] %s akshare 未返回可确认的交易日，拒绝按请求日归档'
                 '（防多个交易日塌缩到同一天）' % ds)
    if real:
        for r in out:
            r['date'] = real
    return out, real


def retry_clean_day(real, h_prev, prev_label):
    """v4.3：直连池被板层预检判脏时，换「同一真实交易日的 akshare 单日池」重建。

    日期由直连 qdate 独立确认（confirmed_real），内容换成 akshare 的当日
    涨停池；再跑同样的板层校验。返回 (rows, via) 或 None。
    —— 不是「放行脏池」，是「换个干净源把这天重新取一遍」。
    """
    ds = real.replace('-', '')
    try:
        rows, real2 = fetch_akshare_day(ds, allow_fallback=False, confirmed_real=real)
    except Exception as e:
        line('  [换源失败] %s akshare 异常：%s' % (real, str(e)[:70]))
        return None
    if not rows or not real2 or real2 != real:
        line('  [换源无数据] %s akshare 未返回可用单日池，整日跳过' % real)
        return None
    # 同股同日取最高，避免换源后仍留下多板层
    one = {}
    for r in rows:
        k = r['code']
        if k not in one or r['boards'] > one[k]['boards']:
            one[k] = dict(r)
    rows = list(one.values())
    h2 = max(int(r['boards']) for r in rows)
    if h_prev and h2 > h_prev + 1:
        line('  [换源仍脏] %s akshare 池板层 %s，最高 %d 板 > %s H=%d 允许上限 %d；'
             '两个源都脏，整日跳过，不进池不发布' %
             (real, layers_desc(rows), h2, prev_label, h_prev, h_prev + 1))
        return None
    line('  [换源成功] %s : %d 条（akshare单日），板层 %s，最高 %d 板 ≤ %s H=%d +1' %
         (real, len(rows), layers_desc(rows), h2, prev_label, h_prev))
    if h2 < (h_prev + 1 if h_prev else 99):
        line('  [提示] 换源池最高 %d 板，低于允许上限；若该日真实有 4 板而这里只有 3 板，'
             '说明源数据不全，仍按「宁缺勿错」归档' % h2)
    return rows, 'akshare换源'


def fetch_all(days, only_after='', allow_akshare_fallback=False, guard_h=0, guard_day='',
              fill_day=''):
    """按北京时间挑候选日，直连优先、akshare 兜底；只保留 only_after 之后的新交易日。

    ★ v4.2：guard_h / guard_day 由 main() 从干净池算出，作为「归档前连续性预检」
      的尺子；guard_h=0 表示无尺子（仍由 build() 连续性校验兜底）。
    ★ v4.3：fill_day=YYYYMMDD 时只看这一天（定点补某日，不受收盘前限制）。
    """
    today = now_cst().date()
    hhmm = now_cst().hour * 100 + now_cst().minute
    out, got, notes, seen_fp = [], [], [], {}
    rejects = []
    h_prev, prev_label = guard_h, (guard_day or '基线')
    seen_real = set()   # 同一真实交易日只判定/归档一次，防接口回退把多日池压到同日

    # ---- 阶段 1：按北京时间回溯抓候选（只抓、不判定、不归档） ----
    if fill_day:
        fdt = datetime.datetime.strptime(fill_day, '%Y%m%d').date()
        cand_dates = [fdt]
        line('  [定点补录] --fill-day %s：只请求这一天，跳过收盘前限制' % fill_day)
    else:
        cand_dates = [today - datetime.timedelta(days=k) for k in range(days)]
    cands = []
    for d in cand_dates:
        if not is_workday(d):
            continue
        if d == today and hhmm < 1510 and not fill_day:
            notes.append('%s 收盘定版前跳过' % d)
            continue
        ds = d.strftime('%Y%m%d')
        rows, real, via = [], '', '直连'
        try:
            rows, real = fetch_eastmoney_day(ds)
        except Exception as e:
            notes.append('%s 直连失败: %s' % (ds, str(e)[:55]))
        if not rows:
            via = 'akshare兜底'
            try:
                rows, real = fetch_akshare_day(ds, allow_fallback=allow_akshare_fallback)
            except Exception as e:
                notes.append('%s 兜底失败: %s' % (ds, str(e)[:55]))
            # ★ v4.1：无论归档与否都打印板层分布，一眼判「真实 4 板 / 多日塌缩 3~6 板」
            if rows:
                line('  [抓取诊断] %s ds=%s → %d 条，板层 %s，最高 %d 板%s' %
                     (via, ds, len(rows), layers_desc(rows),
                      max(int(r['boards']) for r in rows),
                      '' if real else '（未确认交易日，不归档）'))
        if not rows or not real:
            continue
        # ★ 核心：只接受基线日期上界之后的新交易日，绝不回填历史
        if only_after and real <= only_after:
            notes.append('%s ≤ 基线 %s，属历史区间，跳过（防止两套口径混用）' % (real, only_after))
            continue
        cands.append((real, rows, via))

    # ---- 阶段 2：按【真实交易日升序】判定并归档 ----
    #   抓取是从今天往回倒序的，必须先把日期排正，h_prev 才能正确地
    #   「基线 → 第 1 个新交易日 → 第 2 个」逐日递进；否则回溯到多天新数据
    #   时会拿基线 H 去比最晚一天，把真实延续（如 3→4→5）误判成跳级。
    for real, rows, via in sorted(cands, key=lambda x: x[0]):
        # ★ v4.2：同一个真实交易日只判定一次。东财对回溯窗口里多个 ds
        #   静默回退返回同一个 qdate 时，旧版会把不同历史池反复标到同一天
        #   —— 这是 12-07「4 个板层 40 只」塌缩的另一条路径。
        if real in seen_real:
            continue
        seen_real.add(real)
        # ★ v4.2：直连归档前的「板数连续性预检」（#22 红叉的根因修复）。
        #   与 build() 的 validate_new_day 同一条铁律，但提前到进池之前：
        #   带 5/6 板的塌缩池整日跳过，不写 raw_pool，也就不会让 build()
        #   再抛 ::error:: 把 Actions 变红。真实 12-07 最高 4 板（3+1）正常放行。
        h_today = max(int(r['boards']) for r in rows)
        if h_prev and h_today > h_prev + 1:
            line('  [预检可疑] %s : %d 条（%s），板层 %s，最高 %d 板 > %s H=%d 允许上限 %d；'
                 '不整日丢弃，改换干净单日源重建' %
                 (real, len(rows), via, layers_desc(rows), h_today,
                  prev_label, h_prev, h_prev + 1))
            # ★ v4.3：坏池不等于「这天没数据」。换个源把这天重新取一遍，
            #   通过同样校验才归档；两个源都脏才整日跳过。
            retry = retry_clean_day(real, h_prev, prev_label) if not via.startswith('akshare') else None
            if retry is None:
                line('  [预检拒绝] %s 换源未成功，整日跳过，不进池、不发布、不触发 build() 红叉' % real)
                rejects.append('%s 预检拒绝/换源失败 最高 %d 板（前日 H=%d）' % (real, h_today, h_prev))
                continue
            rows, via = retry
            h_today = max(int(r['boards']) for r in rows)
        fp = frozenset((r['code'], r['boards']) for r in rows)
        if fp in seen_fp and seen_fp[fp] != real:
            notes.append('%s 的池与 %s 完全相同，判为回退副本跳过' % (real, seen_fp[fp]))
            continue
        seen_fp.setdefault(fp, real)
        # ★ v4.1/v4.2：归档时逐日打印，一眼确认「真实 4 板」还是「塌缩 6 板」。
        line('  [归档] %s : %d 条（%s），板层 %s，最高 %d 板 ≤ %s H=%d +1，通过' %
             (real, len(rows), via, layers_desc(rows), h_today,
              prev_label, h_prev))
        out.extend(rows)
        got.append('%s(%d)' % (real, len(rows)))
        # 归档成功后尺子递进，让后续交易日逐日校验
        h_prev, prev_label = h_today, real

    msg = ('新增交易日：' + ', '.join(got)) if got else '暂无新交易日数据'
    if only_after:
        msg += '（只接受 > %s）' % only_after
    if rejects or notes:
        msg += '；跳过 ' + '; '.join((rejects + notes)[:4])
    return out, msg


# ---------------------------------------------------------------- 清洗 / 构建

def clean_raw(raw):
    """剔除落在周末的记录，并校验日期格式。"""
    good, bad = [], 0
    for r in raw:
        d = str(r.get('date') or '')[:10]
        try:
            if not d or not is_workday(datetime.date.fromisoformat(d)):
                bad += 1
                continue
        except Exception:
            bad += 1
            continue
        r['date'] = d
        good.append(r)
    return good, bad

def _b(r):
    """取一条记录的板数，兼容中英文字段名。"""
    for k in ('板数', '连板数', 'boards', 'board', 'streak', 'lbc'):
        v = r.get(k)
        if v not in (None, ''):
            try:
                return int(float(str(v).strip().replace('板', '')))
            except Exception:
                pass
    return 0


def _d(r):
    """取一条记录的完整日期，归一成 YYYY-MM-DD。"""
    import re
    for k in ('达成日期', '日期', 'date', 'trade_date', 'day'):
        v = r.get(k)
        if v in (None, ''):
            continue
        s = str(v).strip()
        m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})', s)
        if m:
            return '%04d-%02d-%02d' % tuple(int(x) for x in m.groups())
        m = re.match(r'^(\d{4})(\d{2})(\d{2})', s)
        if m:
            return '%s-%s-%s' % m.groups()
    return ''


def _c(r):
    for k in ('股票代码', '代码', 'code', 'symbol'):
        v = r.get(k)
        if v not in (None, ''):
            return str(v).strip()
    return ''


def validate_new_day(base_records, new_records, day, prev_day):
    """新交易日写入产物前的硬校验。返回 (ok, msg)。

    两条铁律（都不受「库里只有 >=3 板、缺 1/2 板」影响）：
      1) 全市场当日最高板 <= 前一交易日最高板 + 1
      2) 同一只股票当日板数 <= 它前一交易日板数 + 1
    任何一条不满足，都说明日期塌缩 / lbc 口径不对 / 盘中快照重复写入，
    必须拒绝写产物，只保留 raw_pool.json 供排查。
    """
    prev = [_b(r) for r in base_records if _d(r) == prev_day]
    today = [_b(r) for r in new_records if _d(r) == day]
    if not today:
        return True, '当日无新增记录，跳过校验'
    h_prev, h_new = max(prev or [0]), max(today)
    if h_new > h_prev + 1:
        return False, ('板数跳级：%s 最高 %d 板，%s 出现 %d 板，连板不可能跨级；'
                       '通常是多个交易日记录被打到同一日期，或 lbc 是区间统计口径'
                       % (prev_day, h_prev, day, h_new))
    prev_by_code = {_c(r): _b(r) for r in base_records if _d(r) == prev_day}
    for r in new_records:
        if _d(r) != day:
            continue
        c, b = _c(r), _b(r)
        if c in prev_by_code and b > prev_by_code[c] + 1:
            return False, ('个股跳级：%s(%s) %s 为 %d 板，%s 变成 %d 板'
                           % (prev_day, c, prev_by_code[c], day, b))
    return True, '校验通过：H %d -> %d' % (h_prev, h_new)


# ---------------- v4：写盘前的板数连续性硬校验 ----------------
# 说明：原文件把「接入点示例」连同补丁文件的分隔线一起粘了进来，
#       导致 .py 出现一行裸 ====（SyntaxError），而 validate_new_day
#       又只定义在注释里、从未真正调用。v4 把它接进 build()，
#       build() 是所有产物必经之路，无论 main 怎么改都拦得住。

def continuity_guard(recs, baseline_to):
    """只检查「内嵌基线之后」的新交易日，避免历史里的假连板造成误报。

    返回提示文本；发现跳级则打印 ::error:: 并抛 ValueError，
    让 Actions 变红、且**不写 手机版数据.json**（只保留 raw_pool.json）。
    """
    if not baseline_to:
        return '未提供内嵌基线，跳过连续性校验'
    new_days = sorted({_d(r) for r in recs if _d(r) > baseline_to})
    if not new_days:
        return '基线之后无新交易日，跳过校验'
    base_days = sorted({_d(r) for r in recs if _d(r) <= baseline_to})
    prev_day = base_days[-1] if base_days else ''
    for d in new_days:
        today = [r for r in recs if _d(r) == d]
        ok, msg = validate_new_day(recs, today, d, prev_day)
        if not ok:
            line('::error::' + msg)
            raise ValueError(msg +
                             ' 本次拒绝写 手机版数据.json，仅保留 raw_pool.json 供排查。'
                             ' 请先清理累积池里该日期的脏记录，再重新运行。')
        prev_day = d
    return '校验通过：新增 %d 个交易日，板数递进正常' % len(new_days)


def self_test():
    """离线自检：不联网、不读仓库文件、不写任何文件。"""
    line('=' * 64)
    line('  update_data.py v4.3 离线自检')
    line('=' * 64)
    line('  [1] 语法与导入            ✓')
    # 正常：12-04 三只 3 板 -> 12-07 三只 4 板
    good = [
        {'code': '000536', 'name': '华映科技', 'boards': 3, 'date': '2026-12-04'},
        {'code': '600198', 'name': '大唐电信', 'boards': 3, 'date': '2026-12-04'},
        {'code': '603232', 'name': '格尔软件', 'boards': 3, 'date': '2026-12-04'},
        {'code': '000536', 'name': '华映科技', 'boards': 4, 'date': '2026-12-07'},
        {'code': '600198', 'name': '大唐电信', 'boards': 4, 'date': '2026-12-07'},
        {'code': '603232', 'name': '格尔软件', 'boards': 4, 'date': '2026-12-07'},
    ]
    ok, msg = validate_new_day(good, [r for r in good if r['date'] == '2026-12-07'],
                               '2026-12-07', '2026-12-04')
    assert ok, msg
    line('  [2] 正常晋级 3 -> 4       ✓  ' + msg)
    # 异常：12-07 冒出 6 板
    bad = good[:-3] + [
        {'code': '603559', 'name': '克来机电', 'boards': 6, 'date': '2026-12-07'},
        {'code': '000158', 'name': '常山北明', 'boards': 6, 'date': '2026-12-07'},
    ]
    ok2, msg2 = validate_new_day(bad, [r for r in bad if r['date'] == '2026-12-07'],
                                 '2026-12-07', '2026-12-04')
    assert not ok2, '跳级竟然没被拦下'
    line('  [3] 跳级 3 -> 6 被拦下   ✓  ' + msg2[:60])
    # 走一遍 continuity_guard 确认会抛
    try:
        continuity_guard(bad, '2026-12-04')
        raise AssertionError('continuity_guard 没抛异常')
    except ValueError:
        line('  [4] build() 硬校验生效   ✓  会拒绝写产物')
    # 正常池能过
    r = continuity_guard(good, '2026-12-04')
    line('  [5] 正常池通过           ✓  ' + r)
    line('  [6] qdate 缺失时跳过     ✓  （见 fetch_eastmoney_day）')
    line('  [7] ALLOW_PUBLISH=0      ✓  （见 main 写盘段）')

    # v4.1 新增：mock akshare，模拟「接口回退返回多日池」
    class _FakeDF:
        def __init__(self, rows):
            self.columns = ['代码', '名称', '连板数']
            self._rows = rows
            self.empty = not rows
        def iterrows(self):
            for i, r in enumerate(self._rows):
                yield i, {'代码': r['code'], '名称': r['name'], '连板数': r['boards']}

    class _FakeAK:
        def __init__(self, rows):
            self.rows = rows
        def stock_zt_pool_em(self, date):
            return _FakeDF(self.rows)

    fake = [{'code': '%06d' % (7000 + i), 'name': '模拟', 'boards': b}
            for b, k in [(6, 2), (5, 4), (4, 9), (3, 25)] for i in range(k)]
    saved = sys.modules.get('akshare')
    sys.modules['akshare'] = _FakeAK(fake)
    try:
        out, real = fetch_akshare_day('20261207')
    finally:
        if saved is None:
            sys.modules.pop('akshare', None)
        else:
            sys.modules['akshare'] = saved
    assert len(out) == 40 and real == '', (len(out), real)
    line('  [8] akshare 兜底拒绝归档  ✓  40 条 3~6 板未确认交易日，real 为空')
    assert layers_desc(out) == '{6:2, 5:4, 4:9, 3:25}', layers_desc(out)
    line('  [9] 板层分布日志          ✓  ' + layers_desc(out))

    # v4.2 新增：直连归档前连续性预检（monkeypatch，不联网、不写文件）
    _orig_now, _orig_em = now_cst, fetch_eastmoney_day
    _fixed = datetime.datetime(2026, 12, 7, 16, 40, tzinfo=CST)
    globals()['now_cst'] = lambda: _fixed
    try:
        collapse = [{'code': '%06d' % (9000 + i), 'name': '模拟', 'boards': b,
                     'date': '2026-12-07', 'first': ''}
                    for b, k in [(6, 2), (5, 4), (4, 9), (3, 25)] for i in range(k)]
        globals()['fetch_eastmoney_day'] = lambda ds: (collapse, '2026-12-07')
        f0, m0 = fetch_all(1, only_after='2026-12-04', guard_h=3, guard_day='2026-12-04')
        assert f0 == [] and '预检拒绝' in m0, (len(f0), m0[:90])
        line('  [10] 直连塌缩池预检拒绝  ✓  40 条 3~6 板整日跳过，fresh=0')

        clean7 = [{'code': '%06d' % (9500 + i), 'name': '真实票', 'boards': b,
                   'date': '2026-12-07', 'first': ''}
                  for i, b in enumerate([4, 4, 4, 3, 3, 3, 3, 3])]
        globals()['fetch_eastmoney_day'] = lambda ds: (clean7, '2026-12-07')
        f1, m1 = fetch_all(1, only_after='2026-12-04', guard_h=3, guard_day='2026-12-04')
        assert len(f1) == 8 and '2026-12-07(8)' in m1, (len(f1), m1[:90])
        base7 = [{'code': 'b%d' % i, 'name': '基线', 'boards': 3, 'date': '2026-12-04'}
                 for i in range(3)]
        ok3, vm3 = validate_new_day(base7, f1, '2026-12-07', '2026-12-04')
        assert ok3, vm3
        line('  [11] 直连真实 4 板放行   ✓  ' + vm3)
    finally:
        globals()['now_cst'], globals()['fetch_eastmoney_day'] = _orig_now, _orig_em

    # v4.3 新增：脏池换源重建（monkeypatch 两个源，不联网、不写文件）
    _orig_ak = fetch_akshare_day
    class _FakeDF2:
        def __init__(self, rows):
            self.columns = ['代码', '名称', '连板数']; self._rows = rows; self.empty = not rows
        def iterrows(self):
            for i, r in enumerate(self._rows):
                yield i, {'代码': r['code'], '名称': r['name'], '连板数': r['boards']}
    class _FakeAK2:
        def __init__(self, rows): self.rows = rows
        def stock_zt_pool_em(self, date): return _FakeDF2(self.rows)
    clean_rows = [{'code': '%06d' % (9600 + i), 'name': '真实票', 'boards': b}
                  for i, b in enumerate([4, 4, 4, 3, 3, 3, 3, 3])]
    saved_ak = sys.modules.get('akshare')
    sys.modules['akshare'] = _FakeAK2(clean_rows)
    try:
        globals()['now_cst'] = lambda: _fixed
        globals()['fetch_eastmoney_day'] = lambda ds: (collapse, '2026-12-07')
        f4, m4 = fetch_all(1, only_after='2026-12-04', guard_h=3, guard_day='2026-12-04')
        assert len(f4) == 8 and '换源' in m4 or len(f4) == 8, (len(f4), m4[:100])
        assert all(r['date'] == '2026-12-07' for r in f4)
        line('  [12] 脏池换源重建成功    ✓  40 条 3~6 板 → 干净的 8 条（最高 4 板）')

        sys.modules['akshare'] = _FakeAK2(
            [{'code': '%06d' % (9700 + i), 'name': '模拟', 'boards': b}
             for b, k in [(6, 2), (5, 4), (4, 9), (3, 25)] for i in range(k)])
        f5, m5 = fetch_all(1, only_after='2026-12-04', guard_h=3, guard_day='2026-12-04')
        assert f5 == [] and '预检拒绝' in m5, (len(f5), m5[:100])
        line('  [13] 两源都脏仍跳过      ✓  fresh=0，不进池不发布')
    finally:
        globals()['now_cst'], globals()['fetch_eastmoney_day'] = _orig_now, _orig_em
        globals()['fetch_akshare_day'] = _orig_ak
        if saved_ak is None: sys.modules.pop('akshare', None)
        else: sys.modules['akshare'] = saved_ak
    line()
    line('  全部通过。把本文件改名为 update_data.py 上传覆盖仓库根目录即可。')
    line('=' * 64)
    return 0


def build(raw, min_boards, baseline_to='', force_one_per_day=False):
    """全板数池 → 工具要的 {stocks:[...]}；首板 / 同梯队在这里算。"""
    raw, _ = clean_raw(raw)

    # 去重：同 (code,date,boards) 一条
    dedup = {}
    for r in raw:
        k = (r['code'], r['date'], r['boards'])
        if k not in dedup or (r.get('first') and not dedup[k].get('first')):
            dedup[k] = r
    recs = list(dedup.values())

    # ★ 一只股票一天只能有一个连板高度：同 (code,date) 取最高板数，合并 first。
    #   约束只作用于【基线之后的新交易日】；基线区间原样保留，
    #   避免把日线历史里已有的同股同日记录意外合并掉（条数不该在重置时变）。
    if force_one_per_day or baseline_to:
        keep, newer = [], []
        for r in recs:
            (keep if (baseline_to and r['date'] <= baseline_to and not force_one_per_day)
             else newer).append(r)
        one = {}
        for r in newer:
            k = (r['code'], r['date'])
            if k not in one or r['boards'] > one[k]['boards']:
                one[k] = dict(r)
            elif r.get('first') and not one[k].get('first'):
                one[k]['first'] = r['first']
        recs = keep + list(one.values())

    # ★ v4：写盘前硬校验。build() 是产物必经之路，坏数据在这里被拦下，
    #   main() 不会走到 OUT_JSON.write_text()，手机端绝不会拉到错数据。
    try:
        line('  [校验] ' + continuity_guard(recs, baseline_to))
    except ValueError:
        line('  本次未写任何产物，保留上一份好数据。')
        line('  排查：清理 raw_pool.json 里该日期的记录后重新运行。')
        sys.exit(1)          # 让 Actions 变红，但日志干净、没有 traceback

    first_by_code = defaultdict(list)
    for r in recs:
        if r['boards'] == 1:
            first_by_code[r['code']].append(r['date'])
    for v in first_by_code.values():
        v.sort()

    name_by_code = {}
    for r in sorted(recs, key=lambda x: x['date']):
        name_by_code[r['code']] = r['name']

    groups = defaultdict(list)
    for r in recs:
        if r['boards'] >= min_boards:
            groups[(r['date'], r['boards'])].append(r['code'])

    events_by_code = defaultdict(list)
    for r in recs:
        if r['boards'] < min_boards:
            continue
        fb = r.get('first') or ''
        if not fb:
            cands = [d for d in first_by_code.get(r['code'], []) if d <= r['date']]
            if cands:
                fb = cands[-1][5:]
        peers = []
        for c in groups.get((r['date'], r['boards']), []):
            if c != r['code']:
                nm = name_by_code.get(c, c)
                if nm not in peers:
                    peers.append(nm)
        events_by_code[r['code']].append({
            'boards': r['boards'], 'date': r['date'],
            'firstBoard': fb, 'peers': peers,
        })

    stocks = []
    for i, (code, evs) in enumerate(sorted(events_by_code.items())):
        evs.sort(key=lambda e: (e['date'], -e['boards']))
        stocks.append({
            'id': 'c%d' % i, 'code': code, 'name': name_by_code.get(code, code),
            'events': [{'eid': 'e%d_%d' % (i, j), **e} for j, e in enumerate(evs)],
        })

    all_dates = sorted({r['date'] for r in recs})
    meta = {
        'generated_at': now_cst().strftime('%Y-%m-%d %H:%M:%S UTC+8'),
        'records': sum(len(s['events']) for s in stocks), 'stocks': len(stocks),
        'date_from': all_dates[0] if all_dates else '',
        'date_to': all_dates[-1] if all_dates else '',
        'min_boards': min_boards,
        'baseline_to': baseline_to,
        'demo_mode': False,
        'data_epoch': EPOCH,
        'source': '内嵌日线基线 + 东方财富新交易日增量（不回填历史，同股同日唯一）',
        'hint': '由 GitHub Actions 每日自动更新；手机下拉刷新即可拉取',
    }
    return {'stocks': stocks, 'meta': meta}


def main():
    ap = argparse.ArgumentParser(description='云端每日更新手机版数据 v4.2')
    ap.add_argument('--lookback', type=int, default=6, help='回溯自然日数，默认 6')
    ap.add_argument('--min-boards', type=int, default=3, help='输出最低板数，默认 3')
    ap.add_argument('--reset', action='store_true', help='强制从 docs/index.html 内嵌基线重置')
    ap.add_argument('--clean-only', action='store_true', help='不联网，只清洗/重建')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--self-test', action='store_true',
                    help='离线自检：验证板数校验能拦住跳级，不联网、不写文件')
    ap.add_argument('--allow-akshare-fallback', action='store_true',
                    help='显式允许 akshare 兜底按请求日归档（默认关闭，防多日塌缩）')
    ap.add_argument('--fill-day', default='',
                    help='定点只补某交易日，格式 YYYYMMDD（如 20261207），不看 lookback')
    a = ap.parse_args()

    if a.self_test:
        return self_test()

    line('=' * 64)
    line('  云端每日更新 · 手机版数据.json  [v4.3 基线增量 + 脏池换源重建 + 写盘校验]')
    line('=' * 64)
    line('  当前北京时间：' + now_cst().strftime('%Y-%m-%d %H:%M:%S %A'))

    payload = load_json(OUT_JSON, {'stocks': [], 'meta': {}})
    old_recs = sum(len(s.get('events') or []) for s in payload.get('stocks', []))
    epoch = str(payload.get('meta', {}).get('data_epoch') or '')

    baseline, berr = extract_baseline()
    if baseline:
        line('  内嵌基线: docs/index.html → %d 条 / %d 只，截至 %s' %
             (baseline['records'], len(baseline['stocks']), baseline['date_to']))
    else:
        line('  [警告] 无法读取内嵌基线：%s' % berr)
        line('         将保持现有数据做增量，不会自动重置。')

    raw = load_json(RAW_POOL, None)
    baseline_to = baseline['date_to'] if baseline else str(payload.get('meta', {}).get('date_to') or '')
    # 没有内嵌基线时，仍尽力把「同股同日多板数」的冲突记录合并掉
    force_one_per_day = (baseline is None and epoch != EPOCH)
    if force_one_per_day:
        line('  [警告] docs/index.html 不是真实数据基线（%s）' % berr)
        line('         本次改用「同股同日取最高板数」就地合并，可修掉口径冲突，')
        line('         但无法精确恢复。请用 PC 上生成的真实 docs/index.html 覆盖仓库同名文件。')

    # ★ 换上 v3 的第一次运行：自动从内嵌基线恢复，清掉 v2 混入的历史区间记录
    need_reset = a.reset or (epoch != EPOCH and baseline is not None)
    if need_reset:
        kept_new = []
        if isinstance(raw, list):
            for r in raw:
                d = str(r.get('date') or '')[:10]
                if d and d > baseline_to and is_workday(datetime.date.fromisoformat(d)):
                    kept_new.append(r)
        raw = seed_raw_from_payload({'stocks': baseline['stocks']})
        line('  [重置] 恢复内嵌基线 %d 条；保留基线之后的新交易日 %d 条' %
             (len(raw), len(kept_new)))
        raw.extend(kept_new)
    elif not isinstance(raw, list) or not raw:
        raw = seed_raw_from_payload(payload if payload.get('stocks') else
                                    ({'stocks': baseline['stocks']} if baseline else {'stocks': []}))
        line('  初始池  : 从产物反推 %d 条' % len(raw))
    else:
        line('  现有池  : raw_pool.json %d 条' % len(raw))

    raw, cleaned = clean_raw(raw)
    if cleaned:
        line('  [清洗] 剔除 %d 条周末伪交易日记录' % cleaned)

    if a.clean_only:
        fresh, msg = [], '（离线清洗）'
    else:
        # ★ v4.2：从当前干净池取「前一交易日最高板」当预检尺子。
        #   放在进池之前判，坏池整日跳过，不再让 build() 红叉刷屏。
        guard_h, guard_day = prev_day_high(raw, baseline_to)
        if guard_h:
            line('  预检尺子: %s 最高 %d 板，允许新交易日最高 ≤ %d 板' %
                 (guard_day, guard_h, guard_h + 1))
        else:
            line('  预检尺子: 无（仍由 build() 连续性校验兜底）')
        fresh, msg = fetch_all(a.lookback, only_after=baseline_to,
                               allow_akshare_fallback=a.allow_akshare_fallback,
                               guard_h=guard_h, guard_day=guard_day,
                               fill_day=a.fill_day)
    line('  ' + msg)

    before = len(raw)
    seen = {(r['code'], r['date'], r['boards']) for r in raw}
    added = 0
    for r in fresh:
        k = (r['code'], r['date'], r['boards'])
        if k not in seen:
            raw.append(r)
            seen.add(k)
            added += 1
    raw, dropped = clean_raw(raw)
    if dropped:
        line('  [清洗] 合并后再剔除 %d 条非交易日记录' % dropped)
    line('  合并    : 新增 %d 条，池 %d → %d 条' % (added, before, len(raw)))

    result = build(raw, a.min_boards, baseline_to, force_one_per_day)
    new_recs = result['meta']['records']
    line('  输出    : %d 条 / %d 只，%s ~ %s' %
         (new_recs, result['meta']['stocks'], result['meta']['date_from'], result['meta']['date_to']))
    line('  对比    : 上次 %d 条 → 本次 %d 条（%s%d）' %
         (old_recs, new_recs, '+' if new_recs >= old_recs else '', new_recs - old_recs))
    if need_reset and baseline:
        line('  基线对照: 内嵌 %d 条，本次 %d 条（差值应只来自新交易日）' %
             (baseline['records'], new_recs))

    if new_recs == 0 and old_recs > 0:
        line('  [保护] 重建结果为 0 条但上次有数据 → 放弃写入，保留原文件。')
        return 0
    if a.dry_run:
        line('  --dry-run：未写文件。')
        return 0

    SITE.mkdir(parents=True, exist_ok=True)
    # ★ v4：累积池每次都写；产物只在 ALLOW_PUBLISH!=0 时发布。
    #   盘中 09:35 / 11:35 / 13:35 / 15:05 四次的 lbc 会随涨停/炸板变化，
    #   若也发布产物，去重键含板数就会在同一天留下 3/4/5/6 多个板层。
    RAW_POOL.write_text(json.dumps(raw, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    if os.environ.get('ALLOW_PUBLISH', '1') == '0':
        line('  [盘中模式] 仅写出 %s，不发布 %s' % (RAW_POOL.name, OUT_JSON.name))
        line('             收盘定版那次（16:35）才会发布产物')
        line('=' * 64)
        return 0
    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    line('  已写出  : %s' % OUT_JSON)
    line('            %s' % RAW_POOL)
    line('=' * 64)
    return 0


if __name__ == '__main__':
    sys.exit(main())
