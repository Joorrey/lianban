#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
云端每日任务（GitHub Actions 里跑，无需你自己的电脑）。

做的事：
  1. 读仓库里的 raw_pool.json（逐日涨停池全板数累积，含 1/2 板，用于反推首板）
     首次不存在时，用 手机版数据.json 里的历史事件反推一份初始池
  2. 用 akshare stock_zt_pool_em 抓最近 LOOKBACK_DAYS 个自然日里所有能取到的涨停池
     —— 全部板数都留着，幂等合并；周末、节假日、漏跑一天都能自动补回来
  3. 按「同日 + 同板数」重建同梯队名单，按「同股票最近一次 1 板」反推首板
  4. 输出 手机版数据.json（只含 ≥ MIN_BOARDS 板）+ 更新 raw_pool.json
  5. 任何一步失败都保留上一份好数据，绝不清空

用法：
    python update_data.py
    python update_data.py --lookback 12 --min-boards 3
    python update_data.py --dry-run          # 不写文件，只打印将要生成什么

只依赖 akshare（Actions 里 pip install 即可）；其余全是标准库。
"""

import argparse
import datetime
import json
import sys
from collections import defaultdict
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

ROOT = Path(__file__).resolve().parent   # update_data.py 放在仓库根目录
SITE = ROOT / 'docs'        # GitHub Pages 可直接部署 /docs
OUT_JSON = SITE / '手机版数据.json'
RAW_POOL = ROOT / 'raw_pool.json'

EM_UT = '7eea3edcaed734bea9cbfc24409ed989'   # 东财公开凭证，仅用于直接请求兜底


def line(s=''):
    print(s, flush=True)


def load_json(p, default):
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding='utf-8'))
    except Exception as e:
        line('  [警告] %s 解析失败（%s），使用默认值' % (p.name, str(e)[:70]))
        return default


def col(df, *keys):
    """按中文关键词找列，akshare 版本改列名也不崩。"""
    for k in keys:
        for c in df.columns:
            if k in str(c):
                return c
    return None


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


def fetch_akshare(days):
    """抓最近 days 个自然日里所有有数据的涨停池；返回全板数记录列表。"""
    try:
        import akshare as ak
    except ImportError:
        line('  [错误] akshare 未安装 → pip install akshare')
        return [], 'akshare 未安装'
    out, got_days, notes = [], [], []
    today = datetime.date.today()
    for k in range(days):
        d = today - datetime.timedelta(days=k)
        ds = d.strftime('%Y%m%d')
        date_iso = d.strftime('%Y-%m-%d')
        try:
            df = ak.stock_zt_pool_em(date=ds)
        except Exception as e:
            notes.append('%s: %s' % (ds, str(e)[:60]))
            continue
        if df is None or getattr(df, 'empty', True):
            continue
        cc, nc, bc = col(df, '代码'), col(df, '名称'), col(df, '连板数')
        if not (cc and nc and bc):
            notes.append('%s: 列名不符 %s' % (ds, list(df.columns)[:6]))
            continue
        n = 0
        for _, r in df.iterrows():
            try:
                b = int(float(r[bc]))
            except Exception:
                continue
            code = clean_code(r[cc])
            name = str(r[nc]).strip()
            if not code or not name or b < 1 or b > 40:
                continue
            out.append({'code': code, 'name': name, 'boards': b, 'date': date_iso, 'first': ''})
            n += 1
        if n:
            got_days.append('%s(%d)' % (ds, n))
    msg = ('抓取交易日：' + ', '.join(got_days)) if got_days else '本次未取到新数据'
    if notes:
        msg += '；跳过 ' + '; '.join(notes[:3])
    return out, msg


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
    # 去重：同股票同日同板数只留一条，有 first 的优先
    dedup = {}
    for r in raw:
        k = (r['code'], r['date'], r['boards'])
        if k not in dedup or (r.get('first') and not dedup[k].get('first')):
            dedup[k] = r
    recs = list(dedup.values())

    # 每只股票每个板数≥min 的记录，找最近一次 1 板反推首板
    first_by_code = defaultdict(list)
    for r in recs:
        if r['boards'] == 1:
            first_by_code[r['code']].append(r['date'])
    for v in first_by_code.values():
        v.sort()

    # 名称：优先用最近一次出现时的名称
    name_by_code = {}
    for r in sorted(recs, key=lambda x: x['date']):
        name_by_code[r['code']] = r['name']

    # 同梯队：同日 + 同板数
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
            'id': 'c%d' % i,
            'code': code,
            'name': name_by_code.get(code, code),
            'events': [{'eid': 'e%d_%d' % (i, j), **e} for j, e in enumerate(evs)],
        })

    all_dates = sorted({r['date'] for r in recs})
    n_rec = sum(len(s['events']) for s in stocks)
    meta = {
        'generated_at': datetime.datetime.now(datetime.timezone.utc)
            .strftime('%Y-%m-%d %H:%M:%S UTC'),
        'records': n_rec, 'stocks': len(stocks),
        'date_from': all_dates[0] if all_dates else '',
        'date_to': all_dates[-1] if all_dates else '',
        'min_boards': min_boards,
        'demo_mode': False,
        'source': 'akshare 涨停池 + 历史基线（云端每日自动合并）',
        'hint': '由 GitHub Actions 每日自动更新；手机下拉刷新即可拉取',
    }
    return {'stocks': stocks, 'meta': meta}


def main():
    ap = argparse.ArgumentParser(description='云端每日更新手机版数据')
    ap.add_argument('--lookback', type=int, default=12, help='回溯自然日数，默认 12')
    ap.add_argument('--min-boards', type=int, default=3, help='输出最低板数，默认 3')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    line('=' * 64)
    line('  云端每日更新 · 手机版数据.json')
    line('=' * 64)

    payload = load_json(OUT_JSON, {'stocks': [], 'meta': {}})
    old_recs = sum(len(s.get('events') or []) for s in payload.get('stocks', []))
    raw = load_json(RAW_POOL, None)
    if not isinstance(raw, list) or not raw:
        raw = seed_raw_from_payload(payload)
        line('  初始池  : 从现有 手机版数据.json 反推 %d 条' % len(raw))
    else:
        line('  现有池  : raw_pool.json %d 条（含 1/2 板，用于反推首板）' % len(raw))

    fresh, msg = fetch_akshare(a.lookback)
    line('  ' + msg)
    if not fresh and OUT_JSON.exists():
        line('  [提示] 本次没有取到新数据，保留上一份产物不变（不写盘）。')
        return 0
    if not fresh:
        line('  [提示] 本次没有取到新数据，但仍会用现有池重建一次。')
    before = len(raw)
    seen = {(r['code'], r['date'], r['boards']) for r in raw}
    added = 0
    for r in fresh:
        k = (r['code'], r['date'], r['boards'])
        if k not in seen:
            raw.append(r)
            seen.add(k)
            added += 1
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
