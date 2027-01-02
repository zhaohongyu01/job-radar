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
from job_links import ALLOWED_NONSTANDARD_PORTS, destination, link_key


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
    if re.match(r'(Unexpected Application Error! )?404\b|^(?:操作失败[!！]?\s*)?(?:该|本)?(?:招聘)?(?:信息|公告|职位|岗位|页面)(?:已被删除|已撤回|不存在|已下线|未审核通过)', text, re.I):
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


def fetch_page(url, *, form=None, json_body=None, headers=None):
    """Pin each public address separately, including after a redirect."""
    parsed = urlsplit(url)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == 'https' else 80)
    if port not in (80, 443) and (host, port) not in ALLOWED_NONSTANDARD_PORTS:
        return 0, '', 'port'
    if parsed.fragment.startswith(('/', '!')) or (
        host == 'ehr.qdboffice.com' and parsed.fragment.startswith('job=')
    ):
        return 0, '', 'dynamic'
    try:
        addr = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        if not ipaddress.ip_address(addr).is_global:
            return 0, '', 'restricted'
        extra_args = []
        for header_name, header_val in (headers or {}).items():
            extra_args.extend(['-H', f'{header_name}: {header_val}'])
        if form:
            extra_args.extend(['--data', urlencode(form)])
        elif json_body is not None:
            extra_args.extend(['-H', 'Content-Type: application/json', '--data', json.dumps(json_body, ensure_ascii=False)])
        result = subprocess.run([
            'curl', '-q', '-s', '--noproxy', '*', '--resolve', f'{host}:{port}:{addr}',
            '--globoff', '--compressed', '--connect-timeout', '4', '--max-time', '9', '--max-filesize', '1048576',
            '-A', 'JobRadar-LinkCheck/1.0', '-w', '\n%{http_code}\n%{redirect_url}',
            *extra_args,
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


_CUSTOM_ZHIYE_HOSTS = {'jobs.hisense.com', 'zhaopin.ccccltd.cn', 'zhaopin.xdf.cn', 'zhaopin.joyoung.com'}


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
    if parsed.scheme == 'https' and parsed.hostname in ('goertek.hotjob.cn', 'whchem.hotjob.cn', 'bloomagebiotech.hotjob.cn'):
        path = re.fullmatch(r'/(SU[0-9a-f]{24})/pb/posDetail\.html', parsed.path, re.I)
        query = parse_qs(parsed.query)
        post_id = query.get('postId', [''])[0]
        post_types = query.get('postType') or []
        expected_recruit_type = {'campus': '1', 'society': '2'}.get(post_types[0]) if len(post_types) == 1 else None
        if not path or not re.fullmatch(r'[0-9a-f]{24}', post_id, re.I) or not expected_recruit_type:
            return 'detail_unconfirmed'
        if parsed.hostname in ('goertek.hotjob.cn', 'whchem.hotjob.cn') and expected_recruit_type != '1':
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
        if str(detail.get('recruitType')) != expected_recruit_type or deliver_disabled:
            return 'detail_unconfirmed'
        return 'official_detail'
    if parsed.scheme == 'https' and parsed.hostname == 'sdhjjt.zhaopin.com':
        frag_path, _, frag_query = parsed.fragment.partition('?')
        job_id = parse_qs(frag_query).get('id', [''])[0]
        if frag_path != '/pages/position-detail/index' or not re.fullmatch(r'[0-9a-f]{16,64}', job_id, re.I):
            return None
        endpoint = f'https://zkapi.zhaopin.com/zhaokao/api/site/portal/pc/job-info/{job_id}'
        status, body, reason = fetch_page(
            endpoint,
            headers={'Origin': 'https://sdhjjt.zhaopin.com', 'Referer': 'https://sdhjjt.zhaopin.com/'},
        )
        if status != 200:
            return reason if not status else diagnose(status, body)
        try:
            payload = json.loads(body)
        except ValueError:
            return 'dynamic'
        if not isinstance(payload, dict) or payload.get('code') != 200:
            return 'detail_unconfirmed'
        detail = payload.get('data')
        if detail is None or (isinstance(detail, dict) and str(detail.get('status')) != '1'):
            return 'missing'
        if not isinstance(detail, dict) or not detail.get('jobName'):
            return 'detail_unconfirmed'
        if str(detail.get('id')) != job_id or (title and _normalize_title(detail.get('jobName')) != _normalize_title(title)):
            return 'detail_mismatch'
        return 'official_detail'
    if parsed.scheme == 'https' and parsed.hostname == 'zhaopin.sinotruk.com' and parsed.port == 8009:
        match = re.fullmatch(r'/socialRecruit/item/(\d{6,32})', parsed.fragment)
        if not match:
            return None
        pub_id = match[1]
        endpoint = (
            'https://zhaopin.sinotruk.com:8009/hrapi/hr.recruit/data/'
            f'hrSrPositionPublished/selectByPublishItemId?publishItemId={pub_id}'
        )
        status, body, reason = fetch_page(endpoint, headers={'Referer': 'https://zhaopin.sinotruk.com:8009/'})
        if status != 200:
            return reason if not status else diagnose(status, body)
        try:
            payload = json.loads(body)
        except ValueError:
            return 'dynamic'
        if not isinstance(payload, dict) or not payload.get('publishItemId'):
            return 'missing'
        if str(payload.get('putStatus')) != '1' or payload.get('isDelete') not in (0, '0', False, None):
            return 'missing'
        if str(payload.get('publishItemId')) != pub_id or (title and _normalize_title(payload.get('positionName')) != _normalize_title(title)):
            return 'detail_mismatch'
        return 'official_detail'
    if parsed.scheme == 'https' and parsed.hostname == 'ehr.qdboffice.com' and parsed.port == 7000:
        match = re.fullmatch(r'job=(\d{6,32})', parsed.fragment)
        if not match:
            return None
        job_id = match[1]
        endpoint = 'https://ehr.qdboffice.com:7000/api/ciic-ihr-rcr-service/rcr-positionLibrary/query-rcr-door-list'
        status, body, reason = fetch_page(
            endpoint,
            json_body={
                'page': 1, 'limit': 20, 'total': 0, 'filters': [],
                'condition': {'reqType': '', 'plName': title or '', 'plType': [], 'dept': [], 'workExp': []},
            },
            headers={'Priority-Value': 'default'},
        )
        if status != 200:
            return reason if not status else diagnose(status, body)
        try:
            payload = json.loads(body)
        except ValueError:
            return 'dynamic'
        data = payload.get('data') if isinstance(payload, dict) else None
        records = data.get('records') if isinstance(data, dict) else None
        if str(payload.get('code')) != '0' or not isinstance(records, list):
            return 'detail_unconfirmed'
        hit = next((rec for rec in records if isinstance(rec, dict) and str(rec.get('id')) == job_id), None)
        if hit:
            if title and _normalize_title(hit.get('plName')) != _normalize_title(title):
                return 'detail_mismatch'
            return 'official_list'
        total = int(data.get('total') or 0)
        return 'missing' if total <= len(records) else 'detail_unconfirmed'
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
        if redirect == 'dynamic':
            return check_dynamic_detail(url, title) or redirect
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
            and re.search(r'<p class="error">\s*(?:该信息已过期|该招聘信息未审核通过|该信息不存在)[！!]?\s*</p>', body)):
        return 'source_expired'
    result = diagnose(status, body)
    if result in ('ok', 'dynamic', 'short'):
        return check_dynamic_detail(url, title) or result
    return result


_TRANSIENT_REASONS = frozenset({'timeout', 'network'})
_STRUCTURAL_UNKNOWN_REASONS = frozenset({'restricted', 'port'})


def next_check(result, previous, now):
    if (result in _TRANSIENT_REASONS
            and previous.get('status') in ('ok', 'suspect', 'broken')
            and previous.get('at')):
        # Preserve prior conclusive verification without extending its age.
        return dict(previous)
    status = 'ok' if result in ('ok', 'official_detail', 'official_list') else 'unknown'
    if result == 'source_expired':
        status = 'broken'
    elif result in ('blank', 'missing'):
        repeated = (previous.get('reason') == result and
                    now - dt.datetime.fromisoformat(previous['at']) >= dt.timedelta(hours=6))
        status = 'broken' if repeated else 'suspect'
    return {'status': status, 'reason': result, 'at': now.isoformat(timespec='seconds')}


def _iso_day(value):
    text = str(value or '').strip()[:10]
    return text if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', text) else ''


def select_targets(jobs, cache, now, limit):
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
        if not url:
            continue
        key = link_key(url)
        pub_day = _iso_day(job.get('published_at'))
        deadline_day = _iso_day(job.get('deadline'))
        existing = targets.get(key)
        if existing is None:
            targets[key] = [url, job['source_id'], job['id'], job.get('title'), pub_day, deadline_day]
        else:
            if pub_day and (not existing[4] or pub_day > existing[4]):
                existing[4] = pub_day
            if deadline_day and (not existing[5] or deadline_day < existing[5]):
                existing[5] = deadline_day
    pruned_cache = {k: v for k, v in cache.items() if k in targets}
    due = []
    for key in targets:
        old = pruned_cache.get(key, {})
        age = now - dt.datetime.fromisoformat(old['at']) if old else None
        if old.get('status') == 'unknown' and old.get('reason') in _TRANSIENT_REASONS:
            hours = 2
        elif old.get('status') == 'unknown' and old.get('reason') in _STRUCTURAL_UNKNOWN_REASONS:
            hours = 168
        else:
            hours = {'suspect': 6, 'broken': 24, 'unknown': 48, 'ok': 144}.get(old.get('status'), 0)
        if age is None or age >= dt.timedelta(hours=hours):
            due.append(key)

    recent_pub_cutoff = (now.date() - dt.timedelta(days=2)).isoformat()
    soon_deadline_cutoff = (now.date() + dt.timedelta(days=7)).isoformat()

    def recent_priority(key):
        pub_day, deadline_day = targets[key][4], targets[key][5]
        is_new = bool(pub_day and pub_day >= recent_pub_cutoff)
        is_urgent = bool(deadline_day and today <= deadline_day <= soon_deadline_cutoff)
        tier = 0 if is_new else 1 if is_urgent else 2
        pub_rank = -int(pub_day.replace('-', '')) if pub_day else 0
        dl_rank = int(deadline_day.replace('-', '')) if deadline_day else 99999999
        return (tier, dl_rank if tier == 1 else pub_rank, pub_rank, key)

    failures = sorted((k for k in due if pruned_cache.get(k, {}).get('status') in ('suspect', 'broken')),
                      key=lambda k: pruned_cache[k]['at'])
    timeouts = sorted((k for k in due if pruned_cache.get(k, {}).get('status') == 'unknown'
                       and pruned_cache.get(k, {}).get('reason') in _TRANSIENT_REASONS),
                      key=lambda k: pruned_cache[k]['at'])
    revisit = sorted((k for k in due if k in pruned_cache and pruned_cache[k]['status'] in ('unknown', 'ok')
                      and not (pruned_cache[k]['status'] == 'unknown'
                               and pruned_cache[k].get('reason') in _TRANSIENT_REASONS)),
                     key=lambda k: (
                         1 if pruned_cache[k].get('reason') in _STRUCTURAL_UNKNOWN_REASONS else 0,
                         0 if pruned_cache[k]['status'] == 'unknown' else 1,
                         pruned_cache[k]['at'],
                     ))
    recent = sorted((k for k in due if k not in pruned_cache), key=recent_priority)

    # Recheck failures and prior timeouts first, then newest/soon-expiring listings and oldest revisits.
    ordered = dict.fromkeys(
        failures[:max(1, limit // 4)]
        + timeouts[:max(1, limit // 2)]
        + revisit[:max(1, limit // 4)]
        + recent[:limit // 2]
        + timeouts
        + recent
        + revisit
        + failures
    )
    by_host = defaultdict(list)
    selected_items = []
    for key in ordered:
        url, source, jid, title, _, _ = targets[key]
        host = urlsplit(url).hostname
        if len(by_host[host]) >= 8:
            continue
        by_host[host].append(key)
        selected_items.append({'key': key, 'url': url, 'source': source, 'job_id': jid, 'title': title or ''})
        if len(selected_items) >= limit:
            break
    return selected_items, pruned_cache, len(targets)


def run_plan(selected_items, cache, now):
    cache = dict(cache)
    by_host = defaultdict(list)
    for item in selected_items:
        by_host[urlsplit(item['url']).hostname].append(item)

    def check_host(items):
        batch = []
        for item in items:
            if batch:
                time.sleep(0.6)
            raw_reason = probe(item['url'], item.get('title', ''))
            previous = cache.get(item['key'], {})
            next_entry = next_check(raw_reason, previous, now)
            batch.append((item, raw_reason, previous, next_entry))
        return batch

    outcomes = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for batch in pool.map(check_host, by_host.values()):
            outcomes.extend(batch)

    transient_count = sum(1 for _, raw_reason, _, _ in outcomes if raw_reason in _TRANSIENT_REASONS)
    mass_timeout = bool(outcomes) and transient_count * 2 >= len(outcomes)
    now_iso = now.isoformat(timespec='seconds')
    report = []
    for item, raw_reason, previous, next_entry in outcomes:
        key = item['key']
        is_transient = raw_reason in _TRANSIENT_REASONS
        preserved = (is_transient and previous.get('status') in ('ok', 'suspect', 'broken')
                     and bool(previous.get('at')))
        if is_transient and mass_timeout:
            entry_for_report = {
                'status': 'unknown',
                'reason': raw_reason,
                'at': now_iso,
                'source': item['source'],
                'job_id': item['job_id'],
                'cache_skipped': True,
            }
            if preserved:
                entry_for_report['preserved_status'] = previous['status']
            report.append(entry_for_report)
            continue
        cache[key] = next_entry
        if preserved:
            report.append({
                'status': 'unknown',
                'reason': raw_reason,
                'at': now_iso,
                'source': item['source'],
                'job_id': item['job_id'],
                'preserved_status': previous['status'],
            })
        else:
            report.append(dict(next_entry, source=item['source'], job_id=item['job_id']))
    return cache, report, mass_timeout


def audit(jobs, cache, now, limit):
    selected_items, pruned_cache, total = select_targets(jobs, cache, now, limit)
    updated_cache, report, _ = run_plan(selected_items, pruned_cache, now)
    return updated_cache, report, total


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', default='https://sites-project.job-radar.workers.dev')
    parser.add_argument('--cache', type=Path, default=Path('data/link-checks.json'))
    parser.add_argument('--limit', type=int, default=180)
    parser.add_argument('--prepare-plan', type=Path, default=None)
    parser.add_argument('--plan', type=Path, default=None)
    args = parser.parse_args()
    old = json.loads(args.cache.read_text(encoding='utf8')) if args.cache.exists() else {}
    now = dt.datetime.now(TZ)
    if args.prepare_plan:
        snapshot = load_snapshot(args.site)
        selected_items, pruned_cache, total = select_targets(snapshot['jobs'], old, now, args.limit)
        args.cache.parent.mkdir(parents=True, exist_ok=True)
        args.cache.write_text(json.dumps(pruned_cache, separators=(',', ':')), encoding='utf8')
        args.prepare_plan.parent.mkdir(parents=True, exist_ok=True)
        args.prepare_plan.write_text(
            json.dumps({'total': total, 'items': selected_items}, ensure_ascii=False, separators=(',', ':')),
            encoding='utf8',
        )
        print(f'Prepared {len(selected_items)} link checks from {total} deduplicated targets.')
        raise SystemExit(0)
    if args.plan:
        plan_data = json.loads(args.plan.read_text(encoding='utf8'))
        total = int(plan_data.get('total') or 0)
        cache, report, mass_timeout = run_plan(plan_data.get('items') or [], old, now)
    else:
        snapshot = load_snapshot(args.site)
        selected_items, pruned_cache, total = select_targets(snapshot['jobs'], old, now, args.limit)
        cache, report, mass_timeout = run_plan(selected_items, pruned_cache, now)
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
    listed = sum(r['reason'] == 'official_list' for r in report)
    list_note = f'，官网在招列表核实 {listed}' if listed else ''
    skipped_note = ''
    if mass_timeout:
        transient_n = sum(r.get('reason') in _TRANSIENT_REASONS for r in report)
        skipped_note = f'\n\n> 出口异常保护：本轮网络超时占比过高（{transient_n}/{len(report)}），已跳过写入超时缓存，正常核验与历史结论均已保留。\n'
    summary = (f"## 岗位入口抽检\n\n去重入口 {total} 个，本次检查 {len(report)} 个。页面有内容 {counts['ok'] - matched - listed}，官网岗位编号与名称匹配 {matched}{list_note}，"
               f"疑似失效 {counts['suspect']}，确认失效 {counts['broken']}，暂无法判断 {counts['unknown']}。\n\n"
               + '待确认原因 ' + ('、'.join(f'{s} {n}' for s, n in reasons.most_common()) or '无') + '\n\n'
               + '异常来源 ' + ('、'.join(f'{s} {n}' for s, n in issues.most_common()) or '无') + skipped_note + '\n')
    print(summary)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf8') as handle:
            handle.write(summary)
