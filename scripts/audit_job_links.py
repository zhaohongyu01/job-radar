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
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from audit_freshness import load_snapshot, TZ
from job_links import destination, link_key


def diagnose(status, body):
    if status in (401, 403, 429):
        return 'restricted'
    if status in (404, 410):
        return 'missing'
    if status != 200:
        return 'http_error'
    if not body.strip():
        return 'blank'
    if 'zpxxtab' in body and re.search(r'''class=["']ggName["'][^>]*>\s*</''', body):
        cells = re.findall(r'''id=["']tdnr["'][^>]*>(.*?)</td>''', body, re.S | re.I)
        if cells and not any(unescape(cell).strip() for cell in cells):
            return 'blank'
    text = re.sub(r'(?s)<!--.*?-->', '', body)
    text = re.sub(r'(?is)<(script|style|head)\b.*?</\1>', '', text)
    text = ' '.join(unescape(re.sub('<[^>]+>', ' ', text)).split())
    if re.search(r'安全验证|验证码|访问受限|access denied|请完成验证|环境异常|请求已被阻断|请求可能存在威胁|已被拦截', text[:350], re.I):
        return 'restricted'
    if len(text) < 500 and re.search(r'请先登录|sign in to continue|扫码登录', text[:350], re.I):
        return 'restricted'
    if re.match(r'^(?:操作失败[!！]?\s*)?(?:该|本)?(?:信息|公告|职位|岗位|页面)已过期', text):
        return 'missing'
    if re.search(r'enable JavaScript to run|请(?:先)?启用\s*JavaScript', text[:120], re.I):
        return 'dynamic'
    if re.match(r'(Unexpected Application Error! )?404\b|^(该|本)?(公告|职位|岗位|页面)(已被删除|已撤回|不存在|已下线)', text, re.I):
        return 'missing'
    if len(text) < 240 and re.search(r'未找到相关职位|暂无(?:在招)?职位|没有更多了', text):
        return 'empty_list'
    if not text and re.search(r'<(?:img|iframe)\b', body, re.I):
        return 'embedded'
    if not text:
        return 'dynamic' if '<script' in body.lower() else 'blank'
    return 'ok' if len(text) >= 40 else 'short'


def classify(status, body):
    result = diagnose(status, body)
    return result if result in ('ok', 'blank', 'missing') else 'unknown'


def fetch_page(url, *, form=None):
    """Pin each public address separately, including after a redirect."""
    parsed = urlsplit(url)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80)
    if port not in (80, 443):
        return 0, '', 'port'
    if parsed.fragment.startswith(('/', '!')):
        return 0, '', 'dynamic'
    try:
        addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        if not ipaddress.ip_address(addr).is_global:
            return 0, '', 'restricted'
        result = subprocess.run([
            'curl', '-q', '-s', '--noproxy', '*', '--resolve', f'{host}:{port}:{addr}',
            '--globoff', '--compressed', '--connect-timeout', '4', '--max-time', '9', '--max-filesize', '1048576',
            '-A', 'JobRadar-LinkCheck/1.0', '-w', '\n%{http_code}\n%{redirect_url}',
            *(['--data', urlencode(form)] if form else []),
            '--url', quote(url, safe=":/?#[]@!$&'()*+,;=%-._~"),
        ], capture_output=True, timeout=12)
        if result.returncode:
            return 0, '', {28: 'timeout', 63: 'oversize'}.get(result.returncode, 'network')
        raw, status, redirect = result.stdout.rsplit(b'\n', 2)
        encoding = 'gb18030' if re.search(br'charset=["\x27]?(gb2312|gbk|gb18030)', raw[:2000], re.I) else 'utf8'
        return int(status), raw.decode(encoding, errors='replace'), redirect.decode(errors='replace')
    except subprocess.TimeoutExpired:
        return 0, '', 'timeout'
    except (OSError, ValueError):
        return 0, '', 'network'


_CUSTOM_ZHIYE_HOSTS = {'jobs.hisense.com', 'zhaopin.ccccltd.cn', 'zhaopin.xdf.cn'}


def _normalize_title(text):
    return ''.join(text.split()).casefold() if isinstance(text, str) else ''


def _sdu_detail_target(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or parsed.hostname != 'jobcareer.sdu.edu.cn':
        return None
    query = parse_qs(parsed.query)
    path = parsed.path
    modcode = query.get('modcode', [''])[0]
    if 'recruitmentFair' in path or 'recruitmentFairId' in query or modcode == 'jygl_xjhxxck':
        controller, key = 'recruitmentFair', 'recruitmentFairId'
    elif 'recruitmentinfo' in path or 'recruitmentId' in query or modcode == 'jygl_zpxxck':
        controller, key = 'recruitmentinfo', 'recruitmentId'
    else:
        return None
    rec_id = next((query[k][0] for k in (key, 'positionDetailId', 'id') if query.get(k)), '')
    if not rec_id or not re.fullmatch(r'[A-Za-z0-9_-]{6,64}', rec_id):
        return None
    return controller, key, rec_id


def check_dynamic_detail(url, title):
    parsed = urlsplit(url)
    sdu = _sdu_detail_target(url)
    if sdu:
        controller, key, rec_id = sdu
        endpoint = f'https://jobcareer.sdu.edu.cn/f/{controller}/ajax_show'
        status, body, reason = fetch_page(endpoint, form={key: rec_id})
        if status != 200:
            return reason if not status else diagnose(status, body)
        try:
            payload = json.loads(body)
        except ValueError:
            return 'dynamic'
        if not isinstance(payload, dict):
            return 'detail_unconfirmed'
        if payload.get('state') != 1:
            msg = str(payload.get('msg') or '')
            return 'missing' if ('不存在' in msg or '审核不通过' in msg) else 'detail_unconfirmed'
        detail = (payload.get('object') or {}).get(controller)
        if not isinstance(detail, dict) or not detail.get('title'):
            return 'detail_unconfirmed'
        norm_detail = _normalize_title(detail.get('title'))
        norm_title = _normalize_title(title)
        if norm_title and norm_detail != norm_title and not (
            len(norm_title) >= 6 and (norm_title in norm_detail or norm_detail in norm_title)
        ):
            return 'detail_mismatch'
        return 'official_detail'
    if parsed.scheme == 'https' and parsed.hostname in ('goertek.hotjob.cn', 'whchem.hotjob.cn'):
        path = re.fullmatch(r'/(SU[0-9a-f]{24})/pb/posDetail\.html', parsed.path, re.I)
        query = parse_qs(parsed.query)
        post_id = query.get('postId', [''])[0]
        if not path or not re.fullmatch(r'[0-9a-f]{24}', post_id, re.I) or query.get('postType') != ['campus']:
            return 'detail_unconfirmed'
        endpoint = f'https://{parsed.hostname}/wecruit/positionInfo/listPositionDetail/{path[1]}'
        status, body, reason = fetch_page(endpoint, form={'postId': post_id})
        if status != 200:
            return reason if not status else 'detail_unconfirmed'
        try:
            payload = json.loads(body)
        except ValueError:
            return 'dynamic'
        detail = payload.get('data') if isinstance(payload, dict) else None
        if not isinstance(detail, dict) or not detail.get('postName') or not title:
            return 'detail_unconfirmed'
        if detail.get('postId') != post_id or _normalize_title(detail['postName']) != _normalize_title(title):
            return 'detail_mismatch'
        show_deliver = detail.get('showDeliverButton')
        deliver_disabled = show_deliver is not None and str(show_deliver).strip().lower() in ('false', '0')
        if str(detail.get('recruitType')) != '1' or deliver_disabled:
            return 'detail_unconfirmed'
        return 'official_detail'
    # This is the public read-only request made by the Zhiye job detail page.
    if parsed.scheme != 'https' or not (parsed.hostname.endswith('.zhiye.com') or parsed.hostname in _CUSTOM_ZHIYE_HOSTS):
        return None
    category = {'/social/detail': 1, '/campus/detail': 2}.get(parsed.path)
    jid = parse_qs(parsed.query).get('jobAdId', [''])[0]
    if not category or not title or not re.fullmatch(r'[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}', jid, re.I):
        return None
    query = urlencode({'jobAdId': jid, 'category': category, 'displayFields': '["jobAdName","Duty","Require"]'})
    status, body, reason = fetch_page(f'https://{parsed.hostname}/api/JobAd/GetJobAdInfo?{query}')
    if status != 200:
        return reason if not status else diagnose(status, body)
    try:
        payload = json.loads(body)
    except ValueError:
        return 'dynamic'
    detail = payload.get('Data') if isinstance(payload, dict) else None
    if not isinstance(detail, dict) or payload.get('Code') != 200 or detail.get('Status') != 1:
        return 'detail_unconfirmed'

    if _normalize_title(detail.get('Id')) != _normalize_title(jid) or _normalize_title(detail.get('JobAdName')) != _normalize_title(title):
        return 'detail_mismatch'
    return 'official_detail'


def probe(url, title=''):
    status, body, redirect = fetch_page(url)
    if not status:
        return redirect
    if status in (301, 302, 303, 307, 308):
        target = destination(redirect)
        if not target or urlsplit(target).hostname != urlsplit(url).hostname:
            return 'redirect'
        if re.search(r'login|passport|signin|captcha|/sso/', target, re.I):
            return 'restricted'
        if urlsplit(url).scheme == 'https' and urlsplit(target).scheme != 'https':
            return 'redirect'
        original, final = urlsplit(url), urlsplit(target)
        # SDU legacy/controller URLs redirect on-host to the static SPA form shell
        # (or to '/' when a record has been removed or rejected).
        if _sdu_detail_target(url):
            if final.path in ('/frontpage/sdu/html/recruitmentinfoForm.html', '/frontpage/sdu/html/recruitmentFairForm.html'):
                return check_dynamic_detail(url, title) or 'redirect'
            if final.path == '/' and check_dynamic_detail(url, title) == 'missing':
                return 'missing'
        # Only follow canonical redirects that preserve the listing path and parameters.
        if (final.path.rstrip('/'), final.query) != (original.path.rstrip('/'), original.query):
            return 'redirect'
        status, body, reason = fetch_page(target)
        if status != 200:
            return reason if not status else 'redirect'
    # A successful HTTP response can be the school's explicit retirement
    # notice. It invalidates this link only, not other copies of the job.
    if (status == 200 and urlsplit(url).hostname == 'career.nankai.edu.cn'
            and re.search(r'<title>\s*跳转提示\s*</title>', body)
            and re.search(r'<p class="error">\s*该信息已过期[！!]?\s*</p>', body)):
        return 'source_expired'
    result = diagnose(status, body)
    if result in ('ok', 'dynamic', 'short'):
        return check_dynamic_detail(url, title) or result
    return result


def next_check(result, previous, now):
    status = 'ok' if result in ('ok', 'official_detail') else 'unknown'
    if result == 'source_expired':
        status = 'broken'
    elif result in ('blank', 'missing'):
        repeated = (previous.get('reason') == result and
                    now - dt.datetime.fromisoformat(previous['at']) >= dt.timedelta(hours=6))
        status = 'broken' if repeated else 'suspect'
    return {'status': status, 'reason': result, 'at': now.isoformat(timespec='seconds')}


def audit(jobs, cache, now, limit):
    targets = {}
    today = now.date().isoformat()
    for job in jobs:
        event = job.get('talk_event') or {}
        if job.get('kind') == '宣讲会' and (event.get('status') == 'cancelled' or (event.get('date') or '9999') < today):
            continue
        if (job.get('listing_status') == 'withdrawn' or job.get('source_unavailable')
                or (job.get('deadline') or '9999')[:10] < today):
            continue
        url = (destination(job.get('application_url')) or destination(job.get('source_url'))
               or destination(job.get('recruitment_lookup_url')))
        if url:
            targets.setdefault(link_key(url), (url, job['source_id'], job['id'], job.get('title')))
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
    revisit = sorted((k for k in due if k in cache and cache[k]['status'] in ('unknown', 'ok')),
                     key=lambda k: cache[k]['at'])
    due = dict.fromkeys(failures[:max(1, limit // 4)] + revisit[:limit // 4]
                        + recent[:limit // 2] + sorted(recent) + revisit + failures)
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
            url, source, jid, title = targets[key]
            result = next_check(probe(url, title), cache.get(key, {}), now)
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
    labels = {'restricted': '访问受限', 'dynamic': '动态页面', 'redirect': '跳转待核实',
              'empty_list': '暂无职位', 'embedded': '图片或嵌入页', 'port': '特殊端口',
              'short': '内容过短', 'network': '网络异常', 'timeout': '超时', 'oversize': '响应过大',
              'http_error': '服务异常', 'detail_mismatch': '岗位信息不一致', 'detail_unconfirmed': '岗位状态待核实'}
    reasons = Counter(labels.get(r['reason'], r['reason']) for r in report if r['status'] == 'unknown')
    matched = sum(r['reason'] == 'official_detail' for r in report)
    summary = (f"## 岗位入口抽检\n\n去重入口 {total} 个，本次检查 {len(report)} 个。页面有内容 {counts['ok'] - matched}，官网岗位编号与名称匹配 {matched}，"
               f"疑似失效 {counts['suspect']}，确认失效 {counts['broken']}，暂无法判断 {counts['unknown']}。\n\n"
               + '待确认原因 ' + ('、'.join(f'{s} {n}' for s, n in reasons.most_common()) or '无') + '\n\n'
               + '异常来源 ' + ('、'.join(f'{s} {n}' for s, n in issues.most_common()) or '无') + '\n')
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as handle:
            handle.write(summary)
