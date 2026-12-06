#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端每日任务（GitHub Actions 里跑，无需你自己的电脑）。

做的事：
  1. 读仓库里的 raw_pool.json（逐日涨停池全板数累积，含 1/2 板，用于反推首板）
     首次不存在时，用 手机版数据.json 里的历史事件反推一份初始池
  2. 抓最近 LOOKBACK_DAYS 个自然日里所有能取到的涨停池
     —— 全部板数都留着，幂等合并；周末、节假日、漏跑一天都能自动补回来
  3. 按「同日 + 同板数」重建同梯队名单，按「同股票最近一次 1 板」反推首板
  4. 输出 手机版数据.json（只含 ≥ MIN_BOARDS 板）+ 更新 raw_pool.json
  5. 任何一步失败都保留上一份好数据，绝不清空

【v2 修复：伪交易日】
  东方财富接口对「非交易日 / 盘前」的日期参数会静默返回上一交易日的数据。
  旧版按「请求日期」给记录打标，于是周末被复制出一批假记录
  （例如 12-05 周六、12-06 周日各复制 12-04 的三板梯队 → 凭空多 6 条，
   日期上界变成周日）。v2 四道防线：
    · 候选日只保留工作日；「今天」在北京时间 15:10 前不抓（防盘前回退）
    · 直连 push2ex，读 data.qdate，用接口返回的真实交易日归一日期
    · 内容指纹：某天返回的池与更早日期完全相同 → 判为回退副本，丢弃
    · 读入 raw_pool.json 后清洗所有非工作日记录（一次性修复已有污染），
      build() 再挡一道
  另：全部日期计算改用北京时间（UTC+8），不再用 Actions 的 UTC 日期。

用法：
    python update_data.py
    python update_data.py --lookback 12 --min-boards 3
    python update_data.py --clean-only     # 不联网，只清洗已有污染并重建
    python update_data.py --dry-run        # 不写文件，只打印将要生成什么

优先直连东方财富（纯标准库）；akshare 仅作兜底，装不上也能跑。
"""

import argparse
import datetime
import json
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
RAW_POOL = ROOT / 'raw_pool.json'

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


def iso(d):
    return d.isoformat()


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


# ---------------------------------------------------------------- 抓取

def fetch_eastmoney_day(ds):
    """直连东财涨停池。返回 (记录列表, 接口确认的真实交易日)。

    data.qdate 是接口返回的实际交易日；若请求日是非交易日，接口会回退到
    上一交易日，qdate 让我们把记录归到正确的那一天，而不是造一个伪交易日。
    """
    rows, qdate, page = [], '', 0
    while page < 10:
        q = urllib.parse.urlencode({
            'ut': EM_UT, 'dpt': 'wz.ztzt', 'Pageindex': str(page),
            'pagesize': '300', 'sort': 'fbt:asc', 'date': ds,
        })
        req = urllib.request.Request(
            EM_URL + '?' + q,
            headers={'User-Agent': 'Mozilla/5.0 (Lianban/2.0)',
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
        return [], real          # qdate 也不靠谱时，宁可丢掉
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
    """兜底：直连全失败时才用 akshare。日期只接受已通过工作日校验的请求日。"""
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


def fetch_all(days):
    """按北京时间挑候选日，直连优先、akshare 兜底；再做内容指纹去重。"""
    today = now_cst().date()
    hhmm = now_cst().hour * 100 + now_cst().minute
    out, got, notes, seen_fp = [], [], [], {}

    for k in range(days):
        d = today - datetime.timedelta(days=k)
        if not is_workday(d):
            continue
        # 「今天」在收盘定版前不抓：东财盘前会静默回退到上一交易日
        if d == today and hhmm < 1510:
            notes.append('%s 盘前跳过' % d)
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
        # 内容指纹：与更早某天完全相同的池 → 接口回退副本，丢弃
        fp = frozenset((r['code'], r['boards']) for r in rows)
        # 仅当「内容完全相同且归档到不同真实交易日」才判为接口回退副本。
        # real 相同的情况交给后面按 (code,date,boards) 去重，避免误伤真实数据。
        if fp in seen_fp and seen_fp[fp] != real:
            notes.append('%s 的池与 %s 完全相同，判为回退副本跳过' % (real, seen_fp[fp]))
            continue
        seen_fp.setdefault(fp, real)
        out.extend(rows)
        got.append('%s(%d)' % (real, len(rows)))

    msg = ('抓取交易日：' + ', '.join(got)) if got else '本次未取到新数据'
    if notes:
        msg += '；跳过 ' + '; '.join(notes[:4])
    return out, msg


# ---------------------------------------------------------------- 清洗 / 构建

def clean_raw(raw):
    """剔除落在周末的记录（一次性修复旧版造成的伪交易日），并校验日期格式。"""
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


def seed_raw_from_payload(payload):
    """首次运行：把已有产物里的事件反推成全板数池，firstBoard 原样保留。"""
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


def build(raw, min_boards, old_payload):
    """全板数池 → 工具要的 {stocks:[...]}；首板 / 同梯队在这里算。"""
    raw, _ = clean_raw(raw)      # 最后一道防线
    dedup = {}
    for r in raw:
        k = (r['code'], r['date'], r['boards'])
        if k not in dedup or (r.get('first') and not dedup[k].get('first')):
            dedup[k] = r
    recs = list(dedup.values())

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
                fb = cands[-1][5:]          # YYYY-MM-DD → MM-DD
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
        'demo_mode': False,
        'data_epoch': 'v2-clean-2026-12-06',
        'source': '东方财富涨停池 + 历史基线（云端每日自动合并，已过滤非交易日）',
        'hint': '由 GitHub Actions 每日自动更新；手机下拉刷新即可拉取',
    }
    return {'stocks': stocks, 'meta': meta}


def main():
    ap = argparse.ArgumentParser(description='云端每日更新手机版数据')
    ap.add_argument('--lookback', type=int, default=12, help='回溯自然日数，默认 12')
    ap.add_argument('--min-boards', type=int, default=3, help='输出最低板数，默认 3')
    ap.add_argument('--clean-only', action='store_true', help='不联网，只清洗已有污染并重建')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    line('=' * 64)
    line('  云端每日更新 · 手机版数据.json  [v2 交易日校验]')
    line('=' * 64)
    line('  当前北京时间：' + now_cst().strftime('%Y-%m-%d %H:%M:%S %A'))

    payload = load_json(OUT_JSON, {'stocks': [], 'meta': {}})
    old_recs = sum(len(s.get('events') or []) for s in payload.get('stocks', []))
    raw = load_json(RAW_POOL, None)
    if not isinstance(raw, list) or not raw:
        raw = seed_raw_from_payload(payload)
        line('  初始池  : 从现有 手机版数据.json 反推 %d 条' % len(raw))
    else:
        line('  现有池  : raw_pool.json %d 条（含 1/2 板，用于反推首板）' % len(raw))

    # 一次性清洗旧版造成的伪交易日（周六/周日被复制出来的记录）
    raw, cleaned = clean_raw(raw)
    if cleaned:
        line('  [清洗] 剔除 %d 条落在周末的伪交易日记录（接口回退副本）' % cleaned)
    else:
        line('  [清洗] 未发现非交易日记录')

    if a.clean_only:
        line('  --clean-only：跳过联网抓取')
        fresh, msg = [], '（离线清洗）'
    else:
        fresh, msg = fetch_all(a.lookback)
    line('  ' + msg)
    if not fresh and not a.clean_only and not cleaned and OUT_JSON.exists():
        line('  [提示] 本次没有新数据、也没有需要清洗的记录，保留上一份产物不变（不写盘）。')
        return 0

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

    result = build(raw, a.min_boards, payload)
    new_recs = result['meta']['records']
    line('  输出    : %d 条 / %d 只，%s ~ %s' %
         (new_recs, result['meta']['stocks'], result['meta']['date_from'], result['meta']['date_to']))
    line('  对比    : 上次 %d 条 → 本次 %d 条（%s%d）' %
         (old_recs, new_recs, '+' if new_recs >= old_recs else '', new_recs - old_recs))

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
