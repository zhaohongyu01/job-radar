"""Bounded link checks on a hosted runner. Do not follow logins or submit forms."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
from html import unescape
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from urllib.parse import urlsplit, quote

from audit_freshness import load_snapshot, TZ
from job_links import destination, link_key


def classify(status, body):
    if status in (404, 410):
        return 'missing'
    if status != 200:
        return 'unknown'
    if not body.strip():
        return 'blank'
    if 'zpxxtab' in body and re.search(r'''class=["']ggName["'][^>]*>\s*</''', body):
        cells = re.findall(r'''id=["']tdnr["'][^>]*>(.*?)</td>''', body, re.S | re.I)
        if cells and not any(unescape(cell).strip() for cell in cells):
            return 'blank'
    text = re.sub(r'(?is)<(script|style|head)\b.*?</\1>', '', body)
    text = ' '.join(unescape(re.sub('<[^>]+>', ' ', text)).split())
    if re.search(r'请先登录|安全验证|验证码|访问受限|access denied|sign in to continue', text[:350], re.I):
        return 'unknown'
    if re.match(r'(Unexpected Application Error! )?404\b|^(该|本)?(公告|职位|岗位|页面)(已被删除|已撤回|不存在|已下线)', text, re.I):
        return 'missing'
    if not text and re.search(r'<(?:img|iframe)\b', body, re.I):
        return 'unknown'
    if not text:
        # An empty client-rendered app shell cannot be assessed without JavaScript.
        return 'unknown' if '<script' in body.lower() else 'blank'
    return 'ok' if len(text) >= 40 else 'unknown'


def probe(url):
    """Pin public addresses and don't follow redirects into login pages or internal services."""
    parsed = urlsplit(url)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80)
    if port not in (80, 443) or parsed.fragment.startswith(('/', '!')):
        return 'unknown'
    try:
        addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        if not ipaddress.ip_address(addr).is_global:
            return 'unknown'
        result = subprocess.run([
            'curl', '-q', '-s', '--noproxy', '*', '--resolve', f'{host}:{port}:{addr}',
            '--globoff', '--connect-timeout', '4', '--max-time', '9', '--max-filesize', '1048576',
            '-A', 'JobRadar-LinkCheck/1.0', '-w', '\n%{http_code}',
            '--url', quote(url, safe=":/?#[]@!$&'()*+,;=%-._~"),
        ], capture_output=True, timeout=12)
        if result.returncode:
            return 'unknown'
        raw, _, status = result.stdout.rpartition(b'\n')
        return classify(int(status), raw.decode('utf8', errors='replace'))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 'unknown'


def next_check(result, previous, now):
    status = result
    if result in ('blank', 'missing'):
        repeated = (previous.get('reason') == result and
                    now - dt.datetime.fromisoformat(previous['at']) >= dt.timedelta(hours=6))
        status = 'broken' if repeated else 'suspect'
    return {'status': status, 'reason': result, 'at': now.isoformat(timespec='seconds')}


def audit(jobs, cache, now, limit):
    targets = {}
    for job in jobs:
        if (job.get('listing_status') == 'withdrawn' or job.get('source_unavailable')
                or (job.get('deadline') or '9999')[:10] < now.date().isoformat()):
            continue
        url = destination(job.get('application_url')) or destination(job.get('source_url'))
        if url:
            targets.setdefault(link_key(url), (url, job['source_id'], job['id']))
    cache = {k: v for k, v in cache.items() if k in targets}
    due = []
    for key in targets:
        old = cache.get(key, {})
        age = now - dt.datetime.fromisoformat(old['at']) if old else None
        hours = {'suspect': 6, 'broken': 24, 'unknown': 48, 'ok': 144}.get(old.get('status'), 0)
        if age is None or age >= dt.timedelta(hours=hours):
            due.append(key)
    # Recheck failures first. Reserve part of each run for older, still active listings.
    failures = [k for k in due if cache.get(k, {}).get('status') in ('suspect', 'broken')]
    recent = [k for k in due if k not in cache]
    rotation = sorted(due, key=lambda k: (cache.get(k, {}).get('at', ''), k))
    due = dict.fromkeys(failures[:max(1, limit // 4)] + recent[:limit // 2] + rotation)
    by_host = defaultdict(list)
    selected = 0
    for key in due:
        host = urlsplit(targets[key][0]).hostname
        if len(by_host[host]) >= 8:
            continue
        by_host[host].append(key)
        selected += 1
        if selected >= limit:
            break

    def check_host(keys):
        batch = []
        for key in keys:
            if batch:
                time.sleep(0.6)
            url, source, jid = targets[key]
            result = next_check(probe(url), cache.get(key, {}), now)
            batch.append((key, result, source, jid))
        return batch

    report = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch in pool.map(check_host, by_host.values()):
            for key, result, source, jid in batch:
                cache[key] = result
                report.append(dict(result, source=source, job_id=jid))
    return cache, report, len(targets)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', default='https://sites-project.job-radar.workers.dev')
    parser.add_argument('--cache', type=Path, default=Path('data/link-checks.json'))
    parser.add_argument('--limit', type=int, default=180)
    args = parser.parse_args()
    snapshot = load_snapshot(args.site)
    old = json.loads(args.cache.read_text(encoding='utf8')) if args.cache.exists() else {}
    cache, report, total = audit(snapshot['jobs'], old, dt.datetime.now(TZ), args.limit)
    args.cache.parent.mkdir(parents=True, exist_ok=True)
    args.cache.write_text(json.dumps(cache, separators=(',', ':')), encoding='utf8')
    args.cache.with_name('link-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
    counts = Counter(r['status'] for r in report)
    issues = Counter(r['source'] for r in report if r['status'] in ('suspect', 'broken'))
    summary = (f"## 岗位入口抽检\n\n去重入口 {total} 个，本次检查 {len(report)} 个。可访问 {counts['ok']}，"
               f"疑似失效 {counts['suspect']}，重复失效 {counts['broken']}，暂无法判断 {counts['unknown']}。\n\n"
               + '异常来源 ' + ('、'.join(f'{s} {n}' for s, n in issues.most_common()) or '无') + '\n')
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as handle:
            handle.write(summary)
