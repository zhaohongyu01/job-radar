"""Choose recruitment links from supplied destinations with employer-specific evidence."""
from collections import Counter
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, unquote, parse_qs

EMAIL = re.compile(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}')
# Plain text often runs directly into the end of a copied portal URL.
PORTAL_SUFFIX = re.compile(
    r'^(https?://[a-z0-9.-]+\.(?:com|cn|net|org|cc|edu|gov|com\.cn|edu\.cn|gov\.cn)|https?://[a-z0-9.-]+:\d+)'
    r'(?=[（(，,】]|进行|或|进入|查看|查询|注册|在线|申请|点击|按要求|上可)', re.I)
PATH_SUFFIX = re.compile(
    r'(?<=[a-zA-Z0-9/_-])(?:进行(?:网上|岗位)?(?:报名|注册报名|投递|网申)|进入官网投递简历|投递简历|'
    r'填写(?:报名|个人)信息|查阅岗位详情|按要求如实填写|选择相应岗位|并投递《|咨询电话|以下简称|'
    r'（[^）]*$|\([^)]*办事服务大厅|→“|,下同|(?:页面|职位列表|查看招聘信息|查看|了解)$)')
JACK = {'www.offerjack.cn', 'offerjack.cn'}


def destination(value):
    """Accept absolute web links only. Preserve query strings and SPA fragments."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not re.match(r'https?://', value, re.I):
        return None
    prefix = PORTAL_SUFFIX.match(value)
    if prefix:
        value = prefix[1]
    elif not re.search(r'[?#]', value):
        slash = value.find('/', value.index('://') + 3)
        path = value[slash:] if slash >= 0 else ''
        if re.search(r'/@[\u4e00-\u9fff]', path):
            return None
        match = PATH_SUFFIX.search(path)
        if match:
            value = value[:slash + match.start()]
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        if not host or '@' in parsed.netloc or parsed.port == 0 or re.search(r'[\s\\*]', parsed.netloc):
            return None
        if not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)+', host) or host.endswith('-'):
            return None
    except ValueError:
        return None
    if host == 'invalid.uri' or host.endswith('.invalid'):
        return None
    if host in JACK and (parsed.path in ('', '/') or re.search(r'[\u4e00-\u9fff@]', unquote(parsed.path))):
        return None
    if host == 'career.upc.edu.cn' and re.search(r'/view/zpxx/[\u4e00-\u9fff]', unquote(parsed.path)):
        return None
    if host == 'mp.weixin.qq.com' and re.match(r'/s/[\u4e00-\u9fff]', unquote(parsed.path)):
        return None
    return value


def clean_job_links(row):
    """Run before deduplication so a bad primary cannot mask a valid secondary."""
    raw = row.get('structured') or {}
    old_source = row.get('source_url') or ''
    old_apply = row.get('application_url')
    source = destination(old_source)
    if row.get('source_id') == 'offerjack':
        source = source or destination(raw.get('announcementLink'))
        if not source:
            for key in ('body', 'excerpt'):
                if row.get(key):
                    row[key] = row[key].removesuffix('原招聘公告（来源提供）').rstrip()
    row['source_url'] = source or ''
    row['application_url'] = destination(old_apply)
    values = [old_apply]
    if row.get('source_id') == 'offerjack':
        values.extend((raw.get('deliveryAddress'), raw.get('announcementLink'), old_source))
    for value in values:
        if isinstance(value, str) and '@' in value and not destination(value):
            contacts = EMAIL.findall(unquote(value))
            if contacts:
                row['emails'] = list(dict.fromkeys([*(row.get('emails') or []), *contacts]))
    if row.get('links'):
        row['links'] = [dict(link, url=url) for link in row['links']
                        if isinstance(link, dict) and (url := destination(link.get('url')))]
    return (old_source, old_apply) != (row['source_url'], row['application_url'])


def link_key(url):
    return hashlib.sha256(url.encode()).hexdigest()


def load_checks():
    path = os.environ.get('JOB_LINK_CACHE')
    if path and Path(path).exists():
        try:
            return json.loads(Path(path).read_text(encoding='utf8'))
        except (OSError, ValueError) as exc:
            print(f'::warning::Skipping unreadable link checks: {exc}')
    return {}



# Smaller numbers rank higher. Only the published projection carries this policy.
ROUTE_FIELDS = ('source_priority', 'application_priority', 'application_source_name',
                'application_email', 'unverified_application_url', 'application_evidence', 'recruitment_lookup_url')
GOVERNMENT = {'jinan', 'hrss', 'gzw', 'jinan-employment', 'qdhrss', 'sdei-news',
              'sdei-jobfairs', 'sdei-civil-exams'}


def source_priority(row):
    sid = row.get('source_id') or ''
    name = row.get('source_name') or ''
    if sid in ('wondercv', 'offerjack') or row.get('provenance') == '第三方线索':
        return 5
    if sid in GOVERNMENT or re.search('政府|人社局|国资委', name):
        return 2
    if sid.startswith('jobsdufe-') or '山东财经大学' in name:
        return 3
    if (sid in ('sdu', 'upc', 'nankai') or sid.endswith(('-positions', '-announcements', '-jobs', '-talks'))
            or re.search('大学|学院|高校|学生就业服务平台', name)):
        return 4
    return 1


def unavailable(row):
    return (row.get('source_unavailable') or row.get('listing_status') == 'withdrawn'
            or row.get('detail_verification') == 'failed')


def source_order(row, checks):
    url = row.get('source_url')
    status = checks.get(link_key(url), {}).get('status') if url else None
    return (bool(unavailable(row)) or status == 'broken' or not url, source_priority(row),
            status != 'ok', status == 'suspect', '面向我校' in (row.get('title') or ''),
            -len(row.get('positions') or []), -min(len(row.get('body') or '') // 300, 20))


def channel_entry(row):
    name = row.get('source_name', '')
    return {'id': row['id'], 'identity': row.get('identity'), 'source': name,
            'source_name': name, 'title': name, 'announcement_title': row.get('title', ''),
            'url': row.get('source_url', ''), 'facts': row, 'published_at': row.get('published_at'),
            **({'application_url': row['application_url']} if row.get('application_url') else {})}


PORTAL_CONFIG = json.loads((Path(__file__).resolve().parents[1] / 'config/recruitment-portals.json')
                           .read_text(encoding='utf8'))
PORTALS = {host: re.compile(pattern, re.I) for host, pattern in PORTAL_CONFIG['portals'].items()}


def employer_key(name):
    # A campaign label is not a legal entity. Keep branch names and cities intact.
    name = re.sub(r'\s+', '', name or '')
    name = re.sub(r'[-·](?:[^-·]{0,28}专场|热招岗位|急招岗位|秋招补录|春招|秋招)$', '', name)
    return re.sub(r'(?:股份有限公司|有限责任公司|有限公司)$', '', name).casefold()


def tenant_key(url):
    # Match the tenant, never all of Moka, Hotjob or 51job. Other sites require an exact URL.
    parts = urlsplit(url)
    host = parts.hostname
    path = parts.path.strip('/').split('/')
    if (host == 'app.mokahr.com' and len(path) >= 3 and path[1] and path[2].isdigit()
            and path[0] in ('campus_apply', 'campus-recruitment', 'campus')):
        return host, path[1], path[2]
    if host == 'wecruit.hotjob.cn' and re.fullmatch(r'SU[a-f0-9]{20,32}', path[0], re.I):
        return host, path[0]
    if host in ('campus.51job.com', 'xyzp.51job.com') and re.fullmatch(r'[a-z0-9_-]+20\d\d', path[0], re.I):
        return host, path[0]
    if host == 'www.iguopin.com' and parts.path == '/company':
        tenant = parse_qs(parts.query).get('id', [''])[0]
        if tenant.isdigit():
            return host, tenant
    if host and host.endswith('.zhiye.com') and host != 'www.zhiye.com':
        return host, path[0]
    return (url,)


ALLOWED_NONSTANDARD_PORTS = frozenset({
    ('zhaopin.sinotruk.com', 8009),
    ('ehr.qdboffice.com', 7000),
})


def eligible_portal(url):
    parsed = urlsplit(url)
    if parsed.scheme != 'https' or (
        parsed.port not in (443, None)
        and (parsed.hostname, parsed.port) not in ALLOWED_NONSTANDARD_PORTS
    ):
        return False
    # A trusted hostname must not vouch for an arbitrary redirect destination.
    params = unquote(parsed.query + '&' + parsed.fragment)
    return not re.search(r'https?:|(?:^|[?&])(?:redirect(?:_uri|url)?|returnurl|target|next|url)=', params, re.I)


def recruitment_evidence(rows, checks, today):
    # Independent evidence for a third-party link can be in a different posting
    # from the same employer. Don't use the third-party source as its own proof.
    evidence = {}
    for row in rows:
        url = row.get('application_url')
        if not url or unavailable(row) or source_priority(row) == 5 or not row.get('source_id'):
            continue
        if ((row.get('deadline') or '9999')[:10] < today or not eligible_portal(url)
                or checks.get(link_key(url), {}).get('status') == 'broken'):
            continue
        company = employer_key(row.get('company'))
        if len(company) < 3 or not row.get('source_url') or not row.get('source_name'):
            continue
        if urlsplit(url).hostname in {'mp.weixin.qq.com', 'www.wjx.cn', 'v.wjx.cn', 'docs.qq.com'}:
            continue
        years = set(row.get('graduation_years') or [])
        evidence.setdefault((company, tenant_key(url)), []).append((row['source_name'], years))
    return evidence


def corroboration(row, url, evidence):
    if not eligible_portal(url):
        return None
    key = (employer_key(row.get('company')), tenant_key(url))
    years = set(row.get('graduation_years') or [])
    return next((source for source, cohorts in evidence.get(key, ())
                 if not years or not cohorts or years & cohorts), None)


def portal_match(row, url, employer_hosts):
    if not eligible_portal(url):
        return False
    host = urlsplit(url).hostname
    company = row.get('company') or ''
    if host in employer_hosts.get(company, ()):
        return True
    rule = PORTALS.get(host)
    if not rule:
        return False
    return bool(rule.fullmatch(company) or rule.fullmatch(employer_key(company)))


def directory_for(row, employer_hosts, checks):
    if source_priority(row) != 5 or unavailable(row):
        return None
    for entry in PORTAL_CONFIG['lookup']:
        url = entry['url']
        if (portal_match(row, url, employer_hosts)
                and re.search(entry.get('keyword', ''), row.get('body') or row.get('excerpt') or '')
                and checks.get(link_key(url), {}).get('status') != 'broken'):
            return entry
    return None


def select_routes(job, checks, employer_hosts, evidence):
    """Select from original facts, not the first URL copied into the aggregate."""
    original = job['primary_facts']
    rows = [original, *(entry['facts'] for entry in job['duplicate_sources'])]
    rows.sort(key=lambda row: source_order(row, checks))
    primary = rows[0]
    # Historical blank-page records keep their existing alternate-source notice.
    if original.get('source_unavailable'):
        primary = original
    job['source_priority'] = source_priority(primary)
    if len(rows) > 1:
        job['primary_facts'] = primary
        job['duplicate_sources'] = [channel_entry(r) for r in rows if r is not primary]
        for field in ('source_name', 'source_id', 'source_url', 'provenance', 'date_label'):
            if field in primary:
                job[field] = primary[field]
        if primary.get('title') and '面向我校' not in primary['title']:
            job['title'] = primary['title']
        if primary.get('body'):
            job['body'] = primary['body']
            job['excerpt'] = primary.get('excerpt') or primary['body'][:300]

    active = [r for r in rows if not unavailable(r)]
    # A syndicated entry needs corroboration. A shared ATS hostname alone
    # does not establish the employer. Require the same URL or an identified tenant.
    endorsed = set()
    domains = set()
    for row in active:
        if source_priority(row) == 5:
            continue
        endorsed.update(link.get('url') for link in row.get('links') or [] if isinstance(link, dict)
                        and re.search('投递|报名|应聘|网申', link.get('title') or ''))
        endorsed.update((row.get('application_url'), row.get('source_url')))
        for email in row.get('emails') or []:
            domain = email.rpartition('@')[2].lower()
            if '.' in domain and domain not in ('qq.com', '163.com', '126.com', 'gmail.com', 'outlook.com', 'foxmail.com', 'sina.com'):
                domains.add(domain)

    directory = directory_for(primary, employer_hosts, checks)
    options = []
    blocked = set()
    job['application_url'] = None
    for row in active:
        tier = source_priority(row)
        url = row.get('application_url')
        if tier <= 2:
            for email in row.get('emails') or []:
                if re.search(r'(?:投递|报名|应聘|简历)[^\n]{0,45}' + re.escape(email), row.get('body') or '', re.I):
                    options.append((3, row, email))
                    break
        if not url:
            continue
        parsed = urlsplit(url)
        host = parsed.hostname or ''
        # Some campaigns link to a pre-filtered list that now returns no results.
        if (tier == 5 and directory
                and (host + parsed.path.lower()).startswith(tuple(directory.get('prefer_over', [])))):
            blocked.add(url)
            continue
        same_employer = any(host == d or host.endswith('.' + d) for d in domains)
        portal = portal_match(row, url, employer_hosts)
        witness = corroboration(row, url, evidence) if tier == 5 else None
        if tier == 5 and not (eligible_portal(url) and (portal or same_employer or url in endorsed or witness)):
            blocked.add(url)
            if checks.get(link_key(url), {}).get('status') != 'broken':
                job.setdefault('unverified_application_url', url)
            continue
        if tier == 5:
            # A portal proves employer identity, not the particular role or batch.
            priority = 2 if portal or same_employer else 5
        elif tier == 1 or same_employer or portal:
            specific = row.get('kind') == '具体岗位' or re.search(r'jobAdId=|/detail/|/jobs?/\d+|positionId=', url, re.I)
            priority = 1 if specific else 2
        else:
            priority = 2 if tier == 2 else 4
        check = checks.get(link_key(url), {}).get('status')
        if check != 'broken':
            options.append((priority, row, url))
        else:
            blocked.add(url)
    for entry in job['duplicate_sources']:
        if entry.get('application_url') in blocked or unavailable(entry['facts']):
            entry['suppress_application'] = True
    if options:
        priority, provider, value = min(options, key=lambda opt: (
            opt[0], checks.get(link_key(opt[2]), {}).get('status') != 'ok', source_priority(opt[1])))
        job['application_priority'] = priority
        if provider is not primary:
            job['application_source_name'] = provider.get('source_name', '')
        if priority == 3:
            job['application_email'] = value
            job['emails'] = list(dict.fromkeys([value, *(job.get('emails') or [])]))
        else:
            job['application_url'] = value
            if source_priority(provider) == 5:
                if portal_match(provider, value, employer_hosts):
                    job['application_evidence'] = '企业名称与已核对的招聘官网匹配'
                else:
                    source = corroboration(provider, value, evidence)
                    job['application_evidence'] = ('同一单位的招聘入口也见于' + source
                                                   if source else '招聘入口与同一公告的公开来源交叉核对')
    elif original.get('application_url') and checks.get(link_key(original['application_url']), {}).get('status') == 'broken':
        # Keep the failed address for the next probe. The UI suppresses this exact URL.
        job['application_url'] = original['application_url']

    # Keep directory links separate from announcements and direct applications.
    if not options and directory:
        job['recruitment_lookup_url'] = directory['url']


def apply_checks(jobs, checks, now):
    """Only attach fresh evidence for this exact destination, after source merging."""
    counts = Counter()
    for row in jobs:
        row.pop('link_check', None)
        url = row.get('application_url') or row.get('source_url') or row.get('recruitment_lookup_url')
        if not url:
            counts['missing'] += 1
            continue
        check = checks.get(link_key(url))
        if not check or now - dt.datetime.fromisoformat(check['at']) > dt.timedelta(days=7):
            continue
        status = check['status']
        counts[status] += 1
        row['link_check'] = dict(url=url, status=status, at=check['at'])
        if check.get('reason') and check['reason'] != status:
            row['link_check']['reason'] = check['reason']
    return dict(counts)
