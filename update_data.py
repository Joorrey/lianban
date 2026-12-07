#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端每日任务 v3（GitHub Actions 里跑，无需你自己的电脑）。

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

优先直连东方财富（纯标准库）；akshare 仅作兜底，装不上也能跑。
"""

import argparse
import datetime
import json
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
        real = '%s-%s-%s' % (ds[:4], ds[4:6], ds[6:])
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


def fetch_akshare_day(ds):
    """兜底：直连全失败时才用 akshare。"""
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
    real = '%s-%s-%s' % (ds[:4], ds[4:6], ds[6:])
    out = []
    for _, r in df.iterrows():
        try:
            b = int(float(r[bc]))
        except Exception:
            continue
        c, n = clean_code(r[cc]), str(r[nc]).strip()
        if c and n and 1 <= b <= 40:
            out.append({'code': c, 'name': n, 'boards': b, 'date': real, 'first': ''})
    return out, real


def fetch_all(days, only_after=''):
    """按北京时间挑候选日，直连优先、akshare 兜底；只保留 only_after 之后的新交易日。"""
    today = now_cst().date()
    hhmm = now_cst().hour * 100 + now_cst().minute
    out, got, notes, seen_fp = [], [], [], {}

    for k in range(days):
        d = today - datetime.timedelta(days=k)
        if not is_workday(d):
            continue
        if d == today and hhmm < 1510:
            notes.append('%s 收盘定版前跳过' % d)
            continue
        ds = d.strftime('%Y%m%d')
        rows, real = [], ''
        try:
            rows, real = fetch_eastmoney_day(ds)
        except Exception as e:
            notes.append('%s 直连失败: %s' % (ds, str(e)[:55]))
        if not rows:
            try:
                rows, real = fetch_akshare_day(ds)
            except Exception as e:
                notes.append('%s 兜底失败: %s' % (ds, str(e)[:55]))
        if not rows or not real:
            continue
        # ★ 核心：只接受基线日期上界之后的新交易日，绝不回填历史
        if only_after and real <= only_after:
            notes.append('%s ≤ 基线 %s，属历史区间，跳过（防止两套口径混用）' % (real, only_after))
            continue
        fp = frozenset((r['code'], r['boards']) for r in rows)
        if fp in seen_fp and seen_fp[fp] != real:
            notes.append('%s 的池与 %s 完全相同，判为回退副本跳过' % (real, seen_fp[fp]))
            continue
        seen_fp.setdefault(fp, real)
        out.extend(rows)
        got.append('%s(%d)' % (real, len(rows)))

    msg = ('新增交易日：' + ', '.join(got)) if got else '暂无新交易日数据'
    if only_after:
        msg += '（只接受 > %s）' % only_after
    if notes:
        msg += '；跳过 ' + '; '.join(notes[:4])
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


# ---------------- 接入点示例（放在写盘之前）----------------
# base_records = load_embedded_baseline()          # 你原有的内嵌基线读取
# new_records  = [r for r in merged if _d(r) > baseline_to]
# day          = max(_d(r) for r in new_records)
# prev_day     = max(d for d in {_d(r) for r in base_records} if d < day)
# ok, msg = validate_new_day(base_records, new_records, day, prev_day)
# if not ok:
#     print('::error::' + msg)
#     print('本次不写 手机版数据.json / 不更新内嵌基线，仅保留 raw_pool.json 供排查')
#     sys.exit(1)                                  # 让 Actions 变红，便于发现
# print('[校验] ' + msg)
#
# ★ 另一处必改：盘中 5 次定时任务（09:35 / 11:35 / 13:35 / 15:05）
#   只准写 raw_pool.json，不准写 手机版数据.json。
#   只有 16:35 收盘定版那次才允许发布产物。可在 daily.yml 里给前几次
#   加环境变量 ALLOW_PUBLISH=0，脚本里判断：
#       if os.environ.get('ALLOW_PUBLISH', '1') == '0':
#           write_raw_pool_only(); sys.exit(0)
#   否则盘中多次快照的 lbc 不同，去重键含板数就会在同日留下多个板层。
================================================================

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
    ap = argparse.ArgumentParser(description='云端每日更新手机版数据 v3')
    ap.add_argument('--lookback', type=int, default=6, help='回溯自然日数，默认 6')
    ap.add_argument('--min-boards', type=int, default=3, help='输出最低板数，默认 3')
    ap.add_argument('--reset', action='store_true', help='强制从 docs/index.html 内嵌基线重置')
    ap.add_argument('--clean-only', action='store_true', help='不联网，只清洗/重建')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    line('=' * 64)
    line('  云端每日更新 · 手机版数据.json  [v3 基线增量]')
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
        fresh, msg = fetch_all(a.lookback, only_after=baseline_to)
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
    OUT_JSON.write_text(json.dumps(result, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    RAW_POOL.write_text(json.dumps(raw, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    line('  已写出  : %s' % OUT_JSON)
    line('            %s' % RAW_POOL)
    line('=' * 64)
    return 0


if __name__ == '__main__':
    sys.exit(main())
