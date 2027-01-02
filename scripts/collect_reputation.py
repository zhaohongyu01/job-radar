"""Bounded public enterprise-page collection, independent of job collection.

Only source-provided JSON is decoded; no scripts, login, search or captcha
endpoints are executed. Public output contains short attributed excerpts, not
full posts, personal names, profiles, contacts or author IDs.
"""
import argparse
import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from bs4 import BeautifulSoup
from city_registry import cities_in_text

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = 'https://www.nowcoder.com'
CHANNELS = ('discussion', 'interview')
NORMALIZER_VERSION = 8
# Only for posts on the matching company page. Never use short forms as
# corporate identity aliases or as a reason to merge unrelated employers.
EXPERIENCE_ALIASES = {
    '中国银行': ('中行', 'BOC'),
    '中国建设银行': ('建行',),
    '中国银河证券': ('银河证券',),
    '大华股份': ('大华', '浙江大华'),
    '蒙牛乳业': ('蒙牛',),
    '迈瑞医疗': ('迈瑞',),
    '阿里巴巴集团': ('阿里',),
    '慧策（掌上先机）': ('掌上先机',),
    '哔哩哔哩': ('B站', 'b站'),
    '普华永道': ('普华', 'PwC'),
    '中芯国际': ('中芯', '中芯南方'),
    '平安产险科技中心': ('平安产险',),
    '中国联通': ('联通', '联通数科'),
    '中国移动': ('中移',),
    '国家电网': ('国网',),
    '三一重工': ('三一',),
    '58集团': ('58', '58同城'),
    '中兴通讯': ('中兴',),
    '歌尔股份': ('歌尔',),
    '万华化学': ('万华',),
    '中国重汽': ('重汽',),
    '威高集团': ('威高',),
    '烟台杰瑞石油服务集团股份有限公司': ('杰瑞', '杰瑞集团'),
    '北汽福田汽车股份有限公司': ('北汽福田',),
    '工商银行': ('工行', '中国工商银行', '工行软开'),
    '中国农业银行': ('农行', '农银金科'),
    '交通银行': ('交行',),
    '兴业银行': ('兴业',),
    '中信银行': ('中信',),
    '浦发银行': ('浦发',),
    '光大银行': ('光大',),
    '新奥集团': ('新奥',),
    '山大地纬': ('地纬',),
}
PROMO = re.compile(r'内推码|推荐码|加群|扫码|课程推广|\breferral\b|内推链接', re.I)
FIRSTHAND = re.compile(
    r'(?:我|本人)(?:曾|之前|目前|现在)?(?:在|入职|加入|来到).{0,30}(?:工作|上班|实习|任职|待过|待了|呆了|干过|干了|[一二三四五六七八九十两半\d]+\s*(?:年|个月))|'
    r'(?<!想)(?<!准备)(?<!考虑)(?<!尚未)(?<!还没)(?:入职|加入)[\u4e00-\u9fffA-Za-z0-9（）()]{2,24}.{0,10}(?:工作|上班|实习|任职|待了|呆了|干了|[一二三四五六七八九十两半\d]+\s*(?:年|个月))|'
    r'实习期间|工作了|干过|待过|离职(?:了|前|后)|在职(?:员工|期间|[一二三四五六七八九十两半\d]+\s*(?:年|个月))|老员工'
)
EXPERIENCE_TITLE = re.compile(
    r'实习体验|工作体验|工作感悟|入职体验|就职体验|离职感想|工作感受|在职体验|在职感受|工作日常|实习总结|实习感受|转正体验|工作经历分享|入职后的感受|职场体验|岗位体验|工作现状|实习生的日常|上柜体验|年审体验'
)
INTERVIEW_TITLE = re.compile(r'(?:面试|一面|二面|三面|终面|hr面)(?:体验|经历|分享|总结|记录)|面经', re.I)
FIRSTHAND_AVOID = re.compile(r'已(?:经)?离职|入职(?:时间|的?第|满|[一二三四五六七八九十两半\d]+)|亲身经历|校招生|在职')
QUESTION = re.compile(r'[?？]|有没有|有无|求问|求助|有人了解|想问|怎么样|是否|[吗么]$')
RULES = {
    'pay': (r'待遇不错|福利还不错|待遇很好|按时发薪|薪资待遇不错|薪资很有竞争力|福利很好', r'拖欠工资|降薪|工资偏低|薪资偏低|福利几乎为0|不发工资|奖金没发|没有加班费'),
    'worklife': (r'双休|不怎么加班|很少加班|工作量不大|压力也挺小|不强制加班', r'经常加班|每天加班|单休|大小周|加班到(?:晚上)?[89十]|加班严重|工作确实累'),
    'growth': (r'学到了不少|学到很多|导师对我非常好|晋升透明|培训完善|成长很快', r'学不到|晋升困难|没有晋升|没什么成长|一眼望到头'),
    'management': (r'同事都挺好相处|领导也没什么架子|氛围很好|氛围不错|沟通顺畅|同事很友好', r'溜须拍马|氛围很差|管理混乱|领导打压|沟通困难|强制末位'),
}


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def clean(value):
    return re.sub(r'\s+', ' ', BeautifulSoup(html.unescape(value or ''), 'html.parser').get_text(' ', strip=True)).strip()


def redact(text):
    text = re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '[联系方式省略]', text)
    return re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)', '[联系方式省略]', text)


def asks_for_experience(title, text):
    return bool(re.search(r'(?:工作|实习|入职)(?:体验|感受)如何[？?！!。]*$', title)
                or re.match(r'^(?:想问问|请问|求问|想问一下)(?:有没有|有无|是否|有人)', text))


def shared_experience(title):
    return bool(re.search(r'^[\w·]{2,16}(?:与|和|、|vs)[\w·]{2,16}(?:工作|实习|入职)体验', title, re.I))


def is_interview_title(title):
    return bool(
        INTERVIEW_TITLE.search(title)
        and not re.search(r'工作体验|入职体验|实习体验|在职体验|岗位体验', title)
    )


def is_experience(title, text):
    if (is_interview_title(title) or asks_for_experience(title, text)
            or QUESTION.search(title)
            or re.search(r'还没入职|尚未入职|考虑入职|想入职|准备入职|听说|据说', title)):
        return False
    return bool(FIRSTHAND.search(text) or EXPERIENCE_TITLE.search(title))


def source_time(value, now):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        seconds = value / 1000 if value > 10**11 else value
        if not 946684800 <= seconds <= now + 300:
            return None
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    except (ValueError, OverflowError, OSError):
        return None


def extract_state(document):
    soup = BeautifulSoup(document, 'html.parser')
    for node in soup.find_all('script'):
        text = (node.string or '').strip()
        if text.startswith('window.__INITIAL_STATE__='):
            # raw_decode deliberately ignores the cleanup function after JSON.
            value, _ = json.JSONDecoder().raw_decode(text.split('=', 1)[1])
            if isinstance(value, dict):
                return value
    raise ValueError('source_initial_state_missing')


def signals_for(text):
    signals = []
    for clause in re.findall(r'[^。！？!?；;\n]+[。！？!?；;]?', text):
        if not clause or QUESTION.search(clause.rstrip('。；;')) or re.search(r'听说|据说|可能|不知道|不是不|并非没有', clause):
            continue
        for dimension, (positive, negative) in RULES.items():
            pos = re.search(positive, clause)
            neg = re.search(negative, clause)
            # Negated accusations and mixed statements are left unscored.
            if neg and re.search(r'(?:没有|并未|从不|并非).{0,5}$', clause[:neg.start()]):
                neg = None
            if pos and re.search(r'(?:不|没有|并非).{0,3}$', clause[:pos.start()]):
                pos = None
            if bool(pos) == bool(neg):
                continue
            match = pos or neg
            start = max(0, match.start() - 12)
            quote = clause[start:start + 60]
            if len(clause) > start + 60:
                quote += '…'
            signal = {'dimension': dimension, 'polarity': 1 if pos else -1, 'quote': quote}
            if not any(row['dimension'] == dimension and row['polarity'] == signal['polarity'] for row in signals):
                signals.append(signal)
            if len(signals) >= 4:
                return signals
    return signals


_GENERIC_BRAND_STEMS = {
    '中国', '国家', '中华', '人民', '山东', '北京', '上海', '广东', '江苏', '浙江',
    '四川', '河南', '湖北', '湖南', '安徽', '福建', '河北', '陕西', '辽宁', '青岛', '济南',
    '科技', '信息', '电子', '能源', '建设', '交通', '金融', '银行', '证券', '保险',
    '投资', '控股', '实业', '发展', '医药', '生物', '汽车', '重工', '机械', '化工',
}


def _safe_brand_stems(names):
    aliases = []
    for raw in names:
        name = (raw or '').strip()
        if len(name) >= 2 and name not in aliases:
            aliases.append(name)
        stem = re.sub(r'(?:科技)?集团(?:有限公司|股份有限公司)?$|控股(?:集团)?(?:有限公司|股份有限公司)?$', '', name).strip()
        if len(stem) >= 2 and stem != name and stem not in _GENERIC_BRAND_STEMS and stem not in aliases:
            aliases.append(stem)
    return aliases


_JOB_BOARD_BRANDS = {
    '58', '58同城', '58集团', 'boss直聘', '智联', '智联招聘',
    '猎聘', '前程无忧', '51job', '牛客', '牛客网',
}


def indirect_employer(title, names):
    """A job board, client or supplier named in a headline need not be the employer."""
    brands = _safe_brand_stems(names)
    for name in names:
        brands.extend(EXPERIENCE_ALIASES.get(name, ()))
    board_brands = [brand for brand in brands if brand.lower() in _JOB_BOARD_BRANDS]
    if any(re.search(re.escape(brand) + r'(?:上)?(?:找到|投递|应聘|找的)', title, re.I) for brand in board_brands):
        return True
    return any(re.search(re.escape(brand) + r'(?:云)?(?:的)?(?:客户公司|供应商|外包公司|外包商|外包岗|外包员工|合作方)', title, re.I)
               for brand in brands)


def attribution_for(title, text, names):
    # Only firsthand clauses explicitly naming this employer can support scores.
    # Comparisons and transitions are retained for review, never assigned by tag.
    combined = title + '。' + text
    if indirect_employer(title, names) or shared_experience(title) or re.search(r'前公司|上家公司|相比|比起|对比|跳槽|离职后|入职慢脚', combined):
        return 'uncertain'
    aliases = _safe_brand_stems(names)
    page_aliases = []
    for name in names:
        raw_alias = EXPERIENCE_ALIASES.get(name)
        if isinstance(raw_alias, str):
            raw_alias = (raw_alias,)
        for item in raw_alias or ():
            if item and item not in page_aliases:
                page_aliases.append(item)
    if not QUESTION.search(title) and not re.search(r'如何|求职|面试|听说|想去|值得去', title):
        # Bind a short name to the experience phrase itself. Mere mentions
        # elsewhere in the post (or another employer's story) do not count.
        for alias in page_aliases:
            esc = re.escape(alias)
            if re.search(
                esc + r'[^，。！？!?；;\n]{0,12}(?:工作|实习|入职|实习入职|职场|岗位|上柜|年审)(?:体验|感受|经历分享|感悟|现状)',
                title,
                re.I,
            ) or re.search(
                r'(?:在|入职|来到|来)' + esc + r'[^，。！？!?；;\n]{0,10}(?:工作|实习|入职|干了|呆了|待了|的感受|的体验|一?年|体验)',
                title,
                re.I,
            ):
                return 'target'
        if any(re.search(
            r'(?:在|入职|说说)?' + re.escape(name)
            + r'(?:的工作经历|工作(?:的)?经历与感悟|之后的感受|的感受|实习(?:已经|的)?[一二三四五六七八九十两半\d]+个月|入职(?:满|了)?[一二三四五六七八九十两半\d]+(?:个月|年)|上岸(?:满|了)?[一二三四五六七八九十两半\d]+(?:个月|年)|做[^\s，。！？!?]{1,10}是一种什么体验)',
            title,
        ) for name in aliases):
            return 'target'
        if ('避雷' in title
                and any(name in title for name in aliases)
                and FIRSTHAND_AVOID.search(text)):
            return 'target'
    if (
        not QUESTION.search(title)
        and any(name in title for name in aliases)
        and (
            EXPERIENCE_TITLE.search(title)
            or re.search(r'工作强度|公司氛围|公司福利|成长空间|真实体验|真实感受|呆了|待了|在职|老员工', title)
        )
    ):
        return 'target'
    for name in [*aliases, *page_aliases]:
        target = re.escape(name)
        if re.search(
            r'(?:(?:我|本人)(?:曾|之前|目前|现在)?(?:在|入职|来|来到|加入)|(?:^|[，。！？!?；;\s])(?:来到|来[\u4e00-\u9fff]{1,6}的|入职|加入|今年[一二三四五六七八九十\d]+月入职|去年入职))[“\" ]*'
            + target
            + r'[^，。！？!?；;\n]{0,16}(?:工作|上班|实习|任职|待过|待了|呆了|干了|干过|在职|做[^\s，。！？!?]{1,8}|[一二三四五六七八九十两半\d]+\s*(?:年|个月))',
            text,
            re.I,
        ):
            return 'target'
        if re.search(
            r'(?:作为|身为)[“\" ]*' + target + r'[^，。！？!?；;\n]{0,10}(?:员工|老员工|在职员工|内部员工|实习生|研发|开发|算法|测试)',
            text,
            re.I,
        ):
            return 'target'
        if re.search(
            target + r'[^，。！？!?；;\n]{0,6}(?:在职员工|内部员工|老员工)(?:一枚|来答|说两句|客观评价)?',
            text,
            re.I,
        ):
            return 'target'
    return 'uncertain'


def extract_platform_score(info, basic, enterprise_id, collected_at):
    for container in (info, basic):
        if not isinstance(container, dict):
            continue
        for key in ('score', 'avgScore', 'companyScore', 'comprehensiveScore', 'totalScore'):
            raw_val = container.get(key)
            if isinstance(raw_val, bool) or raw_val is None:
                continue
            try:
                val = float(raw_val)
            except (TypeError, ValueError):
                continue
            if not (0 < val <= 100):
                continue
            scale = 5 if val <= 5 else (10 if val <= 10 else 100)
            samples = None
            for skey in ('evaluateCount', 'scoreCount', 'commentCount', 'reviewCount'):
                sc = container.get(skey)
                if isinstance(sc, int) and not isinstance(sc, bool) and sc >= 0:
                    samples = sc
                    break
            return {
                'value': round(val, 1),
                'scale': scale,
                'samples': samples,
                'checked_at': collected_at,
                'url': f'{ORIGIN}/enterprise/{enterprise_id}/discussion',
            }
    return None


def parse_page(document, enterprise_id, channel, collected_at, now=None):
    now = time.time() if now is None else now
    state = extract_state(document)
    enterprise = state.get('store', {}).get('enterprise', {})
    info = enterprise.get('enterpriseInfoNP') or {}
    basic = enterprise.get('enterpriseInfo') or {}
    if str(info.get('companyId') or basic.get('companyId')) != str(enterprise_id):
        raise ValueError('enterprise_identity_mismatch')
    names = list(dict.fromkeys(clean(info.get(key)) for key in ('companyName', 'simpleName') if clean(info.get(key))))
    if not names:
        raise ValueError('enterprise_name_missing')
    apps = [app for app in state.get('app', {}).values() if isinstance(app, dict) and isinstance(app.get('postList'), list)]
    if not apps:
        raise ValueError('public_post_list_missing')
    rows = [row for app in apps for row in app['postList']]
    records, excluded = [], 0
    exclusion_counts = {}
    def exclude(reason):
        nonlocal excluded
        excluded += 1
        exclusion_counts[reason] = exclusion_counts.get(reason, 0) + 1
    for row in rows:
        content = row.get('contentData')
        variant = 'contentData'
        if content is None and isinstance(row.get('momentData'), dict):
            variant = 'momentData'
            # Public dynamic posts use this documented-in-page variant. Keep
            # the same identity, author hash and original time conventions.
            content = dict(row['momentData'])
            content['authorId'] = content.get('userId')
            content['createTime'] = content.get('createdAt')
        if not isinstance(content, dict):
            exclude('invalid_content')
            continue
        tag = row.get('evaluateSubscript') or {}
        if tag.get('companyId') and str(tag['companyId']) != str(enterprise_id):
            exclude('other_company')  # Recommended posts are not this firm's evidence.
            continue
        if content.get('beMyOnly'):
            exclude('restricted_content')
            continue
        text, title = redact(clean(content.get('content'))), redact(clean(content.get('title')))
        if variant == 'momentData' and not title and text:
            first_clause = re.split(r'[。！？!?\n；;]', text, maxsplit=1)[0].strip()
            title = (first_clause[:36] + ('…' if len(first_clause) > 36 else '')) or text[:36]
        if not text or not title or content.get('recommendAd') or content.get('staffAnswer') or PROMO.search(title + text) or re.search(r'内推|网申|投递入口|招聘开启|招人|捞人', title):
            exclude('empty_or_promotional')
            continue
        content_id, uuid = str(content.get('id') or row.get('contentId') or ''), content.get('uuid')
        if uuid and re.fullmatch(r'[a-f0-9]{32}', str(uuid)):
            identity, url = str(uuid), f'{ORIGIN}/feed/main/detail/{uuid}'
        elif variant == 'contentData' and re.fullmatch(r'\d{1,22}', content_id):
            identity, url = content_id, f'{ORIGIN}/discuss/{content_id}'
        else:
            exclude('missing_public_identity')
            continue
        firsthand = is_experience(title, text)
        kind = 'interview' if (channel == 'interview' or is_interview_title(title)) else 'experience' if firsthand else 'question'
        city_match = re.search(r'(?:base\s*(?:在|地|于|[:：])?|工作地点[:：]|工作城市[:：]|坐标)\s*([^，。；;\n]{2,24})', text, re.I)
        work_cities = cities_in_text(city_match[1]) if city_match else ()
        role_match = re.search(r'(?:面试岗位|面试职位|工作岗位|岗位)\s*[:：]\s*([^，。；;\n]{2,35})', text)
        dept_match = re.search(r'(?:部门|事业部)\s*[:：]\s*([^，。；;\n]{2,24})', text)
        author = content.get('authorId')
        attribution = attribution_for(title, text, names) if kind == 'experience' else 'target'
        assessments = signals_for(text) if kind == 'experience' and attribution == 'target' else []
        # Store only a short excerpt; do not mirror full posts or author profiles.
        length = min(80, max(12, len(text) // 4))
        records.append({
            'id': 'nowcoder:' + identity, 'provider': 'nowcoder', 'url': url, 'title': title[:100],
            'attribution': attribution, 'excerpt': text[:length] + ('…' if len(text) > length else ''), 'kind': kind,
            **({'normalizer_version': NORMALIZER_VERSION} if attribution == 'uncertain' else {}),
            'published_at': source_time(content.get('createTime'), now), 'collected_at': collected_at,
            'city': work_cities[0] if len(work_cities) == 1 else None, 'role': role_match[1] if role_match else None,
            'department': dept_match[1] if dept_match else None,
            'contributor': hashlib.sha256(('nowcoder:' + str(author)).encode()).hexdigest()[:24] if author else None,
            'fingerprint': hashlib.sha256(re.sub(r'\W+', '', text).encode()).hexdigest(), 'signals': assessments,
        })
    platform_score = extract_platform_score(info, basic, enterprise_id, collected_at)
    return {
        'id': f'nowcoder:{enterprise_id}', 'provider': 'nowcoder', 'names': names,
        'name': clean(info.get('simpleName') or info.get('companyName')), 'legal_name': clean(info.get('companyName')),
        'source_url': f'{ORIGIN}/enterprise/{enterprise_id}/{channel}', 'records': records,
        'channel': channel, 'excluded': excluded, 'exclusion_counts': exclusion_counts, 'public_rows': len(rows), 'partial': True,
        **({'platform_score': platform_score} if platform_score else {}),
    }


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    tmp.replace(path)


class PublicClient:
    def __init__(self, config, deadline):
        self.config, self.deadline, self.last, self.requests = config, deadline, 0, 0
        self.robot = None

    def get(self, path):
        if not re.fullmatch(r'/robots\.txt|/enterprise/\d+/(?:discussion|interview)(?:\?(?:page|evaluateSubscriptTab)=\d+)?', path):
            raise ValueError('unapproved_source_path')
        remaining = self.deadline - time.monotonic()
        pause = max(0, self.config['min_interval_seconds'] - (time.monotonic() - self.last))
        if remaining <= pause + 0.2:
            raise TimeoutError('run_budget_reached')
        time.sleep(pause)
        self.last = time.monotonic()
        url = ORIGIN + path
        if path != '/robots.txt' and (not self.robot or not self.robot.can_fetch(self.config['user_agent'], url)):
            raise ValueError('robots_denied')
        request = urllib.request.Request(url, headers={'User-Agent': self.config['user_agent'], 'Accept': 'text/html,text/plain'})
        self.requests += 1
        with urllib.request.urlopen(request, timeout=min(self.config['timeout_seconds'], max(0.2, self.deadline - time.monotonic()))) as response:
            target = urllib.parse.urlsplit(response.url)
            if target.hostname != 'www.nowcoder.com' or target.scheme != 'https':
                raise ValueError('source_redirected')
            data = response.read(self.config['max_response_bytes'] + 1)
            if len(data) > self.config['max_response_bytes']:
                raise ValueError('source_response_too_large')
            return data.decode('utf-8', 'replace')

    def robots(self):
        text = self.get('/robots.txt')
        if '<html' in text.lower() or 'user-agent' not in text.lower():
            raise ValueError('robots_not_available')
        self.robot = urllib.robotparser.RobotFileParser()
        self.robot.parse(text.splitlines())


def discussion_topic_path(document, identifier, names=(), previous=None):
    """Use only an explicit public UI tab; never guess internal topic IDs."""
    candidates = []
    for link in BeautifulSoup(document, 'html.parser').select('a[href]'):
        url = urllib.parse.urlsplit(urllib.parse.urljoin(ORIGIN, link['href']))
        query = urllib.parse.parse_qs(url.query)
        if (url.scheme != 'https' or url.netloc != 'www.nowcoder.com' or
                url.path != f'/enterprise/{identifier}/discussion' or set(query) != {'evaluateSubscriptTab'} or
                len(query['evaluateSubscriptTab']) != 1 or not query['evaluateSubscriptTab'][0].isdigit()):
            continue
        title = link.get_text(' ', strip=True)
        for rank, label in enumerate(['工作强度', '公司氛围', '公司福利', '成长空间', '晋升空间', '稳定性']):
            prefixes = ['', *[name for name in names if isinstance(name, str) and name]]
            if any(re.fullmatch(re.escape(prefix) + r'\s*' + label + r'\s*(?:\d+人发布|[（(]\d+[）)])?', title) for prefix in prefixes):
                candidates.append((rank, url.path + '?evaluateSubscriptTab=' + query['evaluateSubscriptTab'][0]))
                break
    # A topic is often linked by many posts. Visit it once per cycle.
    paths = list(dict.fromkeys(path for _, path in sorted(candidates)))
    if previous in paths:
        return paths[(paths.index(previous) + 1) % len(paths)]
    return paths[0] if paths else None


def discovery_candidates(rows, history, now):
    """Diversify a tiny search budget; family keys never become identity aliases."""
    def family(name):
        return re.sub(r'(?:股份)?有限公司.*$|(?:集团)?(?:[^\s]{2,6}省)?分公司.*$|支公司.*$', '', name)
    recent = {family(name) for name, entry in history.items() if now - entry.get('attempt_epoch', 0) <= 86400}
    candidates, seen = [], set()
    for row in rows:
        name = row.get('name')
        if not isinstance(name, str) or not 2 <= len(name) <= 160:
            continue
        key = family(name) or name
        if key in seen or key in recent:
            continue
        seen.add(key)
        candidates.append(row)
    return candidates


def discover_enterprises(config, state, client):
    """Search candidates are untrusted until their exact source name matches."""
    known = {str(seed['id']) for seed in config['enterprises']}
    verified = state.setdefault('discovered_enterprises', {})
    for key, seed in verified.items():
        if key.isdigit() and key == str(seed.get('id')) and seed.get('expected_names') and key not in known:
            config['enterprises'].append(dict(seed, priority=config.get('_priorities', {}).get(key, seed.get('priority', 0))))
            known.add(key)
    outcomes = []
    history = state.setdefault('discovery_history', {})
    candidates = discovery_candidates(config.get('_needs_mapping', []), history, time.time())
    original_deadline = client.deadline
    client.deadline = min(original_deadline, time.monotonic() + 25)
    for candidate in candidates[:config.get('discovery_limit', 0)]:
        if client.deadline - time.monotonic() < 5:
            break
        name = candidate.get('name', '')
        if not isinstance(name, str) or not 2 <= len(name) <= 160:
            continue
        outcome = {'name': name, 'status': 'no_verified_match'}
        try:
            query = urllib.parse.urlencode({'format': 'rss', 'q': f'site:www.nowcoder.com/enterprise/ "{name}"'})
            req = urllib.request.Request('https://www.bing.com/search?' + query, headers={'User-Agent': config['user_agent']})
            client.requests += 1
            with urllib.request.urlopen(req, timeout=5) as response:
                if urllib.parse.urlsplit(response.url).hostname != 'www.bing.com':
                    raise ValueError('search_redirected')
                raw = response.read(250001)
            if len(raw) > 250000:
                raise ValueError('search_response_too_large')
            ids = []
            for item in ET.fromstring(raw).findall('.//item'):
                match = re.fullmatch(r'https://www\.nowcoder\.com/enterprise/(\d+)(?:/(?:discussion|interview))?/?', item.findtext('link') or '')
                if match and match[1] not in known:
                    ids.append(match[1])
            matches = []
            for key in list(dict.fromkeys(ids))[:2]:
                page = parse_page(client.get(f'/enterprise/{key}/discussion'), int(key), 'discussion', stamp())
                if name in page['names']:
                    matches.append(key)
            if len(matches) == 1:
                key = matches[0]
                seed = {'id': int(key), 'expected_names': [name], 'priority': 60}
                verified[key] = seed; config['enterprises'].append(seed); known.add(key)
                outcome.update(status='verified', id=key)
            elif len(matches) > 1:
                outcome['status'] = 'ambiguous'
        except Exception as error:
            outcome.update(status='unavailable', reason=str(error)[:100])
        history[name] = {**outcome, 'attempt_epoch': time.time()}
        outcomes.append(outcome)
    client.deadline = original_deadline
    return outcomes


def recheck_candidates(entry):
    """Excerpts can prioritize a fresh read, never establish attribution."""
    page = entry.get('channels', {}).get('discussion', {})
    return {
        row['id'] for row in page.get('records', [])
        if row.get('kind') == 'experience' and row.get('attribution') == 'uncertain'
        and row.get('normalizer_version') != NORMALIZER_VERSION
        and attribution_for(row['title'], row['excerpt'], page['names']) == 'target'
    }


def collect(config, state, state_path, budget, limit, force=False):
    if config.get('schema_version') != 1 or state.get('schema_version', 1) != 1 or not isinstance(state.get('enterprises', {}), dict):
        raise ValueError('unsupported_state_or_config')
    if state.get('normalizer_version', 1) < 3:
        # Old checkpoints contain excerpts only. Conservatively demote anything
        # that no longer demonstrates firsthand experience; never invent text.
        for entry in state.get('enterprises', {}).values():
            for page in entry.get('channels', {}).values():
                for row in page.get('records', []):
                    if row['kind'] == 'experience':
                        row['attribution'] = 'uncertain'
                        row['signals'] = []  # Old excerpts cannot prove full-post attribution.
        state['normalizer_version'] = 3
    # Titles and explicit requests suffice to exclude evidence from the cache.
    # Only a new read of the original post can add evidence.
    for entry in state.get('enterprises', {}).values():
        discussion = entry.get('channels', {}).get('discussion', {})
        for row in discussion.get('records', []):
            if row.get('kind') != 'experience':
                continue
            if is_interview_title(row['title']):
                row.update(kind='interview', attribution='target', signals=[])
            elif asks_for_experience(row['title'], row.get('excerpt', '')):
                row.update(kind='question', signals=[])
            elif shared_experience(row['title']) or indirect_employer(row['title'], discussion.get('names', [])):
                row.update(attribution='uncertain', signals=[])
    state['normalizer_version'] = NORMALIZER_VERSION
    started = time.monotonic()
    client = PublicClient(config, started + budget)
    report = {'started_at': stamp(), 'requests': 0, 'attempted': 0, 'successes': 0, 'failures': 0, 'cached': 0, 'errors': []}
    state.setdefault('schema_version', 1)
    state.setdefault('enterprises', {})
    try:
        client.robots()
    except Exception as error:
        report['errors'].append({'reason': str(error)[:160]})
        report.update(elapsed_seconds=round(time.monotonic() - started, 2), requests=client.requests)
        return state, report
    report['discovery'] = discover_enterprises(config, state, client)
    candidates = {key: recheck_candidates(entry) for key, entry in state['enterprises'].items()}
    report.update(recheck_candidates=sum(map(len, candidates.values())), rechecked=0, confirmed=0)

    def order(item):
        key = str(item['id'])
        old = state['enterprises'].get(key, {})
        # Give candidate discussions one early turn, then resume the normal age-based rotation.
        priority = bool(candidates.get(key)) and old.get('recheck_attempt') != NORMALIZER_VERSION
        return (not priority, -item.get('priority', 0), old.get('last_attempt_at', ''))

    seeds = sorted(config['enterprises'], key=order)
    consecutive_blocks = 0
    for seed in seeds:
        if report['attempted'] >= limit or time.monotonic() >= client.deadline:
            break
        key = str(seed['id'])
        old = state['enterprises'].get(key, {})
        now = time.time()
        if old.get('retry_after', 0) > now:
            continue
        # Newer attribution rules only affect posts flagged by recheck_candidates.
        # Keep unrelated v5/v6/v7 pages on the usual rotation instead of invalidating the whole cache.
        current = old.get('normalizer_version') == NORMALIZER_VERSION or (
            old.get('normalizer_version') in (5, 6, 7) and not candidates.get(key)
        )
        if not force and current and old.get('status') == 'ok' and old.get('last_success_epoch', 0) + config['cache_hours'] * 3600 > now:
            report['cached'] += 1
            continue
        entry = {**old, 'last_attempt_at': stamp()}
        channels = dict(old.get('channels', {}))
        report['attempted'] += 1
        successes = 0
        for channel in CHANNELS:
            try:
                # A source-confirmed UI tab can be read directly when the
                # generic page intermittently returns a client-only shell.
                # It replaces the first request; it never adds a third page.
                topic_id = seed.get('discussion_topic') if channel == 'discussion' else None
                if topic_id is not None and (isinstance(topic_id, bool) or not isinstance(topic_id, int) or not 0 < topic_id < 10**10):
                    raise ValueError('invalid_configured_topic')
                path = f'/enterprise/{key}/{channel}' + (f'?evaluateSubscriptTab={topic_id}' if topic_id else '')
                document = client.get(path)
                # Some public landing pages serve only the JS shell. Use the
                # second page allowance for explicit page 1, never a third request.
                can_page = not topic_id and config.get('max_pages', 1) > 1
                shell = (can_page and '__INITIAL_STATE__' not in document
                         and 'page/enterprise/main.entry.js' in document)
                if shell:
                    document = client.get(path + '?page=1')
                page = parse_page(document, seed['id'], channel, stamp())
                page['pages_read'] = 1
                page['pagination_status'] = 'first_page_only'
                page['first_page_mode'] = 'public_experience_topic' if topic_id else 'generic'
                if shell:
                    page['first_page_mode'] = 'explicit_page_one'
                previous = channels.get(channel, {})
                topic = None
                if channel == 'discussion' and can_page:
                    page['last_topic'] = previous.get('last_topic')
                    if not shell:
                        topic = discussion_topic_path(document, key, page['names'], page['last_topic'])
                if can_page and not shell and (topic or page['public_rows']):
                    try:
                        if topic:
                            page['last_topic'] = topic
                        following = parse_page(client.get(topic or f'/enterprise/{key}/{channel}?page=2'), seed['id'], channel, stamp())
                        if following['legal_name'] != page['legal_name']:
                            raise ValueError('following_page_company_changed')
                        old_ids = {row['id'] for row in page['records']}
                        new_rows = [row for row in following['records'] if row['id'] not in old_ids]
                        page['pages_read'] = 2
                        page['pagination_status'] = 'advanced' if new_rows else 'repeated_or_empty'
                        page['second_page_mode'] = 'public_experience_topic' if topic else 'pagination'
                        page['records'].extend(new_rows)
                    except Exception as error:
                        page['pagination_status'] = 'unavailable'
                        report['errors'].append({'enterprise': key, 'channel': channel, 'reason': 'pagination:' + str(error)[:100]})
                if not any(clean(name) in page['names'] for name in seed['expected_names']):
                    raise ValueError('configured_company_name_changed')
                if any(previous.get('legal_name') and previous['legal_name'] != page['legal_name'] for previous in channels.values()):
                    raise ValueError('enterprise_legal_name_changed')
                if channel == 'discussion':
                    entry['normalizer_version'] = NORMALIZER_VERSION
                    for row in page['records']:
                        if row['id'] in candidates.get(key, ()):
                            report['rechecked'] += 1
                            if row['kind'] == 'experience' and row['attribution'] == 'target':
                                report['confirmed'] += 1
                # Retain unseen older records without refreshing their timestamps.
                previous_records = {row['id']: row for row in previous.get('records', [])}
                for row in page['records']:
                    previous_records[row['id']] = row
                page['records'] = sorted(previous_records.values(), key=lambda row: row.get('published_at') or '', reverse=True)[:120]
                page['last_success_at'] = stamp()
                report.setdefault('page_diagnostics', []).append({
                    'enterprise': key, 'channel': channel, 'public_rows': page['public_rows'],
                    'excluded': page['excluded'], 'exclusion_counts': page.get('exclusion_counts', {}),
                    'retained_records': len(page['records']), 'pagination_status': page['pagination_status'],
                    'second_page_mode': page.get('second_page_mode'),
                    'first_page_mode': page['first_page_mode'],
                })
                if page.get('platform_score'):
                    entry['platform_score'] = page['platform_score']
                channels[channel] = page
                successes += 1
                consecutive_blocks = 0
            except TimeoutError:
                report['errors'].append({'enterprise': key, 'channel': channel, 'reason': 'run_budget_reached'})
                break
            except Exception as error:
                reason = str(error)[:160]
                report['failures'] += 1
                report['errors'].append({'enterprise': key, 'channel': channel, 'reason': reason})
                entry['last_error'] = reason
                consecutive_blocks += 1
                # Try the independent next channel, without retrying this page.
                if consecutive_blocks >= 3:
                    break
        if candidates.get(key):
            entry['recheck_attempt'] = NORMALIZER_VERSION
        entry['channels'] = channels
        if successes:
            report['successes'] += 1
            entry['last_success_at'] = stamp()
            entry['last_success_epoch'] = time.time()
            entry['status'] = 'partial' if successes < len(CHANNELS) else 'ok'
            entry.pop('last_error', None) if successes == len(CHANNELS) else None
        else:
            entry['status'] = 'failed'
        entry['retry_after'] = time.time() + (4 * 3600 if successes < len(CHANNELS) else 0)
        state['enterprises'][key] = entry
        atomic_json(state_path, state)
        if consecutive_blocks >= 3:
            report['errors'].append({'reason': 'source_cooling_after_consecutive_failures'})
            break
    report.update(elapsed_seconds=round(time.monotonic() - started, 2), requests=client.requests)
    return state, report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--state', default='data/reputation/state.json')
    parser.add_argument('--report', default='data/reputation/report.json')
    parser.add_argument('--config', default=str(ROOT / 'config/reputation-sources.json'))
    parser.add_argument('--budget', type=float, default=180)
    parser.add_argument('--limit', type=int, default=30)
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--queue')
    args = parser.parse_args()
    if not 1 <= args.budget <= 600 or not 1 <= args.limit <= 100:
        parser.error('budget must be 1–600 seconds and limit 1–100 enterprises')
    config = json.loads(Path(args.config).read_text(encoding='utf-8'))
    state_path = Path(args.state)
    state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {'schema_version': 1, 'enterprises': {}}
    if args.queue:
        queue = json.loads(Path(args.queue).read_text(encoding='utf-8'))
        if queue.get('schema_version') != 1 or not isinstance(queue.get('enterprises'), list):
            raise ValueError('unsupported_enterprise_queue')
        config['_needs_mapping'] = queue.get('needs_mapping', [])
        priorities = {str(row['id']): row['priority'] for row in queue['enterprises']}
        config['_priorities'] = priorities
        allowed = {str(seed['id']) for seed in config['enterprises']} | set(state.get('discovered_enterprises', {}))
        if set(priorities) - allowed or any(not isinstance(value, (int, float)) or not 0 <= value <= 200 for value in priorities.values()):
            raise ValueError('invalid_enterprise_queue_identity_or_priority')
        config['enterprises'] = [dict(seed, priority=priorities.get(str(seed['id']), 0)) for seed in config['enterprises']]
    state, report = collect(config, state, state_path, args.budget, args.limit, args.force)
    atomic_json(state_path, state)
    atomic_json(Path(args.report), report)
    print(json.dumps({key: value for key, value in report.items() if key != 'errors'}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
