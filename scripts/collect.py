"""Bounded, repeatable announcement collection. No login or application submission.

python scripts/collect.py --pages 8 --days 30
Source failures preserve old records and their last successful verification.
"""
from __future__ import annotations
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import copy
import datetime as dt
import gzip
import hashlib
import html as html_lib
import http.client
import http.cookiejar
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import collector_runtime
from collection_plan import SdeiDetailSystemError, summarize_pending_queue
import job_links
from collections import Counter
from campus_talks import (SDU_BASE, SDU_CALENDAR, SDU_RECRUITMENT, sdu_page, sdu_record_id,
                          sdu_recruitment_body, bysjy_calendar,
                         sdnu_graduate_list, sdnu_graduate_event)
from bs4 import BeautifulSoup
from collector_runtime import bounded_read, bounded_request, pace, remaining, retry_request
from city_registry import (CITIES, PROVINCE_CITIES, CODE_CITY, cities_in_text,
                           work_cities, resolve_event_city, resolve_event_school, collection_cities)
from external_calendars import nankai_calendar, nankai_event, pku_calendar, js91_calendar, tongji_calendar, jysd_calendar, hdu_home_calendar, check_jysd_robots, scu_calendar, check_scu_robots, public_calendar_source, public_home_calendar, check_home_calendar_robots, sjtu_online_calendar
from opportunity_facts import employment_type, availability_evidence
from employer_identity import employer_identity, effective_dedup_company, official_brand

ROOT = Path(__file__).resolve().parents[1]
TZ = dt.timezone(dt.timedelta(hours=8))
LOCATION_LABEL = r'(?:工作地点|工作地址|上班地点|上班地址|工作城市|岗位地点|工作地域|招聘地点|招聘机构|工作区域|意向工作地|意向城市|工作地|招聘城市|所属分行|所属分公司)'
PROVINCES_LIST = list(PROVINCE_CITIES) + ['香港', '澳门', '台湾']

try:
    from parse_positions import extract_all_positions, enrich_job_with_positions, deduplicate_positions, split_majors
except ImportError:
    try:
        from scripts.parse_positions import extract_all_positions, enrich_job_with_positions, deduplicate_positions, split_majors
    except ImportError:
        def extract_all_positions(html, **kw): return []
        def enrich_job_with_positions(job, positions): return job
        def deduplicate_positions(positions): return positions
        def split_majors(text): return []


def extract_locations_from_text(evidence, text, title='', company=''):
    # Historical projections used company-name hints as work facts. Demote
    # them before reading any explicit location, including after a cold restore.
    evidence = [re.sub(r'^工作地点[：:]?', '用人单位所在地：', line)
                if re.search(r'标题/单位标注地点|标题/单位明确企事业单位或机构', line)
                else re.sub(r'^工作地点[：:]?', '分支机构线索：', line)
                if '标题/单位明确分支机构' in line else line for line in evidence]
    lines = text.splitlines()
    for index, line in enumerate(lines):
        m = re.search(LOCATION_LABEL + r'[\]】 ：:\t]*(.*)', line)
        if m:
            value = m[1].strip() or (lines[index + 1] if index + 1 < len(lines) else '')
            if value and len(value) >= 2 and not re.match(r'^(?:详见|点击|扫码|请先|岗位表$)', value):
                evidence.append('工作地点：' + value[:1200])

    name_scope = f"{title} {company}"
    for city in cities_in_text(name_scope):
        if re.search(rf'{city}(?:市)?(?:分行|分公司|支行|管辖行)', name_scope):
            evidence.append(f'分支机构线索：{city}（标题/单位明确分支机构）')
        if re.search(rf'[（(]{city}(?:市)?[）)]', name_scope):
            evidence.append(f'用人单位所在地：{city}（标题/单位标注地点）')
    explicit_cities = work_cities(evidence)

    for city in cities_in_text(name_scope):
        if re.search(
            rf'(?:^|[（(山东省]{{0,4}}){city}(?:市)?'
            r'[一二三四五六七八九十\u4e00-\u9fa5]{0,10}?'
            r'(?:医院|幼保院|妇幼保健院|疾控中心|疾病预防控制|卫生院|卫生健康|卫健|急救中心|血站|'
            r'中小学|小学|初中|高中|中学|实验学校|师范附属|职业学院|职业技术学院|技工学校|技师学院|'
            r'设计院|研究院|规划院|勘察院|科研院|勘测院|科学院|农科院|林科院|'
            r'水务|热电|公交|地铁|轨道交通|交投|城投|城建|建投|国投|产投|发投|文旅|环保|水利|'
            r'机关事务|人才服务|公证处|生态环境|市场监管|医疗保障|住房公积金|自然资源|住房和城乡建设|民政局|司法局|财政局|教育局|卫健委|'
            r'管理委员会|管委会|街道办事处|委员会|局|所|中心|站|队|台|馆|社)',
            name_scope,
        ):
            if not explicit_cities:
                evidence.append(f'工作地点：{city}（标题/单位明确企事业单位或机构）')
            elif city not in explicit_cities:
                evidence.append(f'用人单位所在地：{city}（机构隶属地，以正文工作地点为准）')

    for province in PROVINCES_LIST:
        if re.search(rf'{province}(?:省)?(?:分行|分公司|分院|管辖行)', name_scope):
            evidence.append(f'工作地点：{province}省各分支机构（标题/单位明确机构）')

    return filter_institution_locations(list(dict.fromkeys(evidence)))


def filter_institution_locations(evidence):
    explicit = work_cities(evidence)
    if not explicit:
        return list(evidence)
    res = []
    for s in evidence:
        if s.endswith('（标题/单位明确企事业单位或机构）'):
            m = re.match(r'^工作地点：([^\(]+)', s)
            if m:
                city = m.group(1).strip()
                if city not in explicit:
                    res.append(f'用人单位所在地：{city}（机构隶属地，以正文工作地点为准）')
                    continue
        res.append(s)
    return res

SOURCES = [
    {'id': 'nankai', 'name': '南开大学就业网', 'url': 'https://career.nankai.edu.cn/correcruit/index.html'},
    {'id': 'jinan', 'name': '济南市政府 · 求职招聘', 'url': 'https://www.jinan.gov.cn/zt/2025nzt/yhyshj/rcbf/qzzp/index.html'},
    {'id': 'sdu', 'name': '山东大学就业信息网', 'url': SDU_RECRUITMENT, 'adapter': 'sdu_jobs'},
    {'id': 'hrss', 'name': '济南市人社局 · 事业单位招聘',
     'url': 'https://jnhrss.jinan.gov.cn/col/col18625/index.html', 'adapter': 'jinan_cms',
     'cms_web_id': '16', 'cms_page_id': '18625', 'cms_tag_id': '当前栏目标题',
     'cms_tpl_set_id': 'MAMvqpH003gztRDn5troz', 'allow_empty_pages': True,
     'exclude_title_re': r'拟聘|拟录用|录用名单|名单公示|结果公示|体检通知|递补|资格复审|面试|笔试|成绩|考察'},
    {'id': 'jinan-employment', 'name': '济南人社 · 公共就业招聘',
     'url': 'https://jnhrss.jinan.gov.cn/col/col18309/index.html', 'adapter': 'jinan_cms',
     'cms_web_id': '16', 'cms_page_id': '18309', 'cms_tag_id': '当前栏目标题',
     'cms_tpl_set_id': 'MAMvqpH003gztRDn5troz', 'allow_empty_pages': True,
     'include_title_re': r'招聘|招募|岗位|就业大集|求职',
     'exclude_title_re': r'拟聘|拟录用|录用名单|名单公示|结果公示|体检通知|递补|资格复审|面试|笔试|成绩|考察|圆满举办|成功举办|活动回顾'},
    {'id': 'gzw', 'name': '济南市国资委 · 国企招聘',
     'url': 'https://jngzw.jinan.gov.cn/col/col23870/index.html', 'adapter': 'jinan_cms',
     'cms_web_id': '37', 'cms_page_id': '23870', 'cms_tag_id': '信息标题',
     'cms_tpl_set_id': 'qRnIbtU5GwoFGC9hjemFn', 'allow_empty_pages': True,
     'exclude_title_re': r'拟聘|拟录用|录用名单|名单公示|结果公示|体检通知|递补|资格复审|面试|笔试|成绩|考察'},
]
SOURCES.append({'id': 'sdu-talks', 'name': '山东大学 · 宣讲会', 'url': SDU_CALENDAR,
                'adapter': 'sdu_talks', 'channel': 'talks', 'allow_empty_pages': True})
SOURCES.extend([
    {'id': 'nankai-talks', 'name': '南开大学 · 官方宣讲日历',
     'url': 'https://career.nankai.edu.cn/recruitment/index2.html',
     'adapter': 'nankai_talks', 'channel': 'talks', 'school_name': '南开大学', 'calendar_pagination_version': 1},
    {'id': 'pku-talks', 'name': '北京大学 · 官方招聘日历',
     'url': 'https://scc.pku.edu.cn/frontpage/pku/html/recruitmentFairList.html?fairType=1',
     'adapter': 'pku_talks', 'channel': 'talks', 'school_name': '北京大学', 'allow_empty_pages': True},
    {'id': 'nuist-talks', 'name': '南京信息工程大学 · 官方宣讲日历',
     'url': 'https://nuist.91job.org.cn/sub-station/lectureList?xxdm=10300',
     'adapter': 'js91_talks', 'channel': 'talks', 'school_name': '南京信息工程大学', 'school_code': '10300', 'allow_empty_pages': True},
])
SOURCES.append({'id': 'tongji-talks', 'name': '同济大学 · 宣讲日历',
    'url': 'https://tj91.tongji.edu.cn/frontpage/tongji/html/recruitmentFairList.html',
    'school_name': '同济大学', 'adapter': 'tongji_talks', 'channel': 'talks', 'allow_empty_pages': True})
SOURCES.append({'id': 'hdu-talks', 'name': '杭州电子科技大学 · 宣讲日历',
    'url': 'https://job.hdu.edu.cn/teachin', 'school_name': '杭州电子科技大学',
    'adapter': 'jysd_talks', 'channel': 'talks'})
SOURCES.append({'id': 'scu-talks', 'name': '四川大学 · 官方宣讲日历',
    'url': 'https://jy.scu.edu.cn/index/index/employ.html?type=1', 'school_name': '四川大学',
    'adapter': 'scu_talks', 'channel': 'talks', 'allow_empty_pages': True})
for identifier, school, url in [
    ('upc-talks-public', '中国石油大学（华东）', 'https://career.upc.edu.cn/career/index'),
    ('sjtu-campus-events', '上海交通大学', 'https://www.job.sjtu.edu.cn/career/index'),
]:
    SOURCES.append({'id': identifier, 'name': school + ' · 校园活动（公开首页窗口）',
        'url': url, 'school_name': school, 'adapter': 'public_home_calendar', 'channel': 'talks'})
SOURCES.append({'id': 'sdnu-graduate-talks', 'name': '山东师范大学研究生就业网 · 宣讲通知',
    'url': 'http://www.yjsjy.sdnu.edu.cn/xyzp.htm', 'adapter': 'sdnu_graduate', 'channel': 'talks'})
for code, host, school_name in [('sdjzu', 'sdjzu', '山东建筑大学'), ('sdjt', 'sdjt', '山东交通学院'),
                              ('scau', 'hnnydx', '华南农业大学'), ('sztu', 'sztu', '深圳技术大学')]:
    SOURCES.append({'id': code + '-talks', 'name': school_name + ' · 宣讲日历',
        'url': f'https://{host}.bysjy.com.cn/module/careers', 'school_name': school_name,
        'adapter': 'bysjy_talks', 'channel': 'talks', 'allow_empty_pages': True})
for code, host, school_name in [('sdjzu', 'sdjzu', '山东建筑大学'), ('sdjt', 'sdjt', '山东交通学院')]:
    SOURCES.append({'id': code + '-jobs', 'name': school_name + ' · 在线直聘岗位',
        'url': f'https://{host}.bysjy.com.cn/module/jobs', 'school_name': school_name,
        'adapter': 'bysjy_jobs', 'channel': 'positions', 'default_type': '校招', 'scope': '山东及全国',
        'recruitment_types': ['校招'], 'sectors': ['综合'], 'trust': '官方原始来源',
        'source_family': school_name})
SDEI_SCHOOLS = [
    ('jobsdufe', '山东财经大学'), ('ujn', '济南大学'), ('sdut', '山东理工大学'), ('qlu', '齐鲁工业大学'),
    ('sdnu', '山东师范大学'), ('sdsmu', '山东第二医科大学'), ('qust', '青岛科技大学'), ('qdu', '青岛大学'),
    ('ytu', '烟台大学'), ('ldu', '鲁东大学'), ('sdfmu', '山东第一医科大学'),
    ('bzmc', '滨州医学院'), ('lcu', '聊城大学'), ('lyu', '临沂大学'),
    ('sdtbu', '山东工商学院'), ('dzu', '德州学院'), ('sdua', '山东农业工程学院'),
    ('sdutcm', '山东中医药大学'), ('ouc', '中国海洋大学'), ('qau', '青岛农业大学'),
    ('wfu', '潍坊学院'), ('uzz', '枣庄学院'), ('jnmc', '济宁医学院'),
    ('sdca', '山东艺术学院'), ('sdjtu', '山东交通学院'),
]
# Only named physical campuses whose city is confirmed by school websites.
# Multi-city institutions are deliberately not inferred from the school name.
# sdufe.edu.cn/xxgk_/xxjj.htm, zsb.qlu.edu.cn/home/article/faq_details/87,
# zs.qust.edu.cn/lxwm.htm, ujn.edu.cn/xxgk/xxjj.htm,
# ldu.edu.cn/xxgk/xxjj.htm, new.sdtbu.edu.cn/xxgk/xxjj.htm,
# ytu.edu.cn/info/1003/12777.htm, sdua.edu.cn.
CORE_SDEI_SCHOOLS = {'jobsdufe', 'ujn', 'sdnu', 'qlu', 'sdutcm'}
ROTATING_SDEI_GROUPS = [
    ['qdu', 'qust', 'ytu', 'ldu', 'ouc'],
    ['sdsmu', 'sdfmu', 'bzmc', 'jnmc', 'qau'],
    ['sdut', 'lcu', 'lyu', 'wfu', 'uzz'],
    ['sdtbu', 'dzu', 'sdua', 'sdca', 'sdjtu'],
]


def get_active_sdei_schools(now_dt=None, force_group=None, deep_scan=False):
    """Determine which SDEI schools are active for this collection run.

    CORE schools are collected every run.
    Rotating schools are divided into 4 groups by day-of-year.
    If deep_scan is True, all schools are active.
    """
    if deep_scan:
        return {s[0] for s in SDEI_SCHOOLS}, -1
    if force_group is not None and 0 <= force_group < len(ROTATING_SDEI_GROUPS):
        active_group = force_group
    else:
        now = now_dt or dt.datetime.now(TZ)
        active_group = now.timetuple().tm_yday % len(ROTATING_SDEI_GROUPS)
    active = set(CORE_SDEI_SCHOOLS)
    active.update(ROTATING_SDEI_GROUPS[active_group])
    return active, active_group


for school, name in SDEI_SCHOOLS:
    for channel, label in [('announcements', '招聘公告'), ('positions', '具体岗位')]:
        SOURCES.append({'id': f'{school}-{channel}', 'name': f'{name} · {label}',
                        'url': f'https://school.gxjy.sdei.edu.cn/{school}/front/JiuYeInfo?type=' + ('zwxx' if channel == 'positions' else 'zpgg'),
                        'adapter': 'sdei', 'school': school, 'channel': channel,
                        **({'default_type': '校招'} if channel == 'positions' else {})})
_SDEI_SCHOOL_NAMES = {school: name for school, name in SDEI_SCHOOLS}
_SDEI_TALK_URL_SCHOOL_RE = re.compile(
    r'^https://school\.gxjy\.sdei\.edu\.cn/([^/]+)/school/TblCareerFairReviewRecord/detail/',
    re.I,
)


def _sdei_talk_school_name(job):
    sid = str(job.get('source_id') or '')
    if sid.endswith('-talks'):
        name = _SDEI_SCHOOL_NAMES.get(sid[:-len('-talks')])
        if name:
            return name
    url = str(job.get('source_url') or job.get('url') or '')
    match = _SDEI_TALK_URL_SCHOOL_RE.match(url)
    if match:
        return _SDEI_SCHOOL_NAMES.get(match.group(1).lower(), '')
    return ''


for school, name in SDEI_SCHOOLS:
    SOURCES.append({'id': f'{school}-talks', 'name': f'{name} · 宣讲会招聘',
                    'url': f'https://school.gxjy.sdei.edu.cn/{school}/front/JiuYeInfo?type=xjh',
                    'adapter': 'sdei', 'school': school, 'school_name': name, 'channel': 'talks'})
SOURCES.append({'id': 'upc', 'name': '中国石油大学（华东）就业网', 'url': 'https://career.upc.edu.cn/career/zpxx/zpxx', 'adapter': 'upc'})
SOURCES.append({'id': 'qdhrss', 'name': '青岛市人社局 · 招聘与引才', 'url': 'https://hrss.qingdao.gov.cn/zxzx_47/tzgg_47/', 'adapter': 'qdhrss', 'allow_empty_pages': True})
SOURCES.append({'id': 'wondercv', 'name': '超级简历 · 公开校招线索', 'url': 'https://www.wondercv.com/xiaozhao/', 'adapter': 'wondercv'})
SOURCES.append({'id': 'offerjack', 'name': 'Jacky学长校招 · 公开招聘线索', 'url': 'https://www.offerjack.cn/', 'adapter': 'offerjack'})
# Province-wide and sector-specific official sources.  These are deliberately
# kept separate from university feeds: the province hub contains cross-school
# announcements, while bank sites also publish social recruitment.
SOURCES.extend([
    {'id': 'sdei-news', 'name': '山东省大学生就业服务平台 · 招聘速递',
     'url': 'https://gxjy.sdei.edu.cn/JobFairs/channel?classId=96', 'adapter': 'sdei_news',
     'class_id': 96, 'scope': '山东及全国', 'recruitment_types': ['校招', '社招', '事业单位'],
     'sectors': ['综合'], 'trust': '官方原始来源', 'source_family': '山东省大学生就业服务平台'},
    {'id': 'sdei-civil-exams', 'name': '山东省大学生就业服务平台 · 招考与基层项目',
     'url': 'https://gxjy.sdei.edu.cn/JobFairs/channel?classId=99', 'adapter': 'sdei_news',
     'class_id': 99, 'allow_empty_pages': True, 'page_size': 30, 'list_timeout': 12, 'list_retries': 1,
     'include_title_re': r'招聘|招考|招募|招录|选调|选聘|三支一扶|文职|岗位|简章|引进|事业单位',
     'scope': '山东及全国', 'recruitment_types': ['事业单位', '校招'],
     'sectors': ['政府 / 事业单位'], 'trust': '官方原始来源', 'source_family': '山东省大学生就业服务平台'},
    {'id': 'sdei-jobfairs', 'name': '山东省大学生就业服务平台 · 省级专场招聘活动',
     'url': 'https://gxjy.sdei.edu.cn/JobFairs/channel?classId=87', 'adapter': 'sdei_news',
     'class_id': 87, 'allow_empty_pages': True, 'page_size': 15, 'list_timeout': 18, 'list_retries': 1,
     'scope': '山东', 'recruitment_types': ['校招'],
     'sectors': ['综合'], 'trust': '官方原始来源', 'source_family': '山东省大学生就业服务平台'},
    {'id': 'boc-recruitment', 'name': '中国银行 · 官方招聘公告',
     'url': 'https://www.boc.cn/aboutboc/bi4/', 'adapter': 'official_bank',
     'institution': '中国银行', 'bank_type': 'boc', 'scope': '全国',
     'recruitment_types': ['校招', '社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'psbc-campus', 'name': '中国邮政储蓄银行 · 校园招聘',
     'url': 'https://www.psbc.com/cn/gyyc/rczp/xyzp/', 'adapter': 'official_bank',
     'institution': '中国邮政储蓄银行', 'bank_type': 'psbc', 'default_type': '校招',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'psbc-social', 'name': '中国邮政储蓄银行 · 社会招聘',
     'url': 'https://www.psbc.com/cn/gyyc/rczp/shzp/', 'adapter': 'official_bank',
     'institution': '中国邮政储蓄银行', 'bank_type': 'psbc', 'default_type': '社招',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'bankoftianjin-recruitment', 'name': '天津银行 · 官方招聘公告',
     'url': 'https://www.bankoftianjin.com/tianjincareer/zpgg/index.html', 'adapter': 'official_bank',
     'institution': '天津银行', 'bank_type': 'bankoftianjin', 'scope': '全国',
     'recruitment_types': ['校招', '社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'qlbchina-campus', 'name': '齐鲁银行 · 校园招聘公告',
     'url': 'https://www.qlbchina.com/qlbchina/rczp/xyzp/zpgg/index.html', 'adapter': 'official_bank',
     'institution': '齐鲁银行', 'bank_type': 'qlbchina', 'default_type': '校招', 'scope': '山东',
     'recruitment_types': ['校招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'qlbchina-social', 'name': '齐鲁银行 · 社会招聘公告',
     'url': 'https://www.qlbchina.com/qlbchina/rczp/shzp/zpgg/index.html', 'adapter': 'official_bank',
     'institution': '齐鲁银行', 'bank_type': 'qlbchina', 'default_type': '社招', 'scope': '山东',
     'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'whccb-recruitment', 'name': '威海市商业银行 · 官方招聘公告',
     'url': 'https://www.whccb.com/whccb/rczp/index.html', 'adapter': 'official_bank',
     'institution': '威海市商业银行', 'bank_type': 'whccb', 'scope': '山东',
     'recruitment_types': ['校招', '社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'sdnxs-recruitment', 'name': '山东农信 · 官方招聘公告',
     'url': 'https://www.sdnxs.com/sdnxs/374215/374221/index.html', 'adapter': 'official_bank',
     'institution': '山东省农村信用社联合社', 'bank_type': 'sdnxs', 'legacy_tls': True,
     'pack': 'finance', 'scope': '山东',
     'recruitment_types': ['校招', '社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'qdccb-recruitment', 'name': '青岛银行 · 官方招聘',
     'url': 'https://ehr.qdboffice.com:7000/TalentRecruit/social?aisiteOutPageId=b389f3a7a5e0409c9990acda86332daa',
     'adapter': 'ciic_ihr_jobs', 'institution': '青岛银行', 'default_type': '社招',
     'pack': 'finance', 'scope': '山东及全国',
     'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '银行官方招聘'},
    {'id': 'luxin-recruitment', 'name': '鲁信集团 · 官方招聘公告',
     'url': 'https://www.luxin.cn/lucion-cms/html/1//153/62/167/index.html', 'adapter': 'official_bank',
     'institution': '鲁信集团', 'bank_type': 'luxin',
     'pack': 'universities-b', 'scope': '山东及全国',
     'recruitment_types': ['校招', '社招'], 'sectors': ['国企'],
     'trust': '官方原始来源', 'source_family': '省属国企官方招聘'},
    {'id': 'sdgzkg-recruitment', 'name': '山东国投 · 官方招聘公告',
     'url': 'https://www.sdgzkg.com/js/f/list-A1006.html', 'adapter': 'official_bank',
     'institution': '山东省国有资产投资控股有限公司', 'bank_type': 'sdgzkg',
     'pack': 'finance', 'scope': '山东',
     'recruitment_types': ['校招', '社招'], 'sectors': ['国企'],
     'trust': '官方原始来源', 'source_family': '省属国企官方招聘'},
    {'id': 'sdhsg-recruitment', 'name': '山东高速集团 · 官方招聘',
     'url': 'https://zhaopin.sdhsg.com/#/centralizedRecruitment?orgId=1', 'adapter': 'sdhsg_jobs',
     'institution': '山东高速集团', 'allow_empty_pages': True, 'legacy_tls': True,
     'pack': 'finance', 'scope': '山东及全国',
     'recruitment_types': ['校招', '社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '省属国企官方招聘'},
    {'id': 'sdfzjt-recruitment', 'name': '山东发展投资集团 · 官方招聘公告',
     'url': 'https://www.sdfzjt.com.cn/news/6/', 'adapter': 'official_bank',
     'institution': '山东发展投资控股集团有限公司', 'bank_type': 'sdfzjt',
     'pack': 'regional-cms', 'scope': '山东',
     'recruitment_types': ['校招', '社招'], 'sectors': ['国企'],
     'trust': '官方原始来源', 'source_family': '省属国企官方招聘'},
    {'id': 'bloomage-campus', 'name': '华熙生物 · 校园招聘',
     'url': 'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/school.html',
     'adapter': 'hotjob_jobs', 'corp_code': 'SU64de19ec6202cc6de345b915', 'recruit_type': '1',
     'institution': '华熙生物', 'default_type': '校招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'bloomage-social', 'name': '华熙生物 · 社会招聘',
     'url': 'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/social.html',
     'adapter': 'hotjob_jobs', 'corp_code': 'SU64de19ec6202cc6de345b915', 'recruit_type': '2',
     'institution': '华熙生物', 'default_type': '社招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'joyoung-campus', 'name': '九阳股份 · 校园招聘',
     'url': 'https://zhaopin.joyoung.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'a003f3eb-4810-4fba-9c3a-da470d161ac1', 'business_type': '2',
     'institution': '九阳', 'default_type': '校招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'joyoung-social', 'name': '九阳股份 · 社会招聘',
     'url': 'https://zhaopin.joyoung.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'a003f3eb-4810-4fba-9c3a-da470d161ac1', 'business_type': '1',
     'institution': '九阳', 'default_type': '社招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'qsbank-recruitment', 'name': '齐商银行 · 官方招聘公告',
     'url': 'https://www.qsbank.cc/qsbank/gywm/rczp/index.html', 'adapter': 'official_bank',
     'institution': '齐商银行', 'bank_type': 'qsbank', 'pack': 'finance',
     'scope': '山东', 'recruitment_types': ['校招', '社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方原始来源', 'source_family': '银行官方招聘'},
    {'id': 'jngdjt-recruitment', 'name': '济南轨道交通集团 · 官方招聘公告',
     'url': 'https://www.jngdjt.cn/html/rlzy/zpxx/', 'adapter': 'official_bank',
     'institution': '济南轨道交通集团', 'bank_type': 'jngdjt', 'pack': 'universities-b',
     'scope': '山东', 'recruitment_types': ['校招', '社招'], 'sectors': ['国企'],
     'trust': '官方原始来源', 'source_family': '市属国企官方招聘'},
    {'id': 'sdgold-campus', 'name': '山东黄金集团 · 校园招聘',
     'url': 'https://sdhjjt.zhaopin.com/zk/#/notice_new?prantMenuid=77df7adf440249be84fbff8d8fec6609',
     'adapter': 'zk_jobs', 'menu_id': '77df7adf440249be84fbff8d8fec6609',
     'job_group_name': '校园招聘', 'institution': '山东黄金集团', 'default_type': '校招',
     'pack': 'regional-official', 'scope': '山东及全国',
     'recruitment_types': ['校招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '省属国企官方招聘'},
    {'id': 'sdgold-social', 'name': '山东黄金集团 · 社会招聘',
     'url': 'https://sdhjjt.zhaopin.com/zk/#/notice_new?prantMenuid=4575444a7e1440e08d9f99d7e17ecc91',
     'adapter': 'zk_jobs', 'menu_id': '4575444a7e1440e08d9f99d7e17ecc91',
     'job_group_name': '社会招聘', 'institution': '山东黄金集团', 'default_type': '社招',
     'pack': 'regional-official', 'scope': '山东及全国',
     'recruitment_types': ['社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '省属国企官方招聘'},
    {'id': 'sinotruk-social', 'name': '中国重汽 · 社会招聘',
     'url': 'https://zhaopin.sinotruk.com:8009/#/socialRecruit', 'adapter': 'sinotruk_jobs',
     'institution': '中国重汽', 'default_type': '社招',
     'pack': 'regional-official', 'scope': '山东及全国',
     'recruitment_types': ['社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '省属国企官方招聘'},
    {'id': 'taiping-campus', 'name': '中国太平保险集团 · 校园招聘',
     'url': 'https://cntp.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '14bf3434-2af8-4708-941b-00db329d9a17', 'business_type': '2',
     'institution': '中国太平保险集团', 'default_type': '校招', 'pack': 'finance',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'taiping-social', 'name': '中国太平保险集团 · 社会招聘',
     'url': 'https://cntp.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '14bf3434-2af8-4708-941b-00db329d9a17', 'business_type': '1',
     'institution': '中国太平保险集团', 'default_type': '社招', 'pack': 'finance',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'picc-campus', 'name': '中国人民保险集团 · 校园招聘',
     'url': 'https://picc.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '77a33ae7-0f82-44e0-9a8f-69f4e1727c78', 'business_type': '2',
     'institution': '中国人民保险集团', 'default_type': '校招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'picc-social', 'name': '中国人民保险集团 · 社会招聘',
     'url': 'https://picc.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '77a33ae7-0f82-44e0-9a8f-69f4e1727c78', 'business_type': '1',
     'institution': '中国人民保险集团', 'default_type': '社招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'chinalife-campus', 'name': '中国人寿集团 · 校园招聘',
     'url': 'https://chinalife.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'fe8282b1-c288-43de-8189-b08d0639b506', 'business_type': '2',
     'institution': '中国人寿集团', 'default_type': '校招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'chinalife-social', 'name': '中国人寿集团 · 社会招聘',
     'url': 'https://chinalife.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'fe8282b1-c288-43de-8189-b08d0639b506', 'business_type': '1',
     'institution': '中国人寿集团', 'default_type': '社招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['保险'],
     'trust': '官方招聘平台', 'source_family': '保险官方招聘'},
    {'id': 'chinastock-campus', 'name': '中国银河证券 · 校园招聘',
     'url': 'https://chinastock.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '6dff4726-2857-4719-8871-d77a4403f48a', 'business_type': '2',
     'institution': '中国银河证券', 'default_type': '校招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '证券官方招聘'},
    {'id': 'chinastock-social', 'name': '中国银河证券 · 社会招聘',
     'url': 'https://chinastock.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '6dff4726-2857-4719-8871-d77a4403f48a', 'business_type': '1',
     'institution': '中国银河证券', 'default_type': '社招', 'pack': 'finance',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '证券官方招聘'},
    {'id': 'cicc-social', 'name': '中金公司 · 社会招聘',
     'url': 'https://cicc.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '8e5a323a-a6e8-4a37-9ff2-018191167d45', 'business_type': '1',
     'institution': '中金公司', 'default_type': '社招', 'pack': 'finance',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '证券官方招聘'},
    {'id': 'guosen-campus', 'name': '国信证券 · 校园招聘',
     'url': 'https://guosen.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '3963cb99-c4b3-44c5-9c10-41dd2e28febb', 'business_type': '2',
     'institution': '国信证券', 'default_type': '校招', 'pack': 'finance',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '证券官方招聘'},
    {'id': 'guosen-social', 'name': '国信证券 · 社会招聘',
     'url': 'https://guosen.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '3963cb99-c4b3-44c5-9c10-41dd2e28febb', 'business_type': '1',
     'institution': '国信证券', 'default_type': '社招', 'pack': 'finance',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['银行 / 金融'],
     'trust': '官方招聘平台', 'source_family': '证券官方招聘'},
    {'id': 'haier-campus', 'name': '海尔集团 · 校园招聘',
     'url': 'https://maker.haier.net/client/campus/activityindex.html', 'adapter': 'haier_campus',
     'activity_ids': ['68', '69', '71', '73', '67'], 'institution': '海尔集团',
     'default_type': '校招', 'pack': 'large-enterprises', 'scope': '全国',
     'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'haier-social', 'name': '海尔集团 · 社会招聘',
     'url': 'https://maker.haier.net/client/job/index', 'adapter': 'haier_jobs',
     'institution': '海尔集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'hisense-campus', 'name': '海信集团 · 校园招聘',
     'url': 'https://jobs.hisense.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '05f0dd33-82e6-4de1-b950-3d142c9833a1', 'business_type': '2',
     'institution': '海信集团', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'hisense-social', 'name': '海信集团 · 社会招聘',
     'url': 'https://jobs.hisense.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '05f0dd33-82e6-4de1-b950-3d142c9833a1', 'business_type': '1',
     'institution': '海信集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'weichai-campus', 'name': '潍柴动力 · 校园招聘',
     'url': 'https://weichai.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '7efdd081-1734-4818-8a9e-d53ddebfef86', 'business_type': '2',
     'institution': '潍柴动力', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'weichai-social', 'name': '潍柴动力 · 社会招聘',
     'url': 'https://weichai.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '7efdd081-1734-4818-8a9e-d53ddebfef86', 'business_type': '1',
     'institution': '潍柴动力', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'tsingtao-campus', 'name': '青岛啤酒 · 校园招聘',
     'url': 'https://tsingtao.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'a7141b3d-3282-4f9f-9a0b-1276fbc30ad8', 'business_type': '2',
     'institution': '青岛啤酒', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'tsingtao-social', 'name': '青岛啤酒 · 社会招聘',
     'url': 'https://tsingtao.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'a7141b3d-3282-4f9f-9a0b-1276fbc30ad8', 'business_type': '1',
     'institution': '青岛啤酒', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'qilu-pharma-campus', 'name': '齐鲁制药 · 校园招聘',
     'url': 'https://qilu-pharma.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '405d2b4d-8cab-4cf0-b9fa-66f3a2920b32', 'business_type': '2',
     'institution': '齐鲁制药', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'qilu-pharma-social', 'name': '齐鲁制药 · 社会招聘',
     'url': 'https://qilu-pharma.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '405d2b4d-8cab-4cf0-b9fa-66f3a2920b32', 'business_type': '1',
     'institution': '齐鲁制药', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'linglong-campus', 'name': '玲珑轮胎 · 校园招聘',
     'url': 'https://linglong.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '0e9d6cb9-504a-4f2f-b3c8-fb11a8b33023', 'business_type': '2',
     'institution': '玲珑轮胎', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'linglong-social', 'name': '玲珑轮胎 · 社会招聘',
     'url': 'https://linglong.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '0e9d6cb9-504a-4f2f-b3c8-fb11a8b33023', 'business_type': '1',
     'institution': '玲珑轮胎', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'cnnc-campus', 'name': '中国核工业集团 · 校园招聘',
     'url': 'https://cnnc.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '597206e2-aa7e-45ff-9670-438829c508e2', 'business_type': '2',
     'institution': '中国核工业集团', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'cnnc-social', 'name': '中国核工业集团 · 社会招聘',
     'url': 'https://cnnc.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '597206e2-aa7e-45ff-9670-438829c508e2', 'business_type': '1',
     'institution': '中国核工业集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'cmhk-campus', 'name': '招商局集团 · 校园招聘',
     'url': 'https://cmhk.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'ad6df64e-8702-483f-a2ec-c44deefceec4', 'business_type': '2',
     'institution': '招商局集团', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'cmhk-social', 'name': '招商局集团 · 社会招聘',
     'url': 'https://cmhk.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'ad6df64e-8702-483f-a2ec-c44deefceec4', 'business_type': '1',
     'institution': '招商局集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'gotion-campus', 'name': '国轩高科 · 校园招聘',
     'url': 'https://gotion.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '03791637-1b40-4bb0-a12e-63545b45f982', 'business_type': '2',
     'institution': '国轩高科', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'gotion-social', 'name': '国轩高科 · 社会招聘',
     'url': 'https://gotion.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '03791637-1b40-4bb0-a12e-63545b45f982', 'business_type': '1',
     'institution': '国轩高科', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '山东及全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'iflytek-campus', 'name': '科大讯飞 · 校园招聘',
     'url': 'https://iflytek.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '6e2235dc-4b88-4698-b96a-5a73c705d8db', 'business_type': '2',
     'institution': '科大讯飞', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'iflytek-social', 'name': '科大讯飞 · 社会招聘',
     'url': 'https://iflytek.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '6e2235dc-4b88-4698-b96a-5a73c705d8db', 'business_type': '1',
     'institution': '科大讯飞', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'dahua-campus', 'name': '大华股份 · 校园招聘',
     'url': 'https://dahua.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '455a866e-2e06-4ff1-8c1f-8dd03749a267', 'business_type': '2',
     'institution': '大华股份', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'dahua-social', 'name': '大华股份 · 社会招聘',
     'url': 'https://dahua.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '455a866e-2e06-4ff1-8c1f-8dd03749a267', 'business_type': '1',
     'institution': '大华股份', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'boe-social', 'name': '京东方 · 社会招聘',
     'url': 'https://boe.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'e71a8ad7-a321-4305-80db-73f2f18f8d22', 'business_type': '1',
     'institution': '京东方', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'wondershare-campus', 'name': '万兴科技 · 校园招聘',
     'url': 'https://wondersharecampus.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '12e57743-0fb9-4982-8f9b-ddaaa3e74460', 'business_type': '2',
     'institution': '万兴科技', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'changan-campus', 'name': '长安汽车 · 校园招聘',
     'url': 'https://changan.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b0d0997f-02be-47f1-9733-99010acd7a25', 'business_type': '2',
     'institution': '长安汽车', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'changan-social', 'name': '长安汽车 · 社会招聘',
     'url': 'https://changan.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b0d0997f-02be-47f1-9733-99010acd7a25', 'business_type': '1',
     'institution': '长安汽车', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'sany-campus', 'name': '三一集团 · 校园招聘',
     'url': 'https://sany.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b9c08fd9-dae3-49f3-ab87-a6691c2f34fc', 'business_type': '2',
     'institution': '三一集团', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'sany-social', 'name': '三一集团 · 社会招聘',
     'url': 'https://sany.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b9c08fd9-dae3-49f3-ab87-a6691c2f34fc', 'business_type': '1',
     'institution': '三一集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'sunwoda-social', 'name': '欣旺达 · 社会招聘',
     'url': 'https://sunwoda.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'f6f6a063-dd84-419f-b87e-53ff643fc48f', 'business_type': '1',
     'institution': '欣旺达', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'h3c-social', 'name': '新华三集团 · 社会招聘',
     'url': 'https://h3c.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'bc1d43dd-a715-4c9e-a63b-778dd63da6e0', 'business_type': '1',
     'institution': '新华三集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'mengniu-campus', 'name': '蒙牛集团 · 校园招聘',
     'url': 'https://mengniu.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'cb59e44a-c225-4d22-817a-8e58fa42add2', 'business_type': '2',
     'institution': '蒙牛集团', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'mengniu-social', 'name': '蒙牛集团 · 社会招聘',
     'url': 'https://mengniu.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'cb59e44a-c225-4d22-817a-8e58fa42add2', 'business_type': '1',
     'institution': '蒙牛集团', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'wuxiapptec-campus', 'name': '药明康德 · 校园招聘',
     'url': 'https://wuxiapptec.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '143f470b-c25f-4c1f-971a-6d5628afc776', 'business_type': '2',
     'institution': '药明康德', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'wuxiapptec-social', 'name': '药明康德 · 社会招聘',
     'url': 'https://wuxiapptec.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '143f470b-c25f-4c1f-971a-6d5628afc776', 'business_type': '1',
     'institution': '药明康德', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'mindray-campus', 'name': '迈瑞医疗 · 校园招聘',
     'url': 'https://mindray.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'f4dcbc82-7915-4f41-a201-4b4765559a3e', 'business_type': '2',
     'institution': '迈瑞医疗', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'mindray-social', 'name': '迈瑞医疗 · 社会招聘',
     'url': 'https://mindray.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'f4dcbc82-7915-4f41-a201-4b4765559a3e', 'business_type': '1',
     'institution': '迈瑞医疗', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'united-imaging-campus', 'name': '联影医疗 · 校园招聘',
     'url': 'https://united-imaging.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '6a810504-1dd2-4715-9d81-2e790a1c3d07', 'business_type': '2',
     'institution': '联影医疗', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'united-imaging-social', 'name': '联影医疗 · 社会招聘',
     'url': 'https://united-imaging.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '6a810504-1dd2-4715-9d81-2e790a1c3d07', 'business_type': '1',
     'institution': '联影医疗', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    # 300 rows per page reduces payload size and keeps both feeds within five pages.
    {'id': 'ccccltd-campus', 'page_size': 300, 'name': '中国交建 · 校园招聘',
     'url': 'https://zhaopin.ccccltd.cn/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '340476d4-bd6b-48f8-a4d3-f6d70344c92b', 'business_type': '2',
     'institution': '中国交建', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'ccccltd-social', 'page_size': 300, 'name': '中国交建 · 社会招聘',
     'url': 'https://zhaopin.ccccltd.cn/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '340476d4-bd6b-48f8-a4d3-f6d70344c92b', 'business_type': '1',
     'institution': '中国交建', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'xdf-campus', 'name': '新东方 · 校园招聘',
     'url': 'https://zhaopin.xdf.cn/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': '7c3dc067-fa3c-49bb-b8fc-d23e09039a6a', 'business_type': '2',
     'institution': '新东方', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'xdf-social', 'name': '新东方 · 社会招聘',
     'url': 'https://zhaopin.xdf.cn/social/', 'adapter': 'zhiye_jobs',
     'portal_id': '7c3dc067-fa3c-49bb-b8fc-d23e09039a6a', 'business_type': '1',
     'institution': '新东方', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'chery-campus', 'name': '奇瑞汽车 · 校园招聘',
     'url': 'https://chery.zhiye.com/campus/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b07b2c9f-28e3-41f2-b9f3-55bb9142d8bb', 'business_type': '2', 'page_size': 1000,
     'institution': '奇瑞汽车', 'default_type': '校招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['校招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
    {'id': 'chery-social', 'name': '奇瑞汽车 · 社会招聘',
     'url': 'https://chery.zhiye.com/social/', 'adapter': 'zhiye_jobs',
     'portal_id': 'b07b2c9f-28e3-41f2-b9f3-55bb9142d8bb', 'business_type': '1', 'page_size': 1000,
     'institution': '奇瑞汽车', 'default_type': '社招', 'pack': 'large-enterprises',
     'scope': '全国', 'recruitment_types': ['社招'], 'sectors': ['国企', '企业 / 其他'],
     'trust': '官方招聘平台', 'source_family': '大型企业官方招聘'},
])
# Official channels with verified work locations in Shandong. Register only
# the recruitment categories for which the portal actually lists local jobs.
# Run the additional Shandong hiring feeds on the shorter regional shard.
REGIONAL_PORTALS = (
    ('blueswords', '兰剑智能', 'blueswords', '396893ab-faf2-4924-92ff-6544bc0dda48', 'campus social'),
    ('techen', '乾程科技', 'techen', '4a75beb9-8656-43f4-8a11-aa9aadde6532', 'campus social'),
    ('rainbowagro', '润丰股份', 'rainbowagro', '1cf0d88c-03f3-418c-8710-631e48bc2bcd', 'campus social'),
    ('sugon', '中科曙光', 'sugon', '949a8379-204d-494c-a4dc-0ab9c32a0778', 'campus social'),
    ('futurefoton', '北汽福田', 'futurefoton', '0b9bccad-3970-4f06-a349-53198eacbe34', 'campus social'),
    ('polynew', '保利发展', 'polynew', 'e5dce062-7522-485e-9cb2-a47113b4bf22', 'campus social'),
    ('enn', '新奥集团', 'enn', '8c2abd1e-af31-4a9d-baf1-67bce050a2fd', 'campus social'),
    ('irayple', '华睿科技', 'irayple', 'bbe2f3a3-1f92-4011-9da4-a15ca319dcf2', 'campus'),
    ('njcttq', '南京正大天晴', 'njcttq', '9e1ba401-2588-424c-b05a-344a666d5c99', 'campus'),
    ('weigao', '威高集团', 'weigao', '9ab20335-1de2-46df-9637-e932ac3830c6', 'campus social'),
    ('jereh', '杰瑞集团', 'jereh', 'ef3bee60-ede3-4be6-9c20-18308aadbb46', 'campus social'),
    ('tgood', '特锐德', 'tgood', 'bab4c123-6f56-4ad6-bada-79167a0da5aa', 'campus social'),
    ('aucma', '澳柯玛', 'aucma', '2909f3e7-34fd-4e88-b15a-1de4ee69daae', 'campus social'),
    ('shantui', '山推股份', 'shantui', '1d779ab8-d7ec-4825-88f7-6d7550cf98b3', 'campus'),
)
_REGIONAL_SLUGS = {entry[0] for entry in REGIONAL_PORTALS}
_SOE_PORTAL_SLUGS = {'shantui'}
for _slug, _brand, _host, _portal, _routes in (
    *REGIONAL_PORTALS,
    ('nesc', '东北证券', 'nesc', '48ed3252-4081-46e0-839d-03008abcc684', 'campus social'),
    ('longshine', '朗新科技', 'longshine1', 'b6390a50-3642-4a08-8e1c-3bd273065e68', 'campus'),
    ('coli', '中海企业发展集团', 'coli688', 'fd023bcc-6bf0-46c2-adec-51490d09d644', 'campus'),
    ('jumpcan', '济川药业', 'jumpcan1', '4bd0fb9f-8956-442d-97e6-07ed9c3f3390', 'social'),
    ('nhu', '新和成', 'xinhecheng1', '7288c652-0224-43a2-aea3-3e1b8facdd89', 'campus social'),
    ('himile', '豪迈集团', 'himile', 'a81b1e21-7dba-4f43-baac-453bcf4a2366', 'campus social'),
    ('shengquan', '圣泉集团', 'shengquan', 'b03bc744-03ea-43b6-99e5-805ffc273780', 'campus social'),
    ('sddmsh', '东明石化', 'sddmsh', '8d94371f-d0f2-4ef4-add0-bd51e4e40db1', 'campus social'),
    ('fscut', '柏楚电子', 'fscut', '650afd45-dbe0-484c-bac4-27e0d51b150c', 'campus social'),
    ('sunwoda', '欣旺达', 'sunwodacampus', 'fbc39a0a-8a19-49f9-8041-0c418f55dd39', 'campus'),
    ('weipu', '惟普新材', 'sdqcpc1', 'e0abd5eb-16ee-44be-b662-cfd66fecffcb', 'campus'),
):
    for _route in _routes.split():
        _campus = _route == 'campus'
        _finance = _slug == 'nesc'
        _type = '校招' if _campus else '社招'
        SOURCES.append({
            'id': f'{_slug}-{_route}', 'name': f'{_brand} · {_type}',
            'url': f'https://{_host}.zhiye.com/{_route}/', 'adapter': 'zhiye_jobs',
            'portal_id': _portal, 'business_type': '2' if _campus else '1',
            'institution': _brand, 'default_type': _type,
            'pack': 'regional-official' if _slug in _REGIONAL_SLUGS else ('finance' if _finance else 'large-enterprises'),
            'scope': '山东及全国', 'recruitment_types': [_type],
            'sectors': ['银行 / 金融'] if _finance else (['国企'] if _slug in _SOE_PORTAL_SLUGS else ['企业 / 其他']),
            'trust': '官方招聘平台', 'source_family': '证券官方招聘' if _finance else ('省属国企官方招聘' if _slug in _SOE_PORTAL_SLUGS else '大型企业官方招聘'),
        })
for _slug, _brand, _host, _corp, _routes in (
    ('goertek', '歌尔股份有限公司', 'goertek.hotjob.cn', 'SU65dd9ebd1c240e4b11c4f491', 'campus'),
    ('whchem', '万华化学集团股份有限公司', 'whchem.hotjob.cn', 'SU6a7ad69c43154813049755d7', 'campus social'),
):
    for _route in _routes.split():
        _campus = _route == 'campus'
        _type = '校招' if _campus else '社招'
        _page_file = 'school.html' if _campus else 'social.html'
        SOURCES.append({
            'id': f'{_slug}-{_route}', 'name': f'{_brand} · {_type}',
            'url': f'https://{_host}/{_corp}/pb/{_page_file}', 'adapter': 'hotjob_jobs',
            'corp_code': _corp, 'recruit_type': '1' if _campus else '2',
            'institution': _brand, 'default_type': _type, 'pack': 'regional-official',
            'scope': '山东及全国', 'recruitment_types': [_type],
            'sectors': ['企业 / 其他'], 'trust': '官方招聘平台', 'source_family': '大型企业官方招聘',
        })

# Keep the source registry self-describing.  The UI can show these fields and
# future city source packs can select them without changing the collector's
# parsing loop.
for _source in SOURCES:
    _adapter = _source.get('adapter')
    _source.setdefault('scope', '国内')
    _source.setdefault('recruitment_types', ['校招'] if _adapter in {'sdei', 'wondercv', 'offerjack'} or _source.get('channel') == 'talks' or _source['id'] in {'nankai', 'sdu', 'upc'} else ['社招', '事业单位', '国企'])
    _source.setdefault('sectors', ['综合'])
    _source.setdefault('trust', '第三方线索' if _adapter in {'wondercv', 'offerjack'} else '官方原始来源')
    _source.setdefault('source_family', _source['name'].split(' · ', 1)[0])

# Keep the CI fan-out definition next to the source registry.  A pack is a
# bounded group of sources that can be collected independently from the same
# historical baseline. Feeds sharing the school platform stay on one runner;
# independent university hosts run in the other pack.
_sdei_source_ids = [s['id'] for s in SOURCES if s.get('adapter') == 'sdei']
_ACTIVE_LISTING_ADAPTERS = {
    'zhiye_jobs', 'hotjob_jobs', 'haier_jobs', 'haier_campus',
    'zk_jobs', 'sinotruk_jobs', 'ciic_ihr_jobs', 'sdhsg_jobs',
}
_ACTIVE_LISTING_SOURCES = {
    s['id'] for s in SOURCES if s.get('adapter') in _ACTIVE_LISTING_ADAPTERS
}
_OFFICIAL_DIRECT_POSITION_SOURCES = {
    s['id'] for s in SOURCES
    if s.get('adapter') in (_ACTIVE_LISTING_ADAPTERS | {'official_bank'})
}
_SOURCE_INSTITUTIONS = {s['id']: s['institution'] for s in SOURCES if s.get('institution')}
_PLACEHOLDER_COMPANY_RE = re.compile(
    r'^(?:默认部门|本部|集团本部|集团总部|通用部门|测试部门|储备|集团校招大职位|校招职位发布专用|集团发布职位.*|测试专业公司.*)$'
)


def _is_placeholder_company(name):
    return bool(name and _PLACEHOLDER_COMPANY_RE.fullmatch(clean(str(name))))


def _resolve_official_company(candidates, source_id, fallback=''):
    for candidate in candidates:
        cleaned = clean(str(candidate or ''))
        if cleaned and not _is_placeholder_company(cleaned):
            return cleaned
    return clean(str(fallback or _SOURCE_INSTITUTIONS.get(source_id) or ''))
CCCC_SOURCES = ('ccccltd-campus', 'ccccltd-social')
# Both workflows read the same repository variable when constructing their shards.
SOURCE_PACKS = {
    'regional-official': ['jinan', 'jinan-employment', 'gzw', 'sdfzjt-recruitment'],
    'universities-a': ['nankai-talks', 'pku-talks', 'sdu', 'sdu-talks', 'sdjzu-talks', 'sdjt-talks', 'sdjzu-jobs', 'sdjt-jobs', 'scau-talks', 'sztu-talks', 'nuist-talks', 'tongji-talks', 'hdu-talks', 'sjtu-campus-events'],
    # Same-state bounded Cloud/NAS trial: 9 vs 44 recovered Nankai details,
    # jy.scu.edu.cn blocks overseas cloud IPs with HTTP 403/483 WAF,
    # SDNU may fail on both NAS routes. Its optional public calendar supplement
    # is applied at merge without changing the NAS source status.
    # hrss.qingdao.gov.cn / career.upc.edu.cn time out or geo-block overseas cloud
    # runners while succeeding in <1s from China NAS IP. Ownership is exclusive.
    # Jinan HRSS also links to local hospital sites that the hosted runner cannot reach.
    # The three provincial feeds share the domestic SDEI network path. The
    # NAS scans them after school headlines and before historical backfill.
    'universities-b': _sdei_source_ids + ['nankai', 'scu-talks', 'sdnu-graduate-talks', 'qdhrss', 'upc', 'upc-talks-public', 'hrss',
                                        'luxin-recruitment', 'jngdjt-recruitment', 'sdei-news', 'sdei-civil-exams', 'sdei-jobfairs'],
    'finance': [s['id'] for s in SOURCES if s.get('pack') == 'finance' or (s.get('adapter') == 'official_bank' and not s.get('pack'))],
    'large-enterprises': [s['id'] for s in SOURCES if s.get('pack') == 'large-enterprises'],
    # Use spare time on this parallel worker. The portal's trust and source
    # family stay on each definition, independent of the worker assignment.
    'public-leads': ['wondercv', 'offerjack'] + [
        s['id'] for s in SOURCES if s.get('pack') == 'regional-official'
    ],
}
if os.environ.get('CCCC_ON_NAS') == 'true':
    for identifier in CCCC_SOURCES:
        SOURCE_PACKS['large-enterprises'].remove(identifier)
        SOURCE_PACKS['universities-b'].append(identifier)
_source_ids = {s['id'] for s in SOURCES}
_packed_source_list = [source_id for pack in SOURCE_PACKS.values() for source_id in pack]
_packed_source_ids = set(_packed_source_list)
if len(_packed_source_list) != len(_packed_source_ids):
    _dups = ', '.join(sorted(sid for sid, cnt in Counter(_packed_source_list).items() if cnt > 1))
    raise RuntimeError(f'Duplicate source pack ownership: {_dups}')
if _packed_source_ids != _source_ids:
    _missing = ', '.join(sorted(_source_ids - _packed_source_ids))
    _unknown = ', '.join(sorted(_packed_source_ids - _source_ids))
    raise RuntimeError(f'Source pack coverage mismatch; missing={_missing}; unknown={_unknown}')


def source_pack_ids(pack):
    """Return a copy of a named CI source pack and reject empty/unknown packs."""
    if pack not in SOURCE_PACKS:
        raise ValueError(f'unknown source pack: {pack}')
    source_ids = list(SOURCE_PACKS[pack])
    if not source_ids:
        raise ValueError(f'empty source pack: {pack}')
    return source_ids


VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}


def connect_ipv4_first(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Prefer reachable IPv4 on dual-stack hosts, retain IPv6 fallback and TLS checks."""
    host,port=address
    candidates=socket.getaddrinfo(host,port,0,socket.SOCK_STREAM)
    candidates.sort(key=lambda row: (0 if row[0] == socket.AF_INET else (1 if row[0] == socket.AF_INET6 else 2)))
    error=None
    for family,kind,proto,_,sockaddr in candidates:
        sock=socket.socket(family,kind,proto)
        try:
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                rem = remaining(timeout)
                per_ip = min(rem, max(3.0, rem / min(len(candidates), 3))) if len(candidates) > 1 else rem
                sock.settimeout(per_ip)
            if source_address: sock.bind(source_address)
            sock.connect(sockaddr)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(remaining(timeout))
            return sock
        except OSError as exc:
            error=exc
            sock.close()
    raise error or OSError('No address found')


class HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self,*args,**kwargs):
        super().__init__(*args,**kwargs)
        self._create_connection=connect_ipv4_first


class HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self,req):
        return self.do_open(HTTPSConnection,req,context=self._context)


COOKIE_JAR=http.cookiejar.CookieJar()
OPENER=urllib.request.build_opener(HTTPSHandler(), urllib.request.HTTPCookieProcessor(COOKIE_JAR))
# Legacy TLS handshake compatibility for older bank/SOE portals (e.g. www.sdnxs.com, zhaopin.sdhsg.com);
# keeps CERT_REQUIRED and hostname verification intact.
_LEGACY_TLS_CONTEXT = ssl.create_default_context()
_LEGACY_TLS_CONTEXT.options |= getattr(ssl, 'OP_LEGACY_SERVER_CONNECT', 0x4)
try:
    _LEGACY_TLS_CONTEXT.set_ciphers('DEFAULT:@SECLEVEL=1')
except ssl.SSLError:
    pass
LEGACY_TLS_OPENER = urllib.request.build_opener(
    HTTPSHandler(context=_LEGACY_TLS_CONTEXT),
    urllib.request.HTTPCookieProcessor(COOKIE_JAR),
)
_sdei_session_dir: Path | None = None
_SDEI_SESSION_TTL_SECONDS = 2 * 3600
_sdei_session_lock = threading.Lock()


class Node:
    def __init__(self, tag='', attrs=(), parent=None):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def find(self, tag=None, cls=None, id=None):
        out = []
        for child in self.children:
            if isinstance(child, Node):
                if (tag is None or child.tag == tag) and (cls is None or cls in child.attrs.get('class','').split()) and (id is None or child.attrs.get('id') == id):
                    out.append(child)
                out.extend(child.find(tag, cls, id))
        return out

    def text(self):
        if self.tag in {'script','style','noscript'}:
            return ''
        value = ''.join(c.text() if isinstance(c,Node) else c for c in self.children)
        return value + ('\n' if self.tag in {'p','div','li','tr','br','h1','h2','h3'} else ' ' if self.tag in {'td','th'} else '')


class Tree(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node()
        self.stack = [self.root]
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.stack[-1])
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


class PublicPaginationLimit(RuntimeError):
    """The public endpoint exposes only its first page without authentication."""


DEFAULT_USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36'
DEFAULT_HEADERS = {
    'User-Agent': DEFAULT_USER_AGENT,
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8,application/json',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Sec-Ch-Ua': '"Not(A:Brand";v="99", "Google Chrome";v="133", "Chromium";v="133"',
    'Sec-Ch-Ua-Mobile': '?0',
    'Sec-Ch-Ua-Platform': '"Windows"',
}




def clean(value):
    return '\n'.join(re.sub(r'\s+', ' ', s).strip() for s in value.splitlines() if s.strip())


def safe_url(value, base, keep_fragment=False):
    """Return a safe absolute HTTP(S) URL, or None for malformed/untrusted input."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        url = urllib.parse.urljoin(base, value.strip())
        p = urllib.parse.urlsplit(url)
        scheme = p.scheme.lower()
        if scheme not in {'http', 'https'} or not p.netloc:
            return None
        # urlsplit can raise ValueError for malformed authorities (for example
        # a pasted mailto instruction containing full-width punctuation).  Do
        # not let one bad link abort an otherwise usable source page.
        if any(char.isspace() for char in p.netloc):
            return None
        return urllib.parse.urlunsplit(
            (scheme, p.netloc, p.path, p.query, p.fragment if keep_fragment else '')
        )
    except (TypeError, ValueError, UnicodeError):
        return None


def request_diagnostic(error, url, stage, method, started):
    """Only public request metadata: never cookies, headers, query secrets or body."""
    parts = urllib.parse.urlsplit(url)
    diagnostic = {'stage': stage, 'url': urllib.parse.urlunsplit(
        (parts.scheme, parts.hostname or '', parts.path, '', '')),
        'method': method, 'http_status': getattr(error, 'code', None),
        'elapsed_seconds': round(time.monotonic() - started, 2)}
    if isinstance(error, collector_runtime.HostPaused):
        diagnostic['stage'] = 'shared_cooldown'
    error.request_diagnostic = diagnostic
    return diagnostic


@bounded_request
def fetch(url, form=None, timeout=18, retries=1, referer='', extra_headers=None, request_stage='request', max_size=3_000_000, http_proxy=None, legacy_tls=False):
    # Keep list/API requests tolerant of slow public sites, while allowing
    # detail callers to opt into a shorter budget.  No TLS verification bypass
    # or login bypass is used here.
    timeout = max(1, float(timeout))
    retries = max(0, int(retries))
    opener = LEGACY_TLS_OPENER if legacy_tls else OPENER
    for attempt in range(retries + 1):
        started = time.monotonic()
        try:
            pace(url)
            headers = dict(DEFAULT_HEADERS)
            if referer:
                headers['Referer'] = referer
            elif url.startswith('http'):
                origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:2], '', '', ''))
                headers['Referer'] = origin + '/'
            if form is not None:
                origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:2], '', '', ''))
                if origin:
                    headers['Origin'] = origin
                headers['Content-Type'] = 'application/x-www-form-urlencoded;charset=UTF-8'
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode() if form is not None else None,
                headers=headers)
            if http_proxy:
                req.set_proxy(http_proxy, 'http')
            with opener.open(req, timeout=remaining(timeout)) as r:
                raw = bounded_read(r, max_size, timeout)
                charset = r.headers.get_content_charset()
            if len(raw) > max_size:
                raise ValueError('response exceeds size limit')
            # A number of legacy Chinese government/university sites omit the
            # charset header and serve GBK/GB2312 HTML.  Honor a charset meta
            # tag before falling back to UTF-8 so those public announcements
            # do not look like unreachable detail pages.
            meta_match = re.search(rb'<meta[^>]+charset\s*=\s*["\']?\s*([\w.-]+)', raw[:8192], re.I)
            meta_charset = meta_match.group(1).decode('ascii', 'ignore') if meta_match else ''
            candidates = [x for x in [meta_charset, charset, 'utf-8', 'gb18030'] if x]
            for candidate in dict.fromkeys(candidates):
                try:
                    return raw.decode(candidate)
                except (LookupError, UnicodeDecodeError):
                    continue
            return raw.decode('utf-8', 'replace')
        except Exception as error:
            if getattr(error, 'code', None) in {401, 403, 420, 429}:
                invalidate_sdei_session(url)
            request_diagnostic(error, url, request_stage, 'POST' if form is not None else 'GET', started)
            if not retry_request(url, error, attempt, retries):
                raise


def school_list_document(url, runner, *, timeout=6, **kwargs):
    # Keep NO_PROXY=* for all other schools. Reuse a working route for the articles.
    try:
        return fetch(url, timeout=timeout, retries=0, **kwargs), {}
    except (TimeoutError, ConnectionError, urllib.error.URLError) as error:
        if runner != 'nas' or isinstance(error, urllib.error.HTTPError):
            raise
        key = 'https_proxy' if url.startswith('https:') else 'http_proxy'
        proxy = urllib.parse.urlsplit(os.getenv(key) or os.getenv(key.upper()) or '')
        if proxy.scheme != 'http' or not proxy.hostname or proxy.username is not None:
            raise
        options = {'http_proxy': proxy.netloc}
        return fetch(url, timeout=timeout, retries=0, **kwargs, **options), options


@bounded_request
def fetch_json_post(url, payload, timeout=18, retries=1, referer='', extra_headers=None):
    """POST one bounded JSON request to a public recruitment API."""
    timeout = max(1, float(timeout))
    retries = max(0, int(retries))
    raw_payload = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    trace_id = hashlib.sha256(f'{url}:{time.time_ns()}'.encode()).hexdigest()[:32]
    for attempt in range(retries + 1):
        try:
            pace(url)
            origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(url)[:2], '', '', ''))
            headers = {
                'User-Agent': DEFAULT_USER_AGENT,
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'X-Requested-With': 'xmlhttprequest',
                'EagleEye-TraceID': trace_id,
                'Origin': origin,
                **({'Referer': referer} if referer else {}),
            }
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, data=raw_payload, headers=headers)
            compress = origin in {'https://zhaopin.xdf.cn', 'https://zhaopin.ccccltd.cn'}
            if compress:
                req.add_header('Accept-Encoding', 'gzip')
            with OPENER.open(req, timeout=remaining(timeout)) as response:
                raw = bounded_read(response, 3_000_000, timeout)
                if compress and response.headers.get('Content-Encoding', '').lower() == 'gzip':
                    with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                        raw = stream.read(3_000_001)
            if len(raw) > 3_000_000:
                raise ValueError('response exceeds size limit')
            return json.loads(raw.decode('utf-8'))
        except Exception as error:
            if not retry_request(url, error, attempt, retries):
                raise


@bounded_request
def fetch_bytes(url, max_size=3_500_000, timeout=6):
    """Safely fetch raw binary content for Excel/PDF attachments with strict timeout and size limits."""
    try:
        req = urllib.request.Request(url, headers={'User-Agent': DEFAULT_USER_AGENT, 'Accept': '*/*'})
        pace(url)
        with OPENER.open(req, timeout=remaining(timeout)) as r:
            raw = bounded_read(r, max_size, timeout)
        if len(raw) > max_size:
            return None
        return raw
    except Exception:
        return None


def nankai_list(html, base):
    tree = Tree(html).root
    items = []
    for a in tree.find('a'):
        href = a.attrs.get('href','')
        if not re.fullmatch(r'/correcruit/content/id/\d+\.html',href):
            continue
        li = a.parent
        while li and li.tag != 'li':
            li = li.parent
        date = None
        if li:
            day, year = li.find(cls='day'), li.find(cls='year')
            if day and year:
                date = clean(year[0].text()).replace('.','-')+'-'+clean(day[0].text()).zfill(2)
        items.append({'url':safe_url(href,base),'title':clean(a.text()),'published_at':date})
    pages = [int(m[1]) for m in re.finditer(r'/correcruit/index/(?:sel_area/\d+/)?p/(\d+)(?:/sel_area/\d+)?\.html',html)]
    return items, max(pages, default=1)


def gov_query(html):
    scripts = Tree(html).root.find('script')
    for script in scripts:
        if 'querydata' in script.attrs:
            return json.loads(script.attrs['querydata'].replace("'", '"')), script.attrs['url']
    raise ValueError('government list configuration missing')


def gov_list(html, base, source=None):
    root = Tree(html).root
    items = []
    for li in root.find('li') + root.find('tr'):
        links = li.find('a')
        if not links:
            continue
        a = links[0]
        title = clean(a.attrs.get('title') or a.text())
        title = re.sub(r'\s*20\d{2}年\d{2}月\d{2}日$', '', title)
        # Exclude only clearly unrelated notices, retain ambiguous opportunities.
        if not re.search(r'招聘|招录|补录|选聘|岗位|招考',title):
            continue
        date = re.search(r'20\d{2}-\d{2}-\d{2}',li.text())
        items.append({'url':safe_url(a.attrs['href'],base),'title':title,'published_at':date[0] if date else None})
    pagination = root.find(cls='pagination')
    count = int(pagination[0].attrs.get('count','0')) if pagination else 0
    rows = int(pagination[0].attrs.get('rows','15')) if pagination else 15
    if source is not None and count > 0:
        source['_total_items'] = count
    return items, max(1,(count+rows-1)//rows)


def jinan_cms_list(source, page, page_size=15):
    """Read Jinan government columns rendered by the AuthorizedRead CMS API."""
    endpoint = urllib.parse.urljoin(
        source['url'], '/api-gateway/jpaas-publish-server/front/page/build/unit'
    )
    query = {
        'parseType': 'bulidstatic',
        'webId': source['cms_web_id'],
        'tplSetId': source['cms_tpl_set_id'],
        'pageType': 'column',
        'tagId': source['cms_tag_id'],
        'editType': 'null',
        'pageId': source['cms_page_id'],
        'paramJson': json.dumps({'pageNo': page, 'pageSize': page_size}, ensure_ascii=False),
    }
    payload = json.loads(fetch(endpoint + '?' + urllib.parse.urlencode(query)))
    html = (payload.get('data') or {}).get('html')
    if not payload.get('success') or not isinstance(html, str):
        raise ValueError('Jinan government recruitment list API returned no HTML')
    items, pages = gov_list(html, source['url'], source=source)
    include_pattern = source.get('include_title_re')
    exclude_pattern = source.get('exclude_title_re')
    if include_pattern:
        items = [item for item in items if re.search(include_pattern, item['title'])]
    if exclude_pattern:
        items = [item for item in items if not re.search(exclude_pattern, item['title'])]
    return items, pages


def sdu_detail(item, source, timeout, retries):
    talks = source['adapter'] == 'sdu_talks'
    controller = 'recruitmentFair' if talks else 'recruitmentinfo'
    key = 'recruitmentFairId' if talks else 'recruitmentId'
    payload = json.loads(fetch(f'{SDU_BASE}/f/{controller}/ajax_show',
                               form={key: sdu_record_id(item['url'])}, referer=source['url'],
                               timeout=timeout, retries=retries))
    if payload.get('state') != 1:
        reason = payload.get('msg') or 'SDU detail unavailable'
        if '不存在' in reason or '审核不通过' in reason:
            raise EmptyAnnouncement(reason)
        raise ValueError(reason)
    detail = payload['object'][controller]
    html = detail.get('content') or ''
    positions = detail.get('recruitmentFairPositionList' if talks else 'recruitmentPositionList') or []
    # Some SDU talks contain only structured positions. Reuse the table parser.
    fields = ('positionName', 'demandNumber', 'studentType', 'majorName', 'cityName')
    rows = []
    for position in positions:
        if not position.get('positionName') or position['positionName'] == item['title']:
            continue
        cells = ''.join(f'<td>{html_lib.escape(str(position.get(k) or ""))}</td>' for k in fields)
        rows.append(f'<tr>{cells}</tr>')
    if rows:
        html += ('<table><tr><th>岗位名称</th><th>招聘人数</th><th>学历要求</th>'
                 '<th>专业要求</th><th>工作地点</th></tr>' + ''.join(rows) + '</table>')
    if not html.strip():
        if talks:
            raise TalkWithoutRecruitment('SDU calendar only')
        raise EmptyAnnouncement('山大招聘正文为空')
    # Use the announcement body alone, excluding unrelated recommended jobs.
    if detail.get('resumeReceiveEmail'):
        html += '<p>简历投递邮箱：' + html_lib.escape(detail['resumeReceiveEmail']) + '</p>'
    row = dict(item, sdu_detail=True, title=detail.get('title') or item['title'],
               company=detail.get('corporationName') or (detail.get('corporationinfo') or {}).get('name') or '',
               application_url=detail.get('onlineApplicationUrl'))
    if not company_matches_announcement(row['company'], row['title'], html):
        row['company'] = ''  # Publishing agencies also post on behalf of schools and hospitals.
    return parse_detail(html, row, source, fetched=True)


def sdu_list(html, base):
    root=Tree(html).root
    items=[]
    for a in root.find('a',cls='omit'):
        match=re.search(r"viewZpxx\('([^']+)'",a.attrs.get('onclick',''))
        if not match: continue
        row=a.parent.parent
        date=re.search(r'20\d{2}-\d{2}-\d{2}',row.text()) if row else None
        url=urllib.parse.urljoin(base,'/eweb/jygl/index.so')+'?'+urllib.parse.urlencode({'modcode':'jygl_zpxxck','subsyscode':'zpfw','rklx':'jyw','lmxhV':'0402','type':'ssoZxzpView','id':match[1]})
        items.append({'url':url,'title':clean(a.text()),'published_at':date[0] if date else None})
    next_links=[safe_url(a.attrs.get('href',''),base) for a in root.find('a') if 'pageMethod=next' in a.attrs.get('href','')]
    return items, next_links[0] if next_links else None


_sdei_sessions = set()


def _sdei_cookie_present():
    return any(
        (ck.domain or '').lstrip('.').endswith('school.gxjy.sdei.edu.cn')
        for ck in COOKIE_JAR
    )


def _load_warmed_schools(session_dir):
    warmed_path = session_dir / 'warmed.json'
    if not warmed_path.exists():
        return {}
    try:
        payload = json.loads(warmed_path.read_text(encoding='utf-8'))
        raw = payload.get('schools') if isinstance(payload, dict) else {}
        if not isinstance(raw, dict):
            return {}
        now_dt = dt.datetime.now(TZ)
        fresh = {}
        for school, stamp in raw.items():
            try:
                if (now_dt - dt.datetime.fromisoformat(str(stamp))).total_seconds() <= _SDEI_SESSION_TTL_SECONDS:
                    fresh[str(school)] = str(stamp)
            except (TypeError, ValueError):
                continue
        return fresh
    except Exception:
        return {}


def _persist_sdei_session(school=None, evict=False):
    if not _sdei_session_dir:
        return
    with _sdei_session_lock:
        try:
            _sdei_session_dir.mkdir(parents=True, exist_ok=True)
            cookies_path = _sdei_session_dir / 'cookies.txt'
            tmp_cookie = _sdei_session_dir / f'cookies.{os.getpid()}.tmp'
            if isinstance(COOKIE_JAR, http.cookiejar.MozillaCookieJar):
                COOKIE_JAR.save(str(tmp_cookie), ignore_discard=True, ignore_expires=True)
                os.replace(tmp_cookie, cookies_path)
            warmed = _load_warmed_schools(_sdei_session_dir)
            if school:
                if evict:
                    warmed.pop(school, None)
                else:
                    warmed[school] = dt.datetime.now(TZ).isoformat(timespec='seconds')
            atomic_json(_sdei_session_dir / 'warmed.json', {'schools': warmed}, pretty=False)
        except Exception:
            pass


_sdei_run_code_500_ids: set[str] = set()


def sdei_position_edit_id(url):
    match = re.search(r'/school/companyissueinfo/edit1/(\d+)(?:$|[?#])', str(url or ''))
    return match.group(1) if match else None


def _load_sdei_code_500_ids(session_dir):
    if not session_dir:
        return set()
    path = Path(session_dir) / 'sdei_code_500.json'
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        ids = data.get('ids') if isinstance(data, dict) else []
        return {str(v) for v in ids if isinstance(v, (str, int)) and str(v).isdigit()}
    except Exception:
        return set()


def _record_sdei_code_500_id(url):
    edit_id = sdei_position_edit_id(url)
    if not edit_id:
        return
    with _sdei_session_lock:
        _sdei_run_code_500_ids.add(edit_id)
        if _sdei_session_dir:
            try:
                _sdei_session_dir.mkdir(parents=True, exist_ok=True)
                merged = _load_sdei_code_500_ids(_sdei_session_dir) | _sdei_run_code_500_ids
                atomic_json(_sdei_session_dir / 'sdei_code_500.json', {'ids': sorted(merged)}, pretty=False)
            except Exception:
                pass


def configure_sdei_session_dir(path):
    """Enable run-scoped shared SDEI cookie & warm-school persistence across worker subprocesses."""
    global COOKIE_JAR, OPENER, _sdei_session_dir
    _sdei_sessions.clear()
    _sdei_run_code_500_ids.clear()
    if not path:
        _sdei_session_dir = None
        COOKIE_JAR = http.cookiejar.CookieJar()
        OPENER = urllib.request.build_opener(HTTPSHandler(), urllib.request.HTTPCookieProcessor(COOKIE_JAR))
        return
    session_dir = Path(path).resolve()
    session_dir.mkdir(parents=True, exist_ok=True)
    _sdei_session_dir = session_dir
    _sdei_run_code_500_ids.update(_load_sdei_code_500_ids(session_dir))
    cookies_path = session_dir / 'cookies.txt'
    jar = http.cookiejar.MozillaCookieJar(str(cookies_path))
    if cookies_path.exists():
        try:
            jar.load(ignore_discard=True, ignore_expires=True)
        except Exception:
            jar = http.cookiejar.MozillaCookieJar(str(cookies_path))
    COOKIE_JAR = jar
    OPENER = urllib.request.build_opener(HTTPSHandler(), urllib.request.HTTPCookieProcessor(COOKIE_JAR))
    if _sdei_cookie_present():
        _sdei_sessions.update(_load_warmed_schools(session_dir).keys())


def invalidate_sdei_session(url):
    """Evict cached warm state for an SDEI school after HTTP 401/403/420/429."""
    try:
        parts = urllib.parse.urlsplit(str(url or ''))
    except Exception:
        return
    if (parts.netloc or '').lower() != 'school.gxjy.sdei.edu.cn':
        return
    segments = [seg for seg in (parts.path or '').split('/') if seg]
    school = segments[0] if segments else ''
    if not school:
        return
    _sdei_sessions.discard(school)
    _persist_sdei_session(school, evict=True)


def warm_sdei_session(school):
    """Visit the school portal entry to capture session / WAF cookies before hitting AJAX endpoints."""
    if school in _sdei_sessions:
        return
    portal_url = f"https://school.gxjy.sdei.edu.cn/{school}/front/JiuYeInfo"
    started = time.monotonic()
    try:
        with collector_runtime.request_budget(12):
            collector_runtime.pace(portal_url)
            timeout = collector_runtime.remaining(10)
            req = urllib.request.Request(
                portal_url,
                headers={
                    'User-Agent': DEFAULT_USER_AGENT,
                    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
                    'Accept-Language': 'zh-CN,zh;q=0.9',
                }
            )
            with OPENER.open(req, timeout=timeout) as r:
                _ = collector_runtime.bounded_read(r, max_size=100_000, timeout=timeout)
        _sdei_sessions.add(school)
        if _sdei_session_dir and _sdei_cookie_present():
            _persist_sdei_session(school, evict=False)
    except urllib.error.HTTPError as error:
        if error.code in {401, 403, 420, 429}:
            invalidate_sdei_session(portal_url)
        if error.code in {403, 420, 429}:
            request_diagnostic(error, portal_url, 'portal', 'GET', started)
            collector_runtime.pause_on_rejection(portal_url, error)
            raise
    except collector_runtime.HostPaused as error:
        invalidate_sdei_session(portal_url)
        request_diagnostic(error, portal_url, 'shared_cooldown', 'GET', started)
        raise
    except Exception:
        _sdei_sessions.discard(school)
        pass


def sdei_position_company(row):
    for field in ('companyName', 'companyname', 'unitName', 'orgName'):
        value = row.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ''


def sdei_list(source, page):
    base = f"https://school.gxjy.sdei.edu.cn/{source['school']}/"
    warm_sdei_session(source['school'])
    positions = source['channel'] == 'positions'
    talks = source['channel'] == 'talks'
    page_size = 10 if source['channel'] == 'announcements' else 20
    if source.get('_calendar_head') and page == 1:
        page_size = 40
    params = {'pageNum': page, 'pageSize': page_size}
    url = base + ('school/companyissueinfo/list1' if positions else 'front/indexCarieList' if talks else 'front/indexZpggList')
    referer = source['url']
    extra_headers = {
        'Accept': 'application/json, text/javascript, */*; q=0.01',
        'X-Requested-With': 'XMLHttpRequest',
    }
    payload = json.loads(
        fetch(url, params, referer=referer, extra_headers=extra_headers, request_stage='positions_list')
        if positions else
        fetch(url + '?' + urllib.parse.urlencode(params), referer=referer, extra_headers=extra_headers, request_stage='talks_list' if talks else 'announcements_list', max_size=12_000_000)
    )
    if not isinstance(payload.get('rows'), list) or 'total' not in payload:
        raise ValueError('public list response missing rows/total')
    items = []
    for row in payload['rows']:
        if positions:
            company = sdei_position_company(row) or '单位名称待核实'
            role = row.get('jobsort2') or row.get('jobName') or '招聘岗位'
            title = str(company) + ' · ' + str(role)
            comid = row.get('comid') or row.get('id')
            if not comid: raise ValueError('position row missing company id')
            url = base + 'school/companyissueinfo/edit1/' + str(comid)
            values = [('工作地点', row.get('areaString')), ('学历要求', row.get('degreereq')), ('专业要求', row.get('specialty')),
                      ('薪资', row.get('basewage')), ('招聘人数', row.get('requestnum')), ('岗位职责', row.get('jobdescribe')),
                      ('任职要求', row.get('workexp')), ('报名截止', row.get('endtime'))]
            body = ''.join('<p>' + html_lib.escape(f'{key}：{value}') + '</p>' for key, value in values if value is not None)
            published = (row.get('starttime') or row.get('createtime') or '')[:10] or None
            item = {'url': url, 'title': title, 'published_at': published, 'inline_html': '<div id="zoom">' + body + '</div>',
                    'structured': row, 'kind': '具体岗位'}
        elif talks:
            if not row.get('id') or not row.get('fairName'):
                raise ValueError('talk list missing id/fairName')
            talk_row = dict(row)
            if not (isinstance(talk_row.get('schoolName'), str) and talk_row['schoolName'].strip()):
                school_label = source.get('school_name') or _SDEI_SCHOOL_NAMES.get(source.get('school'), '')
                if school_label:
                    talk_row['schoolName'] = school_label
            item = {'url': base + 'school/TblCareerFairReviewRecord/detail/' + urllib.parse.quote(str(row['id']), safe=''),
                    'title': str(row['fairName']), 'published_at': None,
                    'structured': talk_row, 'kind': '招聘公告'}
            # fairDate is the event date, not publication or application expiry.
            # Calendar facts can be published now; jobs and work cities need the detail.
            article = row.get('fairDetail') or ''
            text = clean(Tree(article).root.text()) if article else ''
            if (len(text) >= 80 and re.search(r'招聘对象|招聘岗位|岗位及专业|招聘简章|招聘需求', text)
                    and re.search(r'工作地点|简历投递|投递简历|投递方式|投递邮箱|招聘流程|网申|应聘方式|应聘流程', text)):
                item.update(inline_html='<article>' + article + '</article>', inline_talk_content=True)
        else:
            title = row['gonggaoTitle']
            url = base + 'jiuye/zhaopingg/detail/' + str(row['gonggaoId'])
            body = row.get('gonggaoContent') or ''
            published = (row.get('checkTime') or row.get('createTime') or '')[:10] or None
            item = {'url': url, 'title': title, 'published_at': published, 'inline_html': '<div id="zoom">' + body + '</div>',
                    'structured': row, 'kind': '招聘公告'}
        items.append(item)
    source['_total_items'] = int(payload['total'])
    if page_size == 40 and len(items) == 20 and source['_total_items'] > 20:
        page_size = 20  # A school may cap the requested page size.
    return items, (source['_total_items'] + page_size - 1) // page_size


def sdei_news_list(page, page_size=50, source=None):
    """Read the province-wide public 招聘速递 / 基层招考 / 专场活动 feeds.

    The hub renders these lists through its public JobFairs JSON endpoint. They
    are separate from each university's school feed and therefore catch
    province-level public institution, civil exam, and enterprise announcements
    that are not present in individual school views.
    """
    class_id = int((source or {}).get('class_id') or 96)
    effective_size = int((source or {}).get('page_size') or page_size)
    list_timeout = int((source or {}).get('list_timeout') or 8)
    list_retries = int((source or {}).get('list_retries') or 0)
    referer = f'https://gxjy.sdei.edu.cn/JobFairs/channel?classId={class_id}'
    endpoint = 'https://gxjy.sdei.edu.cn/JobFairs/channel/ajaxList?' + urllib.parse.urlencode({
        'classId': class_id, 'pageNum': page, 'pageSize': effective_size})
    # This hub is independent from school feeds. A stalled request must not
    # spend two 18-second attempts before the other regional sources can run.
    payload = json.loads(fetch(endpoint, referer=referer, timeout=list_timeout, retries=list_retries))
    data = payload.get('data')
    if payload.get('code') != 0 or not isinstance(data, dict) or str(data.get('classId')) != str(class_id):
        raise ValueError('province recruitment feed returned invalid channel')
    rows = data.get('articleList')
    total_pages = int(data.get('totalPages') or 1)
    if not isinstance(rows, list) or int(data.get('pageNum') or page) != page or not 1 <= total_pages <= 10000:
        raise ValueError('province recruitment feed returned invalid rows')
    include_pattern = (source or {}).get('include_title_re')
    identity_prefix = (source or {}).get('id') or 'sdei-news'
    items = []
    base = 'https://html.gxjy.sdei.edu.cn/'
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = clean(str(row.get('title') or ''))
        raw_siteurl = str(row.get('siteurl') or '').strip()
        if re.search(r'https?://', raw_siteurl[8:], re.I):
            continue
        href = safe_url(raw_siteurl, base)
        if not title or not href:
            continue
        if include_pattern and not re.search(include_pattern, title):
            continue
        # Keep the old canonical URL and sdei-news:id identity even though
        # the new hub emits HTTP links. Dates come from the original path,
        # never today's crawl time; details can supply the original date too.
        parts = urllib.parse.urlsplit(href)
        published = None
        if parts.hostname in {'html.gxjy.sdei.edu.cn', 'caiji.gxjy.sdei.edu.cn'}:
            href = urllib.parse.urlunsplit(parts._replace(scheme='https'))
            date = re.search(r'^/(?:publicfile/)?html/(\d{4})/(\d{2})/(\d{2})/', parts.path)
            if date:
                try:
                    published = dt.date(*map(int, date.groups())).isoformat()
                except ValueError:
                    pass
        items.append({
            'identity': f"{identity_prefix}:{row.get('id') or href}",
            'url': href,
            'title': title,
            'published_at': published,
            'kind': '招聘公告',
        })
    return items, total_pages


def bysjy_jobs_list(source, page, page_size=20):
    """Read official online job postings from a BYSJY campus recruitment portal."""
    query = urllib.parse.urlencode({
        'start': (page - 1) * page_size,
        'count': page_size + 1,
        'k': '',
        'address': '',
        'professionals': '',
        'work_type': '',
        'type': 'inner',
    })
    endpoint = urllib.parse.urljoin(source['url'], '/module/getjobs') + '?' + query
    payload = json.loads(fetch(
        endpoint,
        referer=source['url'],
        extra_headers={'X-Requested-With': 'XMLHttpRequest'},
    ))
    rows = payload.get('data')
    if payload.get('code') != 1 or not isinstance(rows, list):
        raise ValueError('BYSJY school online jobs API did not return a valid public list')
    has_next = len(rows) > page_size
    items = []
    for row in rows[:page_size]:
        if not isinstance(row, dict):
            continue
        publish_id = str(row.get('publish_id') or '').strip()
        company = clean(str(row.get('company_name') or ''))
        role = clean(str(row.get('job_name') or ''))
        if not publish_id.isdigit() or not company or not role or row.get('overdue') is True:
            continue
        detail_url = urllib.parse.urljoin(source['url'], '/detail/job?id=' + publish_id)
        published = str(row.get('publish_time') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published):
            published = None
        deadline_value = str(row.get('end_time') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', deadline_value) or int(deadline_value[:4]) >= 2100:
            deadline_value = ''
        structured = dict(row)
        structured['companyName'] = company
        if row.get('degree_require'):
            structured['degreereq'] = row['degree_require']
        if row.get('about_major'):
            structured['specialty'] = row['about_major']
        values = [
            ('招聘单位', company),
            ('岗位名称', role),
            ('岗位类别', row.get('category')),
            ('单位性质', row.get('company_property')),
            ('所属行业', row.get('industry_category')),
            ('工作地点', row.get('city_name')),
            ('学历要求', row.get('degree_require')),
            ('专业要求', row.get('about_major')),
            ('薪资', row.get('salary')),
            ('招聘人数', row.get('job_number')),
            ('福利待遇', ' '.join(filter(None, [row.get('welfare'), row.get('keywords')]))),
            ('报名截止时间', deadline_value),
        ]
        items.append({
            'identity': f"bysjy-job:{source['id']}:{publish_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': f'{company} · {role}',
            'company': company,
            'published_at': published,
            'inline_html': inline_detail(values),
            'structured': structured,
            'kind': '具体岗位',
        })
    return items, (page + 1 if has_next else page)


def official_bank_list(html, base, source):
    """Parse public recruitment announcement lists used by official bank and SOE portals.

    Each portal restricts matches to its verified dated/column article paths so
    navigation links and non-recruitment corporate notices never enter the job index.
    """
    root = Tree(html).root
    items = []
    seen = set()
    bank_type = source.get('bank_type')
    psbc_list = root.find('div', cls='col_list') if bank_type == 'psbc' else []
    if bank_type == 'sdfzjt':
        loop_boxes = root.find('div', cls='p_loopitem')
        anchors = [a for box in loop_boxes for a in box.find('a')] if loop_boxes else root.find('a')
    else:
        anchors = psbc_list[0].find('a') if len(psbc_list) == 1 else root.find('a')
    for anchor in anchors:
        href = anchor.attrs.get('href', '')
        path_date = None
        if bank_type == 'bankoftianjin':
            path_date = re.search(r'(?:/tianjincareer/zpgg/|\.?/)(20\d{2})(\d{2})(\d{2})\d+/index\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        elif bank_type == 'qlbchina':
            path_date = re.search(r'/qlbchina/(20\d{2})-(\d{2})/(\d{2})/article_\d+\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        elif bank_type == 'whccb':
            path_date = re.search(r'/whccb/(20\d{2})-(\d{2})/(\d{2})/article_\d+\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        elif bank_type == 'sdnxs':
            path_date = re.search(r'/sdnxs/374215/374221/(20\d{2})(\d{2})(\d{2})\d+/index\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        elif bank_type == 'luxin':
            if not re.search(r'/lucion-cms/html/1/+/153/62/167/\d+\.html(?:$|[?#])', href, re.I):
                continue
        elif bank_type == 'sdfzjt':
            if not re.search(r'/(?:ren-cai-yin-jin|xxgkxq|rcfzxq)/[^/?#]+|/news/\d{3,}\.html(?:$|[?#])', href, re.I):
                continue
        elif bank_type == 'sdgzkg':
            if not re.search(r'/js/f/view-A1006-\d+\.html(?:$|[?#])', href, re.I):
                continue
        elif bank_type == 'qsbank':
            path_date = re.search(r'/qsbank/(20\d{2})-(\d{2})/(\d{2})/article_\d+\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        elif bank_type == 'jngdjt':
            path_date = re.search(r'/html/(20\d{2})/(?:shzp|xyzp)_(\d{2})(\d{2})/\d+\.html(?:$|[?#])', href, re.I)
            if not path_date:
                continue
        else:
            if not re.search(r'/(20\d{4})/t20\d{6,}_?\d*\.html(?:$|[?#])', href, re.I):
                continue
            path_date = re.search(r'/t(20\d{2})(\d{2})(\d{2})', href)
        title = clean(anchor.attrs.get('title') or anchor.text())
        if bank_type in {'qlbchina', 'whccb', 'sdgzkg', 'qsbank'}:
            title = re.sub(r'\s*\[?20\d{2}-\d{2}-\d{2}\]?\s*$', '', title).strip()
        if not title or not re.search(r'招聘|人才|校园|实习|社会|博士后|选聘|引才', title):
            continue
        if re.search(r'拟接收|拟录用|录用名单|名单公示|结果公示|面试名单|笔试名单|体检通知|递补|报到的通知|入职通知', title):
            continue
        url = safe_url(href, base)
        if not url:
            continue
        if bank_type == 'jngdjt' and url.startswith('http://www.jngdjt.cn/'):
            url = 'https://' + url[len('http://'):]
        if url in seen:
            continue
        seen.add(url)
        parent = anchor
        while parent and parent.tag != 'li' and not (
            set(parent.attrs.get('class', '').split()) & {'item', 'p_loopitem', 'talent-item'}
        ):
            parent = parent.parent
        parent_text = parent.text() if parent else anchor.text()
        date_match = re.search(r'20\d{2}[-./年]\d{1,2}[-./月]\d{1,2}', parent_text)
        published = re.sub(r'[./年]', '-', date_match[0]).replace('月', '-').replace('日', '') if date_match else None
        if published:
            parts = published.split('-')
            if len(parts) == 3 and all(p.isdigit() for p in parts):
                published = f'{parts[0]}-{parts[1].zfill(2)}-{parts[2].zfill(2)}'
        if not published and path_date:
            published = f'{path_date[1]}-{path_date[2]}-{path_date[3]}'
        items.append({'url': url, 'title': title, 'published_at': published, 'kind': '招聘公告'})

    page_match = re.search(r'createPageHTML\(\s*(\d+)\s*,', html, re.I)
    if not page_match:
        page_match = re.search(r'countPage\s*=\s*(\d+)', html, re.I)
    if bank_type == 'psbc' and not items:
        expected_title = '校园招聘' if source.get('default_type') == '校招' else '社会招聘'
        titles = [clean(node.text()) for node in root.find('div', cls='col_title')]
        lists = psbc_list[0].find('ul') if len(psbc_list) == 1 else []
        if titles == [expected_title] and len(lists) == 1 and not lists[0].text().strip() and not anchors and page_match and page_match[1] == '1':
            return [], 0
        raise ValueError('邮储官网招聘栏目结构未能验证；保留历史记录')
    if bank_type == 'bankoftianjin' and not items:
        columns = root.find('div', id='zp_list')
        if len(columns) == 1 and any(clean(t.text()) == '招聘公告' for t in root.find('title')):
            lists = columns[0].find('ul', cls='list_ul')
            pages = [node.attrs.get('totalpage') for node in columns[0].find('input')
                     if node.attrs.get('name') == 'article_paging_list_hidden']
            if (pages == ['1'] and len(lists) == 1 and not lists[0].text().strip()
                    and not lists[0].find('li') and not lists[0].find('a')):
                return [], 0
        raise ValueError('天津银行官网招聘栏目结构未能验证；保留历史记录')
    return items, max(1, int(page_match[1]) if page_match else 1)


def official_bank_page_url(source, page):
    if page <= 1:
        return source['url']
    if source.get('bank_type') == 'sdgzkg':
        return f'https://www.sdgzkg.com/js/f/list-A1006?pageNo={page}&pageSize=10'
    return urllib.parse.urljoin(source['url'], f'index_{page - 1}.html')


def inline_detail(values, sections=()):
    parts = [
        '<p>' + html_lib.escape(f'{label}：{value}') + '</p>'
        for label, value in values
        if value not in (None, '', [])
    ]
    for title, content in sections:
        if content:
            parts.append('<p>' + html_lib.escape(f'{title}：{content}') + '</p>')
    return '<div id="zoom">' + ''.join(parts) + '</div>'


HOTJOB_SOURCES = {s['id']: s for s in SOURCES if s.get('adapter') == 'hotjob_jobs'}
WHCHEM_SOCIAL_CHANNEL = 'https://www.whchem.com/column/307/'


def hotjob_detail_url(source, post_id):
    route = source['id'].rsplit('-', 1)[1]
    post_type = source.get('detail_post_type') or ('society' if route == 'social' else route)
    return urllib.parse.urljoin(source['url'], f'posDetail.html?postId={post_id}&postType={post_type}')


def hotjob_jobs_list(source, page, page_size=50):
    """Read public jobs from an official Hotjob/Dayee wecruit portal API."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    corp = source['corp_code']
    endpoint = f'{origin}/wecruit/positionInfo/listPosition/{corp}'
    raw = fetch(
        endpoint,
        form={
            'isLimit': 'true',
            'pageSize': str(page_size),
            'currentPage': str(page),
            'recruitType': str(source['recruit_type']),
        },
        referer=source['url'],
    )
    payload = json.loads(raw)
    page_form = (payload.get('data') or {}).get('pageForm') or {}
    rows = page_form.get('pageData')
    if not isinstance(rows, list):
        raise ValueError('official Hotjob recruitment API returned invalid data')
    items = []
    for row in rows:
        post_id = clean(str(row.get('postId') or ''))
        title = clean(str(row.get('postName') or ''))
        if not post_id or not title:
            continue
        detail_url = hotjob_detail_url(source, post_id)
        published_raw = str(row.get('publishDate') or row.get('publishFirstDate') or '')[:10]
        published = published_raw if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published_raw) else None
        company = clean(str(row.get('orgName') or source['institution']))
        work_place = clean(str(row.get('workPlaceStr') or ''))
        subject = clean(str(row.get('subject') or ''))
        work_years = clean(str(row.get('workYears') or ''))
        structured = dict(row)
        structured.update(
            companyName=company,
            areaString=work_place,
            specialty=subject,
            workexp=work_years,
            starttime=str(row.get('publishDate') or row.get('publishFirstDate') or ''),
        )
        items.append({
            'identity': f"hotjob:{source['id']}:{post_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': published,
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    return items, page_form


def hotjob_inventory(source, status):
    """Request the first uncovered offset. Hotjob can switch 50/15 rows per page."""
    size = 50
    seen = set()
    covered = set()
    received = set()
    expected = None
    while True:
        offset = next((i for i in range(expected or 0) if i not in covered), 0)
        page = offset // size + 1
        batch, meta = hotjob_jobs_list(source, page, size)
        count = int(meta['dataCount'])
        size = int(meta['pageSize'])
        current = int(meta['currentPage'])
        if size <= 0 or current != page or count < 0 or (expected is not None and count != expected):
            raise ValueError('官网分页或职位总数变动，保留未见岗位')
        # A repeated request can fill a gap if the server now honours pageSize.
        if (current, size) in received:
            raise ValueError(f'官网分页未推进（{len(seen)}/{expected}），保留未见岗位')
        received.add((current, size))
        expected = status['total_items'] = count
        start = (current - 1) * size
        covered.update(range(start, start + len(meta['pageData'])))
        seen.update(item['identity'] for item in batch)
        complete = len(seen) == count and len(covered) == count and all(i < count for i in covered)
        yield batch, complete
        if complete:
            return
        if not batch or len(covered) >= count:
            raise ValueError(f'官网职位清单不完整（{len(seen)}/{count}），保留未见岗位')


def hotjob_jobs_detail(item, source, timeout=8, retries=1):
    """Fetch one public Hotjob position detail JSON and parse into canonical job record."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    corp = source['corp_code']
    post_id = clean(str((item.get('structured') or {}).get('postId') or ''))
    if not post_id:
        match = re.search(r'postId=([A-Za-z0-9_-]+)', item.get('url') or '')
        post_id = match.group(1) if match else ''
    if not post_id:
        raise ValueError('Hotjob postId missing')
    endpoint = f'{origin}/wecruit/positionInfo/listPositionDetail/{corp}'
    raw = fetch(
        endpoint,
        form={'postId': post_id},
        timeout=timeout,
        retries=retries,
        referer=source['url'],
    )
    payload = json.loads(raw)
    data = payload.get('data')
    if not isinstance(data, dict) or not data.get('postName') or data.get('postId') != post_id:
        raise ValueError('official Hotjob detail API returned empty data')
    company = clean(str(data.get('orgName') or item.get('company') or source['institution']))
    title = clean(str(data.get('postName') or item.get('title') or ''))
    locations = clean(str(data.get('workPlaceStr') or ''))
    if not locations and isinstance(data.get('workPlaceList'), list):
        locations = '、'.join(
            clean(str(loc.get('name') or loc.get('cityName') or loc))
            for loc in data['workPlaceList'] if loc
        )
    subject = clean(str(data.get('subject') or (item.get('structured') or {}).get('subject') or ''))
    education = clean(str(data.get('education') or ''))
    work_years = clean(str(data.get('workYears') or ''))
    salary_val = clean(str(data.get('salary') or ''))
    end_date = str(data.get('endDate') or '')[:10]
    if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', end_date) or _is_sentinel_deadline_year(int(end_date[:4])):
        end_date = ''
    values = [
        ('招聘单位', company),
        ('岗位名称', title),
        ('工作地点', locations),
        ('学历要求', education),
        ('专业要求', subject),
        ('工作经验', work_years),
        ('薪资', salary_val),
        ('报名截止时间', end_date),
    ]
    body_html = inline_detail(
        values,
        [('岗位职责', data.get('workContent')), ('任职要求', data.get('serviceCondition'))],
    )
    enriched_item = dict(item, title=title, company=company)
    res = parse_detail(body_html, enriched_item, source, fetched=True)
    res['kind'] = '具体岗位'
    if subject:
        res['majors'] = sorted(set(res.get('majors', []) + split_majors(subject)))
    return res


def zhiye_jobs_list(source, page, page_size=None):
    """Read public jobs from the official Beisen/Zhiye recruitment portal API."""
    page_size = int(page_size or source.get('page_size') or 500)
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    endpoint = origin + '/api/Jobad/GetJobAdPageList'
    display_fields = [
        'Category', 'Kind', 'LocId', 'DetailAddress', 'Org', 'HeadCount',
        'Station', 'EndTime', 'PostDate', 'Salary', 'Degree',
        'YearsOfWorking', 'ClassificationOne', 'ClassificationTwo',
    ]
    payload = fetch_json_post(
        endpoint,
        {
            'Category': [source['business_type']],
            'PageIndex': page - 1,
            'PageSize': page_size,
            'KeyWords': '',
            'SpecialType': 0,
            'PortalId': source['portal_id'],
            'DisplayFields': display_fields,
        },
        referer=source['url'],
    )
    rows = payload.get('Data')
    if payload.get('Code') != 200 or not isinstance(rows, list):
        raise ValueError('official Zhiye recruitment API returned invalid data')
    items = []
    route = 'campus' if source['business_type'] == '2' else 'social'
    for row in rows:
        job_id = row.get('JobAdId')
        detail_id = row.get('Id') or job_id
        title = clean(str(row.get('JobAdName') or ''))
        if not job_id or not title or row.get('Status') == 0:
            continue
        detail_url = origin + f'/{route}/detail?jobAdId={detail_id}'
        locations = '、'.join(clean(str(value)) for value in row.get('LocNames') or [] if value)
        deadline_value = str(row.get('EndTime') or '')[:10]
        if (not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', deadline_value) or
                _is_sentinel_deadline_year(int(deadline_value[:4]))):
            deadline_value = ''
        published = str(row.get('PostDate') or row.get('ChangeDate') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published):
            published = None
        company = _resolve_official_company(
            (row.get('Org'), row.get('ClassificationTwo')),
            source['id'],
            source['institution'],
        )
        structured = dict(row)
        structured['companyName'] = company
        detail_address = clean(str(row.get('DetailAddress') or ''))
        location_text = ' '.join(dict.fromkeys(filter(None, [locations, detail_address])))
        values = [
            ('招聘单位', company),
            ('岗位名称', title),
            ('岗位类别', row.get('ClassificationOne') or row.get('Category')),
            ('工作地点', location_text),
            ('学历要求', row.get('Degree')),
            ('工作经验', row.get('YearsOfWorking')),
            ('薪资', row.get('Salary')),
            ('报名截止时间', deadline_value),
        ]
        items.append({
            'identity': f"zhiye:{source['id']}:{job_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': published,
            'inline_html': inline_detail(values, [('岗位职责', row.get('Duty')), ('任职要求', row.get('Require'))]),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    count = int(payload.get('Count') or payload.get('Total') or len(rows))
    if count == 0 and not rows:
        return [], 0
    return items, max(1, (count + page_size - 1) // page_size)


_ZK_API_BASE = 'https://zkapi.zhaopin.com/zhaokao/api/site/portal/pc'


def _discover_zk_menu_id(origin, target_group, fallback_menu_id=''):
    """Discover the current active menu UUID for a Zhaopin ZK channel (e.g. 校园招聘 / 社会招聘)."""
    if not target_group:
        return fallback_menu_id
    try:
        raw = fetch(
            f'{_ZK_API_BASE}/cms-menu/list-portal',
            referer=f'{origin}/',
            extra_headers={'Origin': origin},
            timeout=8,
            retries=0,
            request_stage='zk_menus',
        )
        payload = json.loads(raw)
        rows = payload.get('data') if isinstance(payload, dict) else None
    except Exception:
        return fallback_menu_id
    if not isinstance(rows, list):
        return fallback_menu_id
    exact = [str(r.get('id') or '').strip() for r in rows if isinstance(r, dict) and clean(str(r.get('title') or '')) == target_group and r.get('id')]
    if exact:
        return exact[0]
    partial = [str(r.get('id') or '').strip() for r in rows if isinstance(r, dict) and target_group in clean(str(r.get('title') or '')) and r.get('id')]
    return partial[0] if partial else fallback_menu_id


def _extract_zk_notice_meta(menu_id, origin):
    """Fetch batch notice metadata (application deadline & publish date) for Zhaopin ZK portals."""
    if not menu_id:
        return '', None, False
    try:
        raw = fetch(
            f'{_ZK_API_BASE}/cms-menu/listArticleByMenuId?menuId={urllib.parse.quote(str(menu_id))}',
            referer=f'{origin}/',
            extra_headers={'Origin': origin},
            timeout=12,
            retries=1,
            request_stage='zk_notice',
        )
        payload = json.loads(raw)
        detail = (payload.get('data') or {}).get('detail') or {}
    except Exception:
        return '', None, False
    if not isinstance(detail, dict):
        return '', None, False
    news_date = str(detail.get('newsTime') or '')[:10]
    if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', news_date):
        news_date = None
    raw_html = str(detail.get('content') or '').strip()
    if not raw_html:
        return '', news_date, False
    # Remove inline formatting tags without introducing mid-digit whitespace.
    compact_html = re.sub(r'</?(?:span|strong|b|font|em|u|i|a)\b[^>]*>', '', raw_html, flags=re.I)
    notice_text = clean(Tree(compact_html).root.text())
    notice_text = re.sub(
        r'(20\d{2})\s*年\s*(\d(?:\s*\d)?)\s*月\s*(\d(?:\s*\d)?)\s*日',
        lambda m: f"{m[1]}年{re.sub(r'\\s+', '', m[2])}月{re.sub(r'\\s+', '', m[3])}日",
        notice_text,
    )
    app_match = re.search(
        r'(?:网上)?报名(?:截止)?时间[^。；;\n]{0,40}(?:至|截止(?:到|于|时间为)?|为|：|:)\s*'
        r'(20\d{2}[年./-]\d{1,2}[月./-]\d{1,2}日?)',
        notice_text,
    )
    if app_match:
        dl, _, _ = deadline(f'报名截止时间：{app_match[1]}')
    else:
        dl, _, _ = deadline(notice_text)
    return dl or '', news_date, True


def _resolve_zk_work_location(custom_loc, prv_area):
    """Prefer explicit job work location while recovering prefecture cities for county-level labels."""
    if not custom_loc:
        return prv_area
    if work_cities([f'工作地点：{custom_loc}']):
        return custom_loc
    if prv_area:
        # Check if the explicit county/area stem in custom_loc matches prv_area
        # (e.g. '山东蓬莱' inside '山东省-烟台市-蓬莱区'), avoiding HQ fallback on
        # overseas labels ('中亚') or mismatched HQ entries.
        stems = [
            re.sub(r'^(?:山东|河北|河南|山西|陕西|甘肃|青海|新疆|西藏|内蒙古|黑龙江|吉林|辽宁|江苏|浙江|安徽|福建|江西|湖北|湖南|广东|广西|海南|四川|贵州|云南|宁夏)', '', seg).strip()
            for seg in re.split(r'[、,，/\s]+', re.sub(r'及.*$', '', custom_loc))
            if seg.strip()
        ]
        stems = [s for s in stems if len(s) >= 2]
        if any(s in prv_area for s in stems):
            return f'{prv_area}（{custom_loc}）'
        resolved = []
        for s in stems:
            for suffix in ('市', '区', '县'):
                if work_cities([f'工作地点：{s}{suffix}']):
                    resolved.append(f'{s}{suffix}')
                    break
        if resolved:
            return '、'.join(dict.fromkeys(resolved))
    return custom_loc


def zk_jobs_list(source, page, page_size=500, prior_jobs=None):
    """Read public jobs from an official Zhaopin ZK portal (e.g. Shandong Gold)."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    payload = fetch_json_post(
        f'{_ZK_API_BASE}/job-info/portal-list-reformc',
        {'pageIndex': page, 'pageSize': int(page_size)},
        referer=f'{origin}/',
        extra_headers={'Origin': origin},
    )
    rows = payload.get('data')
    if payload.get('code') != 200 or not isinstance(rows, list):
        raise ValueError('official ZK recruitment API returned invalid data')
    target_group = source.get('job_group_name') or ''
    fallback_menu_id = source.get('menu_id') or ''
    menu_id = _discover_zk_menu_id(origin, target_group, fallback_menu_id) if page == 1 else fallback_menu_id
    batch_deadline, news_date, notice_ok = _extract_zk_notice_meta(menu_id, origin) if page == 1 else ('', None, True)
    prior_by_identity = {}
    if not notice_ok and isinstance(prior_jobs, dict):
        for j in prior_jobs.values():
            if isinstance(j, dict) and j.get('source_id') == source['id'] and j.get('identity'):
                prior_by_identity[j['identity']] = j
    items = []
    for row in rows:
        if not isinstance(row, dict) or row.get('status') != 1:
            continue
        if target_group and clean(str(row.get('jobGroupName') or '')) != target_group:
            continue
        job_id = clean(str(row.get('id') or ''))
        title = clean(str(row.get('jobName') or ''))
        if not job_id or not title:
            continue
        identity = f"zk:{source['id']}:{job_id}"
        prior_row = prior_by_identity.get(identity)
        if notice_ok:
            effective_deadline = batch_deadline
            effective_published = news_date
        else:
            # Never inherit deadlines across distinct jobs when notice metadata is unavailable.
            effective_deadline = str((prior_row or {}).get('deadline') or '')
            effective_published = (prior_row or {}).get('published_at') or news_date
        company = clean(str(row.get('enrollmentUnit') or source['institution']))
        # Prefer explicit job work-location custom field over prvCityArea (which may default to HQ).
        work_location = _resolve_zk_work_location(
            clean(str(row.get('customkey8a061e55f933') or '')),
            clean(str(row.get('prvCityArea') or '')),
        )
        majors_text = clean(str(row.get('customkeyd2f424be5e82') or ''))
        education = clean(str(row.get('customkey291b050bf7e2') or row.get('eduRecord') or ''))
        duty = clean(str(row.get('customkey629e3e2fa8f9') or row.get('jobDescription') or ''))
        require = clean(str(row.get('customkeybfba4d9d7e21') or ''))
        salary_val = clean(str(row.get('jobSalary') or ''))
        work_exp = clean(str(row.get('workYearStr') or ''))
        headcount = clean(str(row.get('enrollmentPlaces') or ''))
        detail_url = f'{origin}/zk/#/pages/position-detail/index?id={job_id}&prantMenuid={menu_id}'
        values = [
            ('招聘单位', company),
            ('岗位名称', title),
            ('招聘类别', row.get('jobGroupName')),
            ('工作地点', work_location),
            ('学历要求', education),
            ('专业要求', majors_text),
            ('工作经验', work_exp),
            ('招聘人数', f'{headcount}人' if headcount.isdigit() else headcount),
            ('薪资', salary_val),
            ('报名截止时间', effective_deadline),
        ]
        structured = dict(row)
        structured.update(
            companyName=company,
            specialty=majors_text,
            education_required_label=education,
            salary_label=salary_val,
            work_experience_label=work_exp,
            Duty=duty,
            Require=require,
            deadline=effective_deadline,
        )
        items.append({
            'identity': identity,
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': effective_published,
            'inline_html': inline_detail(values, [('岗位职责', duty), ('任职要求', require)]),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    if not items:
        return [], 0
    return items, 1


_SINOTRUK_EDU_MAP = {
    '0001': '博士研究生及以上',
    '0101': '硕士研究生及以上',
    '0201': '本科及以上',
    '0301': '大专及以上',
    '0401': '博士研究生及以上',
    '0501': '高中/中专及以上',
}


def sinotruk_jobs_list(source, page, page_size=200):
    """Read public jobs from the official Sinotruk recruitment API."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    payload = fetch_json_post(
        f'{origin}/hrapi/hr.recruit/data/hrSrPositionPublished/selectPage',
        {
            'applicantId': '',
            'tagIds': [],
            'keyword': '',
            'selModel': '',
            'currentPage': page,
            'pageSize': int(page_size),
        },
        referer=f'{origin}/',
    )
    rows = payload.get('records') if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError('official Sinotruk recruitment API returned invalid data')
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get('putStatus') or '') != '1' or row.get('isDelete') not in (0, '0', False, None):
            continue
        pub_id = clean(str(row.get('publishItemId') or row.get('id') or ''))
        title = clean(str(row.get('positionName') or ''))
        if not pub_id or not title:
            continue
        company = clean(str(row.get('orgName') or source['institution']))
        dept = clean(str(row.get('deptName') or ''))
        edu_raw = clean(str(row.get('education') or ''))
        education = _SINOTRUK_EDU_MAP.get(edu_raw, '') if re.fullmatch(r'\d+', edu_raw) else edu_raw
        salary_val = re.sub(r'-{2,}', '-', clean(str(row.get('salaryStandard') or '')))
        work_addr = clean(str(row.get('workAddr') or ''))
        duty = clean(str(row.get('duty') or ''))
        require = clean(str(row.get('othrerDemand') or row.get('otherDemand') or ''))
        exp = clean(str(row.get('professionExperience') or ''))
        headcount = clean(str(row.get('planNum') or ''))
        published = str(row.get('createTime') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published):
            published = None
        detail_url = f'{origin}/#/socialRecruit/item/{pub_id}'
        values = [
            ('招聘单位', company),
            ('用人部门', dept if dept and dept != company else ''),
            ('岗位名称', title),
            ('岗位类别', row.get('mainTag')),
            ('工作地点', work_addr),
            ('学历要求', education),
            ('招聘人数', f'{headcount}人' if headcount.isdigit() else headcount),
            ('薪资', salary_val),
        ]
        structured = dict(row)
        structured.update(
            companyName=company,
            education_required_label=education,
            salary_label=salary_val,
            work_experience_label=exp,
            Duty=duty,
            Require=require,
        )
        items.append({
            'identity': f"sinotruk:{source['id']}:{pub_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': published,
            'inline_html': inline_detail(
                values,
                [('工作经验与专业要求', exp), ('岗位职责', duty), ('任职要求', require)],
            ),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    total_count = int(payload.get('totalCount') or 0)
    total_pages = int(payload.get('pages') or 0)
    if total_count == 0 and not rows:
        return [], 0
    return items, max(1, total_pages or ((total_count + int(page_size) - 1) // int(page_size)))


def ciic_ihr_jobs_list(source, page, page_size=100):
    """Read public job listings from CIIC iHR portals (e.g. Bank of Qingdao)."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    payload = fetch_json_post(
        f'{origin}/api/ciic-ihr-rcr-service/rcr-positionLibrary/query-rcr-door-list',
        {
            'page': page,
            'limit': int(page_size),
            'total': 0,
            'filters': [],
            'condition': {'reqType': '', 'plName': '', 'plType': [], 'dept': [], 'workExp': []},
        },
        referer=source['url'],
        extra_headers={'Priority-Value': 'default'},
    )
    data = payload.get('data') if isinstance(payload, dict) else None
    rows = data.get('records') if isinstance(data, dict) else None
    if str(payload.get('code')) != '0' or not isinstance(rows, list):
        raise ValueError('official CIIC iHR recruitment API returned invalid data')
    base_page = source['url'].split('#', 1)[0]
    login_note = f'官网在招 · 查看完整岗位要求及投递需登录{source["institution"]}官方招聘系统。'
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        job_id = clean(str(row.get('id') or ''))
        title = clean(str(row.get('plName') or ''))
        if not job_id or not title:
            continue
        company = clean(str(row.get('reqDeptIdTxt') or source['institution']))
        work_place = clean(str(row.get('reqPosWorkPlace') or ''))
        deg = clean(str(row.get('reqPosLowestDegreeTxt') or ''))
        above = clean(str(row.get('reqPosDegreeIsAboveTxt') or ''))
        education = f'{deg}及以上' if deg and above == '是' and '及以上' not in deg else deg
        exp = clean(str(row.get('reqPosWorkExperienceTxt') or ''))
        headcount = clean(str(row.get('reqPosRcrNums') or ''))
        pl_type = clean(str(row.get('plTypeTxt') or ''))
        min_sal = row.get('reqPosMinimumMonthlySalary')
        max_sal = row.get('reqPosMaximumMonthlySalary')
        if min_sal and max_sal:
            salary_val = f'{min_sal}-{max_sal}元/月'
        else:
            salary_val = clean(str(row.get('reqPosSalaryOth') or ''))
        published = str(row.get('reqPosReleaseTime') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published):
            published = None
        detail_url = f'{base_page}#job={job_id}'
        values = [
            ('招聘单位', company),
            ('岗位名称', title),
            ('招聘类别', pl_type),
            ('工作地点', work_place),
            ('学历要求', education),
            ('工作经验', exp),
            ('招聘人数', f'{headcount}人' if headcount.isdigit() else headcount),
            ('薪资', salary_val),
        ]
        structured = dict(row)
        structured.update(
            companyName=company,
            education_required_label=education,
            work_experience_label=exp,
            salary_label=salary_val,
            login_required_for_detail=True,
        )
        items.append({
            'identity': f"ciic_ihr:{source['id']}:{job_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': published,
            'inline_html': inline_detail(values, [('官网说明', login_note)]),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    total_count = int(data.get('total') or 0)
    if total_count == 0 and not rows:
        return [], 0
    return items, max(1, (total_count + int(page_size) - 1) // int(page_size))


def sdhsg_jobs_list(source, page, page_size=50):
    """Monitor Shandong Hi-Speed Group public jobs API; cleanly distinguish empty list vs error."""
    origin = urllib.parse.urlunsplit((*urllib.parse.urlsplit(source['url'])[:2], '', '', ''))
    query = urllib.parse.urlencode({
        'recruitType': '',
        'startTime': '',
        'endTime': '',
        'areaId': '',
        'orgId': '',
        'jobType': '',
        'specialty': '',
        'page': page,
        'limit': int(page_size),
        'status': 1,
        'sidx': '',
        'order': 'desc',
    })
    raw = fetch(
        f'{origin}/sdhsghr/hr/job/weblist?{query}',
        referer=f'{origin}/',
        legacy_tls=bool(source.get('legacy_tls')),
    )
    payload = json.loads(raw)
    page_obj = payload.get('page') if isinstance(payload, dict) else None
    rows = page_obj.get('list') if isinstance(page_obj, dict) else None
    if payload.get('code') != 0 or not isinstance(rows, list):
        raise ValueError('official SDHSG recruitment API returned invalid data')
    total_count = int(page_obj.get('totalCount') or 0)
    if total_count == 0 and not rows:
        return [], 0
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        job_id = clean(str(row.get('id') or row.get('jobId') or ''))
        title = clean(str(row.get('name') or row.get('jobName') or ''))
        if not job_id or not title:
            continue
        company = clean(str(row.get('orgName') or row.get('companyName') or source['institution']))
        work_place = clean(str(row.get('areaName') or row.get('workPlace') or ''))
        education = clean(str(row.get('education') or row.get('degree') or ''))
        majors_text = clean(str(row.get('specialty') or row.get('major') or ''))
        duty = clean(str(row.get('duty') or row.get('jobDesc') or ''))
        require = clean(str(row.get('requirement') or row.get('jobRequire') or ''))
        published = str(row.get('createTime') or row.get('startTime') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', published):
            published = None
        end_date = str(row.get('endTime') or '')[:10]
        if not re.fullmatch(r'20\d{2}-\d{2}-\d{2}', end_date) or _is_sentinel_deadline_year(int(end_date[:4])):
            end_date = ''
        is_social = str(row.get('recruitType') or '') == '0'
        detail_url = (f'{origin}/#/social?jobId={job_id}' if is_social
                      else f'{origin}/#/centralizedRecruitment?orgId=1&jobId={job_id}')
        values = [
            ('招聘单位', company),
            ('岗位名称', title),
            ('招聘类别', '社招' if is_social else '校招'),
            ('工作地点', work_place),
            ('学历要求', education),
            ('专业要求', majors_text),
            ('报名截止时间', end_date),
        ]
        structured = dict(row)
        structured.update(
            companyName=company,
            specialty=majors_text,
            education_required_label=education,
            Duty=duty,
            Require=require,
            deadline=end_date,
        )
        items.append({
            'identity': f"sdhsg:{source['id']}:{job_id}",
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': published,
            'inline_html': inline_detail(values, [('岗位职责', duty), ('任职要求', require)]),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    total_pages = int(page_obj.get('totalPage') or 0)
    return items, max(1, total_pages or ((total_count + int(page_size) - 1) // int(page_size)))


def haier_jobs_list(page, page_size=500):
    """Read Haier social recruitment list API.

    Observed live row keys (33) contain metadata only (job_name, location,
    func_desc, xwinfo, bu_name, pt_name, xw_name, xwinfo_other, salary_label,
    work_experience_label, education_required_label, update_time, etc.) and do
    NOT include JD duty, requirement, or major fields (those live only in SSR
    detail HTML).
    """
    endpoint = 'https://maker.haier.net/client/job/searchdata.html'
    url = endpoint + '?' + urllib.parse.urlencode({'page': page, 'pagesize': page_size})
    payload = json.loads(fetch(url))
    data = payload.get('data') or {}
    rows = data.get('list')
    if payload.get('status') != 1 or not isinstance(rows, list):
        raise ValueError('Haier social recruitment API returned invalid data')
    items = []
    for row in rows:
        job_id = row.get('id')
        title = clean(str(row.get('job_name') or row.get('jobname') or ''))
        if not job_id or not title:
            continue
        detail_url = f'https://maker.haier.net/client/job/detail/id/{job_id}/recommend_record/1'
        company = '海尔集团'
        structured = dict(row)
        structured['companyName'] = company
        department = row.get('xwinfo') or row.get('bu_name') or row.get('xw_name') or row.get('pt_name')
        values = [
            ('招聘单位', company),
            ('岗位名称', title),
            ('岗位类别', row.get('func_desc')),
            ('业务部门', department),
            ('工作地点', row.get('location')),
            ('学历要求', row.get('education_required_label')),
            ('工作经验', row.get('work_experience_label')),
            ('薪资', row.get('salary_label')),
        ]
        items.append({
            'identity': f'haier-social:{job_id}',
            'url': detail_url,
            'application_url': detail_url,
            'title': title,
            'company': company,
            'published_at': str(row.get('update_time') or '')[:10] or None,
            'inline_html': inline_detail(values),
            'structured': structured,
            'kind': '具体岗位',
            'is_active_listing': True,
        })
    count = int(data.get('count') or len(rows))
    if count == 0 and not rows:
        return [], 0
    return items, max(1, (count + page_size - 1) // page_size)


def discover_haier_campus_activity_ids(source):
    """Discover active campus recruitment activity IDs from activityindex.html SSR radios, falling back to config."""
    cached = source.get('_discovered_activity_ids')
    if cached:
        return list(cached)
    fallback = list(source.get('activity_ids') or [])
    url = source.get('url') or ''
    if not url:
        return fallback
    try:
        html = fetch(url, timeout=8, retries=0)
        if not isinstance(html, str) or '<input' not in html.lower():
            return fallback
        soup = BeautifulSoup(html, 'html.parser')
        discovered = []
        for node in soup.select('input[name="aid"]'):
            val = str(node.get('value') or '').strip()
            if val.isdigit() and val not in discovered:
                discovered.append(val)
        if discovered:
            source['_discovered_activity_ids'] = list(discovered)
            return discovered
    except Exception:
        pass
    return fallback


def haier_campus_list(source, page, page_size=500):
    """Read Haier campus recruitment list API.

    Observed live row keys (8): id, function_id, name, city_id, fun_name,
    department, addr, click_url. JD duty/requirement/major/education fields are
    not exposed in this list API and live only in SSR detail HTML.
    """
    endpoint = 'https://maker.haier.net/client/campus/getactivityresearchlist.html'
    items = []
    total_pages = 0
    total_count = 0
    saw_rows = False
    activity_ids = discover_haier_campus_activity_ids(source)
    for activity_id in activity_ids:
        payload = json.loads(fetch(endpoint, form={
            'from': 'jituan', 'page': page, 'pagesize': page_size, 'aid': activity_id,
        }))
        data = payload.get('data') or {}
        rows = data.get('list')
        if payload.get('status') != 1 or not isinstance(rows, list):
            raise ValueError(f'Haier campus recruitment API returned invalid data for activity {activity_id}')
        count = int(data.get('count') or len(rows))
        total_count += count
        if rows:
            saw_rows = True
        if count > 0:
            total_pages = max(total_pages, (count + page_size - 1) // page_size)
        activity_name = clean(str((data.get('activity') or {}).get('name') or '海尔集团校园招聘'))
        for row in rows:
            job_id = row.get('id')
            title = clean(str(row.get('name') or ''))
            detail_url = safe_url(row.get('click_url') or '', source['url'])
            if not job_id or not title or not detail_url:
                continue
            company = '海尔集团'
            structured = dict(row)
            structured['companyName'] = company
            values = [
                ('招聘单位', company),
                ('招聘项目', activity_name),
                ('岗位名称', title),
                ('岗位类别', row.get('fun_name')),
                ('业务部门', row.get('department')),
                ('工作地点', row.get('addr')),
            ]
            items.append({
                'identity': f'haier-campus:{activity_id}:{job_id}',
                'url': detail_url,
                'application_url': detail_url,
                'title': title,
                'company': company,
                'published_at': None,
                'inline_html': inline_detail(values),
                'structured': structured,
                'kind': '具体岗位',
                'is_active_listing': True,
            })
    if total_count == 0 and not saw_rows:
        return [], 0
    return items, max(1, total_pages)


def wonder_list(html, base):
    items=[]
    for a in Tree(html).root.find('a'):
        href=a.attrs.get('href','')
        if not re.fullmatch(r'/xiaozhao/[^/]+-\d+-[a-f0-9]+/',href): continue
        text=clean(a.text())
        date=re.search(r'收录\s*(20\d{2})[.-](\d{2})[.-](\d{2})',text)
        if not date: continue
        items.append({'url':safe_url(href,base),'title':text.splitlines()[0],'published_at':'-'.join(date.groups())})
    pages=[int(x) for x in re.findall(r'/xiaozhao/page/pn(\d+)/',html)]
    return items,max(pages,default=1)


def offerjack_list(page, city='', page_size=20):
    params={'pageNum':page,'pageSize':page_size}
    if city: params['workLocation']=city
    payload=json.loads(fetch('https://www.offerjack.cn/api/offer/page?'+urllib.parse.urlencode(params)))
    if payload.get('code')==401:
        raise PublicPaginationLimit(payload.get('msg') or '公开接口未登录仅开放第一页')
    data=payload.get('data') or {}
    if payload.get('code')!=0 or not isinstance(data.get('records'),list):
        raise ValueError('public recruitment list unavailable; no authenticated fallback')
    items=[]
    for row in data['records']:
        if not isinstance(row, dict):
            continue
        company = clean(str(row.get('enterpriseName') or '招聘单位待核实'))
        batch = clean(str(row.get('recruitmentBatch') or ''))
        identity_value = row.get('id') or hashlib.sha256(
            json.dumps(row, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:20]
        values=[('企业',row.get('enterpriseName')),('工作地点',row.get('workLocation')),('招聘批次',row.get('recruitmentBatch')),
                ('毕业届别与学历',row.get('graduationYear')),('招聘岗位',row.get('position')),('企业性质',row.get('enterpriseNature')),
                ('所属行业',row.get('industry')),('报名截止',row.get('deadline'))]
        body=''.join('<p>'+html_lib.escape(f'{k}：{v}')+'</p>' for k,v in values if v)
        body+='<p>第三方公开整理的招聘线索；岗位城市和投递入口尚未通过企业原公告交叉核验。</p>'
        original=job_links.destination(row.get('announcementLink'))
        if original: body+='<p><a href="'+html_lib.escape(original,quote=True)+'">原招聘公告（来源提供）</a></p>'
        # Inline-only rows still need a distinct queue key. Never publish that key as a URL.
        identity = 'offerjack:' + str(identity_value)
        items.append({'identity':identity, 'url':original or identity,
            'title':company+' · '+batch+'招聘',
            'published_at':(row.get('updateTime') or row.get('createTime') or '')[:10] or None,
            'inline_html':'<div id="zoom">'+body+'</div>', 'structured':row})
    return items,int(data.get('pages') or 1)


def upc_nas_reader(status):
    # Spend the second attempt on the configured route and reuse it for this source.
    route = {}

    def read(url, *, timeout=8, retries=0, **kwargs):
        timeout = min(timeout, 8)
        if route:
            return fetch(url, timeout=timeout, retries=0, **route, **kwargs)
        body, options = school_list_document(url, 'nas', timeout=timeout, **kwargs)
        route.update(options)
        status['list_route'] = 'runner-proxy' if route else 'direct'
        return body

    return read


def upc_list(page, page_size=10, *, read=None):
    url = f'https://career.upc.edu.cn/career/zpxx/search/zpxx/{page}/{page_size}'
    raw = (read or fetch)(url, form={})
    payload = json.loads(raw)
    data = payload.get('data') or {}
    records = data.get('list') or []
    total = data.get('total') or 0
    items = []
    for row in records:
        if not isinstance(row, dict): continue
        zpxxid = str(row.get('zpxxid') or '')
        if not zpxxid: continue
        company = clean(str(row.get('dwmc') or '招聘单位待核实'))
        title = clean(str(row.get('zpzt') or f'{company} 招聘公告'))
        published = (row.get('fbrq') or '')[:10] or None
        deadline_val = (row.get('zpjzrq') or '')[:10] or None
        email = clean(str(row.get('jltdyx') or ''))
        website = clean(str(row.get('dwwz') or ''))
        city = clean(str(row.get('szsmc') or ''))
        province = clean(str(row.get('szssmc') or ''))
        positions = clean(str(row.get('zwmcs') or ''))
        address = clean(str(row.get('xxdz') or ''))
        nature = clean(str(row.get('xzyjmc') or ''))
        industry = clean(str(row.get('hyyjmc') or ''))
        values = [
            ('招聘单位', company),
            ('用人单位所在地', city if city and city != '市辖区' else province),
            ('单位性质', nature),
            ('所属行业', industry),
            ('招聘岗位', positions),
            ('详细地址', address),
            ('企业官网', website),
            ('简历投递邮箱', email),
            ('报名截止时间', deadline_val),
        ]
        body = ''.join('<p>' + html_lib.escape(f'{k}：{v}') + '</p>' for k, v in values if v)
        detail_url = f'https://career.upc.edu.cn/career/zpxx/view/zpxx/{zpxxid}'
        items.append({
            'identity': f'upc:{zpxxid}',
            'url': detail_url,
            'title': title,
            'published_at': published,
            'inline_html': '<div id="zoom">' + body + '</div>',
            'structured': row,
            'kind': '招聘公告',
        })
    return items, max(1, (int(total) + page_size - 1) // page_size)


def qdhrss_list(html, base):
    root = Tree(html).root
    items = []
    for li in root.find('li'):
        links = li.find('a')
        if not links: continue
        a = links[0]
        title = clean(a.attrs.get('title') or a.text())
        if not re.search(r'招聘|引才|招录|选拔|招考|遴选|岗位|优选', title):
            continue
        if re.search(r'拟聘|拟录用|录取人员|名单公示|结果公示|体检通知|递补|资格复审|成绩查询|放弃', title):
            continue
        href = a.attrs.get('href', '')
        url = safe_url(href, base)
        if not url: continue
        date_match = re.search(r'20\d{2}-\d{2}-\d{2}', li.text())
        published = date_match[0] if date_match else None
        items.append({'url': url, 'title': title, 'published_at': published, 'kind': '招聘公告'})
    pages = [1]
    page_count = re.search(r'PAGE_COUNT\s*=\s*[\"\'](\d+)', html)
    if page_count:
        pages.append(int(page_count[1]))
    if not root.find('li') or (not items and not re.search(r'/t20\d{6}_\d+\.shtml', html)):
        raise ValueError('Qingdao official notice list missing; not a verified empty page')
    for m in re.finditer(r'index_(\d+)\.shtml', html):
        pages.append(int(m.group(1)) + 1)
    return items, max(pages, default=1)


OVERSEAS_LOCATION_PATTERN = re.compile(
    r'海外|国外|境外|境外地区|海外地区|港澳台?地区|'
    r'香港(?![东南西北中]?[路街巷道])|澳门(?![东南西北中]?[路街巷道])|台湾(?![东南西北中]?[路街巷道])|'
    r'美国|加拿大|墨西哥|巴西|阿根廷|智利|秘鲁|哥伦比亚|委内瑞拉|厄瓜多尔|巴拿马|尼加拉瓜|'
    r'英国|德国|法国|意大利|西班牙|葡萄牙|荷兰|比利时|瑞士|瑞典|挪威|丹麦|芬兰|波兰|捷克|斯洛伐克|匈牙利|奥地利|希腊|爱尔兰|罗马尼亚|保加利亚|塞尔维亚|乌克兰|俄罗斯|白俄罗斯|塞浦路斯|土耳其|'
    r'日本|韩国|新加坡|马来西亚|泰国|越南|印度尼西亚|印尼|菲律宾|缅甸|柬埔寨|老挝|文莱|印度|巴基斯坦|孟加拉(?:国)?|斯里兰卡|尼泊尔|(?<!内)蒙古(?:国)?|'
    r'哈萨克斯坦|乌兹别克斯坦|吉尔吉斯斯坦|塔吉克斯坦|'
    r'阿联酋|迪拜|沙特(?:阿拉伯)?|卡塔尔|科威特|阿曼|巴林|以色列|约旦|伊拉克|伊朗|'
    r'埃及|摩洛哥|阿尔及利亚|突尼斯|南非|尼日利亚|肯尼亚|埃塞俄比亚|坦桑尼亚|加纳|安哥拉|赞比亚|津巴布韦|刚果|几内亚|利比里亚|塞内加尔|马达加斯加|'
    r'澳大利亚|澳洲|新西兰|东南亚|中亚|中东|北美|南美|拉美|欧洲|非洲|亚太地区|欧美'
)
DOMESTIC_LOCATION_PATTERN = re.compile(
    r'国内|中国大陆|中国内地|境内|内地|全国|各地可选|不限城市|各地招聘|各省市|雄安|'
    r'北京|天津|上海|重庆|山东|广东|江苏|浙江|安徽|福建|湖北|湖南|河南|陕西|四川|云南|贵州|江西|广西|海南|山西|河北|辽宁|吉林|黑龙江|甘肃|青海|宁夏|新疆|西藏|内蒙古'
)


def domestic_status(location_evidence, cities):
    """Classify only the recruitment location, keeping uncertain records visible."""
    evidence = '\n'.join(location_evidence or [])
    has_domestic = bool(cities) or bool(DOMESTIC_LOCATION_PATTERN.search(evidence))
    if not has_domestic:
        has_domestic = any(city in evidence for city in CITIES)
    has_overseas = bool(OVERSEAS_LOCATION_PATTERN.search(evidence))
    if has_overseas and not has_domestic:
        return 'overseas'
    if has_overseas and has_domestic:
        return 'mixed'
    if has_domestic:
        return 'domestic'
    return 'unknown'


_APPLICATION_LABEL = (r'(?:应聘网址|报名网址|投递网址|网申地址|招聘官网|招聘网申系统|招聘网站|招聘网址|报名系统|网上报名|'
                      r'PC端|网申链接|网申入口|投递链接|投递渠道|投递简历|报名链接|报名入口|投递)')
_APPLICATION_FIELD_RE = re.compile(_APPLICATION_LABEL + r'[：:\s（(】]*(https?://[^\s<>，。；（）」)"“”】]+)', re.I)
_APPLICATION_FILE_RE = re.compile(r'\.(?:pdf|docx?|xlsx?|zip|rar|7z|png|jpe?g|gif|webp)$', re.I)

_LABELLED_HEADING_RE = re.compile(
    r'^(?:[*★☆•·]\s*|(?:[一二三四五六七八九十\d]+[、.．)）]|[（(][一二三四五六七八九十\d]+[）)]|[【\[])\s*)?'
    rf'(?:报名时间|投递时间|网申时间|报名截止(?:时间|日期)?|投递截止(?:时间)?|网申截止(?:时间)?|报名日期|招聘截止日期|截止时间|{_APPLICATION_LABEL}|简历投递邮箱|投递邮箱|应聘邮箱)'
    r'[】\]）)]*[：: ]*$'
)
_LABELLED_VALUE_RE = re.compile(
    r'^(?:(?:即日起\s*(?:至|到|[—－～~-])?|自|截止(?:至|于|时间)?|截至|'
    r'(?:自(?:本)?公告(?:发布|公布)|自发布(?:本)?公告)(?:之日)?起?\s*(?:至|到))?'
    r'\s*20\d{2}[年./-]|https?://|[A-Za-z0-9._%+-]+@)'
)
_DEADLINE_DATE_RE = re.compile(
    r'(20\d{2})[年./-](\d{1,2})[月./-](\d{1,2})日?(?:\s*(\d{1,2})[:：时点](\d{1,2})?分?)?'
)
_DEADLINE_ENDPOINT_RE = re.compile(r'(?:截止(?:时间|日期)?[：:\s]*(?:至|于|为)?|截至|至|到|[—－～~-])\s*$')


def labelled_lines(text):
    """Join a label with the next value, never cross another named field."""
    lines=[line.strip() for line in text.splitlines() if line.strip()]
    for index,line in enumerate(lines):
        # University announcement tables and numbered headings frequently put labels and values on separate lines.
        if _LABELLED_HEADING_RE.fullmatch(line):
            following=lines[index+1] if index+1<len(lines) else ''
            if _LABELLED_VALUE_RE.match(following):
                line+='：'+following
        yield line


_MAX_VALID_DEADLINE_YEAR_OFFSET = 5


def _is_sentinel_deadline_year(year_i, now=None):
    """Treat far-future placeholder years (e.g. 2222-02-02, 2050-01-01) as unknown deadlines."""
    ref_year = (now or dt.datetime.now(TZ)).year
    return year_i > ref_year + _MAX_VALID_DEADLINE_YEAR_OFFSET


def _build_deadline_iso(year_i, month_i, day_i, h, mi):
    """Convert parsed date/time tokens to Asia/Shanghai ISO timestamp, supporting explicit 24:00 end-of-day."""
    if _is_sentinel_deadline_year(year_i):
        return None, None
    if h is not None:
        hour_i = int(h)
        minute_i = int(mi or 0)
        if hour_i == 24:
            if minute_i != 0:
                return None, None
            return dt.datetime(year_i, month_i, day_i, 23, 59, 59, tzinfo=TZ).isoformat(), 'minute'
        return dt.datetime(year_i, month_i, day_i, hour_i, minute_i, 0, tzinfo=TZ).isoformat(), 'minute'
    return dt.datetime(year_i, month_i, day_i, 23, 59, 59, tzinfo=TZ).isoformat(), 'day'


def deadline_candidates(text):
    candidates = []
    for line in labelled_lines(text):
        snippet = line[:360]
        if '截止时间' in snippet or '截止' in snippet:
            snippet = re.sub(
                r'(?:年龄|工龄|工作经历|工作年限|工作经验年限|服务期|初选|线上笔试(?:申请)?|笔试(?:申请)?|面试(?:确认)?|测评|体检)(?:及各项资格)?的?(?:计算[，,]?\s*)?的?截止时间[^，,；;。]*',
                '',
                snippet,
            )
        has_explicit_label = bool(re.search(
            r'报名时间|报名截止|报名有效期|公告有效期|投递时间|网申时间|投递截止|网申截止|'
            r'报名日期|招聘截止日期|截止时间|网申投递|简历接收|简历通道[^，,；;。]{0,8}关闭时间|'
            r'(?:^|[，,；;。、\s])(?:在线)?简历投递(?:时间|日期|截止)?(?:[：:]|\s+(?:即日起|自|20\d{2}))|'
            r'招聘时间|截止简历投递|截止报名',
            snippet,
        ))
        has_standalone_cutoff = bool(
            not has_explicit_label
            and re.search(r'20\d{2}[年./-]\d{1,2}[月./-]\d{1,2}日?(?:\s*\d{1,2}[:：时点](?:\d{1,2})?分?)?\s*截止(?:[，,。；;\s]|$|报名|投递|网申|简历)', snippet)
            and not re.search(r'年龄|工龄|工作经历|工作年限|资产|营收|交付|专利|持股|毕业|学历|学位|资格证|证书|合同|试用期|服务期|统计|计算|笔试|面试|测评|体检|初选|确认', snippet)
        )
        if not (has_explicit_label or has_standalone_cutoff):
            continue
        if re.search(r'资格证|取得(?:学历|学位|毕业证|证书)', snippet) and not re.search(r'报名截止|网申截止|投递截止|简历投递|报名时间', snippet):
            continue
        exam_cut = re.search(r'[，,；;。]\s*(?:笔试|面试|资格(?:初审|审查|复审)|体检|考察|录用)(?:时间|日期|安排)', snippet)
        if exam_cut:
            snippet = snippet[:exam_cut.start()]
        dates = list(_DEADLINE_DATE_RE.finditer(snippet))
        if not dates:
            continue
        # Publication dates in a trailing note cannot override an explicit end.
        endpoints = [match for match in dates if _DEADLINE_ENDPOINT_RE.search(snippet[:match.start()])]
        m = (endpoints or dates)[-1]
        y,mo,d,h,mi = m.groups()
        year_i, month_i, day_i = int(y), int(mo), int(d)
        # Support abbreviated range end without repeated year, e.g. "2026年12月1日至12月27日24:00"
        tail = snippet[m.end():]
        range_end = re.match(
            r'\s*(?:起\s*)?(?:至|到|—|－|-|~|～)\s*(\d{1,2})[月./-](\d{1,2})日?(?:\s*(\d{1,2})[:：时点](\d{1,2})?分?)?',
            tail,
        )
        if range_end:
            end_mo, end_d, end_h, end_mi = range_end.groups()
            end_mo_i, end_d_i = int(end_mo), int(end_d)
            end_year_i = year_i + 1 if end_mo_i < month_i else year_i
            year_i, month_i, day_i, h, mi = end_year_i, end_mo_i, end_d_i, end_h, end_mi
        elif len(dates) == 1:
            # A trailing "起至招满" describes a start, not the end of the window.
            if re.match(r'\s*(?:起|开始|开启|开通)', tail):
                continue
            if not (endpoints or re.search(r'截止|截至|关闭时间', snippet[:m.start()])
                    or re.match(r'\s*(?:之前|以前|前|止|截止)', tail)):
                continue
        try:
            value, precision = _build_deadline_iso(year_i, month_i, day_i, h, mi)
            if not value:
                continue
            candidates.append((value, snippet[:240], precision))
        except ValueError:
            continue
    return candidates


VALID_GRADUATION_YEAR_MIN = 2024
VALID_GRADUATION_YEAR_MAX = 2030


def extract_graduation_years(text):
    if not text:
        return []
    years = set()
    # A year in ``2026年校园招聘`` is the recruitment year, not the
    # graduation cohort.  Only retain explicit cohort/graduate wording here;
    # otherwise an announcement for the 2026 autumn campaign incorrectly
    # matches the 2026 graduation filter.
    for m in re.finditer(
        r'(?<!\d)(20\d{2})\s*(?:[届屆]|应届|年(?:高校|海内外|国内外|全日制|本科|硕士|博士|优秀)?应届|年(?:高校)?毕业|年?(?:度)?(?:春季(?:校园招聘|校招)|春招)|年度(?:校园招聘|校招)|(?=校园招聘|校招|秋招))',
        text,
    ):
        years.add(m.group(1))
    for m in re.finditer(r'(?<!\d)(20\d{2})\s*[-/、及与至和或]\s*(20\d{2})\s*[届屆]', text):
        years.add(m.group(1))
        years.add(m.group(2))
    for m in re.finditer(r'(?<!\d)(2\d)(?:[届屆]|秋招|春招)', text):
        years.add('20' + m.group(1))
    valid = [y for y in years if VALID_GRADUATION_YEAR_MIN <= int(y) <= VALID_GRADUATION_YEAR_MAX]
    return sorted(valid)


def deadline(text):
    unique = {v[0]: v for v in deadline_candidates(text)}
    if len(unique) == 1:
        return next(iter(unique.values()))
    if len(unique) > 1:
        days = {k[:10] for k in unique}
        if len(days) == 1:
            minute_cands = [v for v in unique.values() if v[2] == 'minute']
            if len(minute_cands) == 1:
                return minute_cands[0]
    return (None, None, None)


AGENCY_COMPANY_PAT = re.compile(r'网聘|高层次人才网|千才汇|高博中进|月生信息|南方国际人力资源|前程无忧|智联招聘|猎聘|考仕网|高校人才网|神州硕博|高才信息|海天创高')
TITLE_EMPLOYER_PAT = re.compile(
    r'^(?:[？?]|【[^】]{1,15}】|招聘\s*[|｜:：]\s*|(?:20\d{2}\s*年(?:度)?(?:上半年|下半年)?\s*)|(?:[^—\-｜|：:“”]{2,16}(?:[—\-]{2,}|[|｜]|”)\s*))*'
    r'([\u4e00-\u9fffA-Za-z0-9\uff21-\uff3a\uff41-\uff5a\uff10-\uff19（）()·—\-]{2,60}?'
    r'(?:'
    r'(?:有限责任公司|股份有限公司|有限公司)(?:[\u4e00-\u9fff0-9（）()]{2,24}?(?:分公司|支公司|分行|支行|中心|总厂|厂|研究所|研究院|设计院|分院|医院|学校|经营部|事业部|分所|实验室|局|处|站|部))?'
    r'|(?:集团|总)公司(?:[\u4e00-\u9fff0-9（）()]{2,20}?(?:研究所|研究院|设计院|分公司|医院|中心|厂|院|所))?'
    r'|(?:会计师|律师|税务师)事务所(?:[（(][\u4e00-\u9fff]{2,15}[）)])?(?:[\u4e00-\u9fff]{2,12}分所)?'
    r'|(?:银行(?:股份有限公司)?(?:[\u4e00-\u9fff]{0,15}(?:分行|支行|总行|中心|信用卡中心|软件中心))?|大学|学院|党校|中学|附属中学分校|学校|医院|研究院|研究所|设计院|设计研究院|科学研究院|科学院|实验室|开发局|就业局|气象局|地震局|水文局|航道局|海事局|管理局|广播电视台|报社|出版社)(?:[（(][\u4e00-\u9fff0-9]{2,20}[）)])?'
    r'))(?=\s|招聘|20\d{2}|校园|社会|春季|秋季|寒假|暑假|高层次|公开|诚聘|选聘|引进|常年|教师|博士|硕士|简章|公告|启事|专场|实习|特别研究助理|[—\-｜|：:]|$)'
)


def company_matches_announcement(company, title, text):
    compact = lambda value: re.sub(r'\s+', '', value or '').translate(str.maketrans('（）', '()'))
    c = compact(company)
    if not c:
        return False
    t_comp = compact(title)
    if c in t_comp or t_comp.startswith(re.sub(r'(?:股份)?(?:有限责任公司|有限公司)$', '', c)):
        return True
    if AGENCY_COMPANY_PAT.search(c):
        return False
    haystack = compact(text + '\n' + title)
    if c in haystack:
        return True
    c_no_paren = re.sub(r'\([^)]*\)', '', c)
    stems = set()
    for base in (c, c_no_paren):
        s0 = re.sub(r'(?:股份)?(?:有限责任公司|有限公司)', '', base)
        s1 = re.sub(r'(?:股份)?(?:有限责任公司|有限公司)(?:[\u4e00-\u9fff]{2,15}(?:分公司|支公司))?$', '', base)
        s2 = re.sub(r'(?:集团)?(?:控股|数字技术|光电技术|在线网络技术|互动网络技术|网络技术|信息技术|网络科技|教育科技|科技|信息|网络|软件|电子|实业|发展|投资|管理|物业管理|资产管理|商业管理|商贸|贸易|国际贸易|医药|药业|生物|医疗|汽车|通信|数字|数科|智能|商用厨具|饮料|食品|农牧|农牧食品|机器人|电气|电器|新能源|新材料|重工|机械|工程|建设|环保|环境|文化|传媒|教育|艺术培训学校|培训学校|咨询|石油技术)+?(?:集团)?(?:股份)?(?:有限责任公司|有限公司)(?:[\u4e00-\u9fff]{2,15}(?:分公司|支公司))?$', '', base)
        for s in (s0, s1, s2):
            if len(s) >= 2:
                stems.add(s)
            s_nocity = re.sub(r'^(?:北京|上海|天津|重庆|广东|江苏|浙江|山东|四川|湖北|湖南|河南|河北|福建|安徽|陕西|辽宁|江西|广西|云南|贵州|山西|内蒙古|吉林|黑龙江|新疆|甘肃|海南|宁夏|青海|西藏|深圳|广州|杭州|南京|苏州|武汉|成都|西安|济南|青岛|宁波|厦门|长沙|郑州|合肥|福州|无锡|东莞|佛山|烟台|威海|潍坊|淄博|临沂|济宁|泰安|德州|聊城|滨州|菏泽|枣庄|东营|日照|常州|南通|徐州|扬州|盐城|泰州|镇江|淮安|连云港|宿迁|温州|嘉兴|湖州|绍兴|金华|台州|丽水|衢州|舟山|芜湖|蚌埠|马鞍山|泉州|漳州|南昌|赣州|九江|上饶|宜春|吉安|株洲|湘潭|岳阳|常德|衡阳|珠海|汕头|惠州|中山|江门|湛江|肇庆|清远|桂林|柳州|南宁|海口|三亚|贵阳|遵义|昆明|拉萨|兰州|西宁|银川|乌鲁木齐|大连|沈阳|长春|哈尔滨|石家庄|保定|唐山|太原|呼和浩特|包头|昌邑|莘县)市?(?:[\u4e00-\u9fff]{1,4}[区县])?', '', s)
            if len(s_nocity) >= 2:
                stems.add(s_nocity)
    blacklist = {'公司', '集团', '科技', '有限', '控股', '实业', '国际', '中国', '山东', '北京', '上海', '深圳', '广州', '杭州', '江苏', '浙江', '广东', '信息', '网络', '软件', '电子', '医药', '医疗', '生物', '汽车', '教育', '投资', '管理', '发展', '银行', '证券', '保险', '物业', '商贸', '食品'}
    for st in stems:
        if st in blacklist:
            continue
        if len(st) >= 3 and st in haystack:
            return True
        if len(st) == 2 and re.search(rf'{re.escape(st)}(?:集团|股份|20\d{{2}}|校园|校招|秋招|春招|招聘|全球|[（(|\s—\-·])', title):
            return True
    return False


_RECRUIT_PORTAL_HOST_RE = re.compile(
    r'(?:^|\.)(?:campus|zhaopin|career|careers|join|hr|recruit|job|jobs|hotjob|zhiye|mokahr|51job|liepin|iguopin|wecruit|xiaoyuan)\.',
    re.I,
)
_RECRUIT_LINK_LABEL_RE = re.compile(
    r'网申|^报名$|报名入口|报名网站|招聘网站|招聘官网|投递|应聘|在线报名|网上报名|招聘系统|报名系统|校招'
)


def _job_min_cohort(row, text=''):
    cohorts = sorted(
        set(
            extract_graduation_years(f"{row.get('title') or ''}\n{text or ''}")
            + [str(y) for y in (row.get('graduation_years') or []) if re.fullmatch(r'20\d{2}', str(y))]
        )
    )
    return int(cohorts[0]) if cohorts else None


def _is_past_cohort_recruitment_url(url, link_title, min_cohort):
    """Return True when a recruitment/ATS portal URL encodes an earlier cohort year than min_cohort (e.g. tjyh_2026 on a 2027 campaign)."""
    if min_cohort is None or not url:
        return False
    parsed = urllib.parse.urlsplit(str(url))
    host = (parsed.netloc or '').lower()
    if not host:
        return False
    if not (_RECRUIT_PORTAL_HOST_RE.search(host) or _RECRUIT_LINK_LABEL_RE.search(str(link_title or ''))):
        return False
    path_and_query = f'{parsed.path or ""}?{parsed.query or ""}'
    url_years = [int(y) for y in re.findall(r'(?<!\d)(202\d|2030)(?!\d)', path_and_query)]
    return bool(url_years and max(url_years) < min_cohort)


def _text_application_url(value, source_url):
    url = safe_url(value, source_url, True)
    if (not url or url.rstrip('/') == source_url.rstrip('/')
            or _APPLICATION_FILE_RE.search(urllib.parse.urlsplit(url).path)):
        return None
    return url


def _extract_verified_link_application_urls(row, text):
    """Promote an unambiguous application portal link from row['links'] while rejecting homepages, attachments, third-party reposts, and past-cohort URLs."""
    links = row.get('links') or []
    if not links:
        return []
    if row.get('source_id') in {'wondercv', 'offerjack'} or row.get('provenance') == '第三方线索':
        return []
    source_url = str(row.get('source_url') or '')
    source_host = urllib.parse.urlsplit(source_url).netloc.lower()
    min_cohort = _job_min_cohort(row, text)
    candidates = []
    for lk in links:
        if not isinstance(lk, dict):
            continue
        raw_url = str(lk.get('url') or '').strip()
        link_title = str(lk.get('title') or '').strip()
        if not raw_url or not link_title:
            continue
        if not _RECRUIT_LINK_LABEL_RE.search(link_title):
            continue
        url = safe_url(raw_url, source_url, True)
        if not url:
            continue
        parsed = urllib.parse.urlsplit(url)
        host = parsed.netloc.lower()
        path = parsed.path or ''
        if not host or (source_host and host == source_host):
            continue
        if _APPLICATION_FILE_RE.search(path):
            continue
        is_dedicated_ats = bool(_RECRUIT_PORTAL_HOST_RE.search(host))
        if path in ('', '/') and not parsed.query and not parsed.fragment and not is_dedicated_ats:
            continue
        if _is_past_cohort_recruitment_url(url, link_title, min_cohort):
            continue
        if url not in candidates:
            candidates.append(url)
    return candidates


def refine_facts(job, *, fresh_detail=False):
    """Repair facts using explicit announcement evidence; retain source and collection history."""
    row=dict(job)
    text=row.get('body','')
    title=row.get('title','')
    compact=lambda value: re.sub(r'\s+','',value).translate(str.maketrans('（）','()'))
    company=(row.get('company') or '').strip()
    if company and _is_placeholder_company(company):
        fallback_company = _SOURCE_INSTITUTIONS.get(row.get('source_id') or '') or ''
        if fallback_company:
            company = fallback_company
    row['company']=company
    if not company and row.get('company_original') and row.get('company_note') == '来源单位字段与公告未能对应，企业名称待核对。':
        company = (row['company_original'] or '').strip()
        row['company'] = company
        row.pop('company_conflict', None)
        row.pop('company_note', None)
    # Some SDEI calendar rows put the organisation code in companyName.
    # Keep that raw value for traceability; it is not a displayable employer name.
    if re.fullmatch(r'[0-9]{2}[0-9A-Z]{16}', compact(company)):
        row.setdefault('company_original', company)
        row.update(company='', company_conflict=True,
                   company_note='来源单位字段为机构识别码；企业名称需按公告核实。')
        company=''
    # Prefer a full employer name whose explicitly declared abbreviation occurs in the title.
    aliases=re.findall(r'([\u4e00-\u9fffA-Za-z0-9（）()·]{3,60}(?:有限责任公司|有限公司))\s*[（(]以下简称[：: ]*[“「\"]([^”」\"]{2,30})[”」\"]',text)
    candidates={name for name,alias in aliases if compact(alias) in compact(title) and alias not in {'公司','集团','本公司','企业'}}
    # A legal employer name at the beginning of the recruitment title is also explicit evidence.
    match=TITLE_EMPLOYER_PAT.match(title.strip())
    host_school = (row.get('source_name') or '').split('·')[0].strip()
    if (
        match
        and not re.search(r'招聘|简章|公告|启事|双选会|宣讲会|高层次人才|急需紧缺', match[1])
        and not re.match(r'^(?:关于|开展|组织|召开|举办|通知|面向|联合|多家|部分|各|我校|高校|校园|全省|全市|全国|重点|知名|优质|国有|民营|大型|商业|股份制|地方|城市|农村)', match[1])
        and match[1] != host_school
    ):
        candidates.add(match[1])
    pass
    # A company introduction may name the legal employer without declaring an
    # alias. Require its name to end with the employer phrase in the title;
    # merely mentioning a customer/parent company elsewhere is not evidence.
    title_employer = re.split(r'20\d{2}|校园招聘|招聘', compact(title), maxsplit=1)[0]
    introductions = re.findall(
        r'(?:^|\n)[ \t]*(?:[一二三四五六七八九十\d]+[、.．][ \t]*)?'
        r'[【\[]?(?:公司|企业|单位)(?:简介|介绍)[】\]]?[：: \t]*\n?[ \t]*'
        r'([\u4e00-\u9fffA-Za-z0-9（）()·]{2,60}?(?:有限责任公司|有限公司))'
        r'(?=[（(，,。\s]|是|为|成立|$)', text)
    if len(title_employer) >= 4 and job.get('kind', '招聘公告') != '具体岗位':
        for name in introductions:
            stem = re.sub(r'(?:股份)?(?:有限责任公司|有限公司)$', '', compact(name))
            if stem.endswith(title_employer):
                candidates.add(name)
    replacement=next(iter(candidates)) if len(candidates)==1 else ''
    conflict=bool(company and row.get('source_id','').endswith('-announcements') and not company_matches_announcement(company, title, text))
    # Checked via company_matches_announcement above.
    # Retain explicit legal suffix and core brand stem check.
    if replacement and (not company or conflict) and compact(replacement)!=compact(company):
        row['company']=replacement
        row['company_note']='企业名称按公告标题、明确简称或公司简介中的对应关系整理。'
        if company:
            row.setdefault('company_original', company)
            row['company_conflict']=True
    elif conflict:
        row['company']=''
        row['company_original']=company
        row['company_conflict']=True
        row['company_note']='来源单位字段与公告未能对应，企业名称待核对。'
    expires,evidence,precision=deadline(text)
    if expires or deadline_candidates(text):
        row.update(deadline=expires,deadline_evidence=evidence,deadline_precision=precision)
    elif row.get('deadline'):
        dl_match = re.match(r'^(\d{4})-', str(row.get('deadline')))
        if dl_match and _is_sentinel_deadline_year(int(dl_match.group(1))):
            row.update(deadline=None, deadline_evidence=None, deadline_precision=None)
    if row.get('detail_source_mode') == 'reused':
        _apply_sdei_listing_deadline(row)
    application=[]
    emails=list(row.get('emails') or [])
    for line in labelled_lines(text):
        # Only repair whitespace immediately after a URL scheme, not arbitrary URL contents.
        line=re.sub(r'(https?://)[ \t]+',r'\1',line,flags=re.I)
        for match in _APPLICATION_FIELD_RE.finditer(line):
            url = _text_application_url(match[1], row.get('source_url') or '')
            if url:
                application.append(url)
        if re.search('报名|投递|简历|应聘',line):
            emails.extend(re.findall(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',line))
    # Filter out misleading past-cohort recruitment portal links (e.g. tjyh_2026 on a 2027 campaign).
    min_cohort = _job_min_cohort(row, text)
    if min_cohort is not None and isinstance(row.get('links'), list):
        row['links'] = [
            lk for lk in row['links']
            if not (isinstance(lk, dict) and _is_past_cohort_recruitment_url(lk.get('url'), lk.get('title'), min_cohort))
        ]
    if min_cohort is not None and row.get('application_url') and _is_past_cohort_recruitment_url(row['application_url'], row.get('title'), min_cohort):
        row['application_url'] = None
    if row.get('application_url') and re.match(
        r'^https?://career\.upc\.edu\.cn/career/zpxx/view/zpxx/(?:www\.|[a-z0-9-]+\.(?:com|cn|org|net|edu|gov))',
        str(row['application_url']),
        re.I,
    ):
        row['application_url'] = None
    # Several distinct application paths require the original announcement to disambiguate.
    # An explicit current notice can replace a stale probe URL, but offline
    # reprojection must not overwrite a retained application link by guessing,
    # and prose URLs must never overwrite a structured official job detail URL.
    protected_detail_app = _has_protected_official_detail_url(row)
    if ((fresh_detail or not row.get('application_url')) and not protected_detail_app
            and len(set(application)) == 1
            and not _is_downgraded_same_host_home_url(row.get('application_url'), application[0])
            and not _is_past_cohort_recruitment_url(application[0], row.get('title'), min_cohort)):
        row['application_url']=application[0]
    elif not application and not row.get('application_url'):
        link_apps = _extract_verified_link_application_urls(row, text)
        if len(link_apps) == 1:
            row['application_url'] = link_apps[0]
    if company and re.search(r'(?:会计师|律师|税务师)事务所|特殊普通合伙|普通合伙', company):
        sectors_now = list(row.get('sectors') or [])
        if '国企' in sectors_now:
            cleaned_sectors = [s for s in sectors_now if s != '国企']
            row['sectors'] = cleaned_sectors or ['企业 / 其他']
    row['emails']=list(dict.fromkeys(emails))
    return row


def _has_protected_official_detail_url(row):
    app_url = (row.get('application_url') or '').strip()
    src_url = (row.get('source_url') or '').strip()
    if not app_url or app_url != src_url or row.get('kind') != '具体岗位':
        return False
    sid = row.get('source_id') or ''
    if sid in _OFFICIAL_DIRECT_POSITION_SOURCES:
        return True
    return bool(re.search(r'/(?:campus|social)/detail\?jobAdId=|/job/detail|/position/detail', app_url, re.I))


def _is_downgraded_same_host_home_url(existing_url, candidate_url):
    if not existing_url or not candidate_url:
        return False
    try:
        ex = urllib.parse.urlsplit(existing_url)
        ca = urllib.parse.urlsplit(candidate_url)
    except ValueError:
        return False
    ex_host = (ex.hostname or '').lower().removeprefix('www.')
    ca_host = (ca.hostname or '').lower().removeprefix('www.')
    if not ex_host or ex_host != ca_host:
        return False
    ex_path = ex.path.strip('/')
    ca_path = ca.path.strip('/')
    ex_specific = bool(ex.query) or ('/' in ex_path) or bool(re.search(r'detail|job|position|view|\d{4,}', ex_path, re.I))
    ca_generic = not ca.query and ca_path.lower() in {'', 'index.html', 'home', 'campus', 'social', 'jobs', 'careers'}
    return ex_specific and ca_generic


def requires_position_detail(job):
    if job.get('kind') and job.get('kind') != '具体岗位':
        return False
    url = job.get('source_url') or job.get('url') or ''
    return bool(re.fullmatch(r'https://school\.gxjy\.sdei\.edu\.cn/[^/]+/school/companyissueinfo/edit1/\d+/?', url, flags=re.IGNORECASE))


def publishable_job(job):
    if job.get('source_id', '').endswith('-talks') and job.get('event_verification') == 'official_list':
        return bool(extract_talk_event(job))
    if job.get('detail_verification') == 'failed':
        return False
    if requires_verified_detail(job):
        return job.get('detail_verification') == 'verified'
    return True


def requires_verified_detail(job):
    url = job.get('source_url') or job.get('url') or ''
    return (requires_position_detail(job) or '/school/TblCareerFairReviewRecord/detail/' in url
            or job.get('source_id', '').endswith('-talks'))


def _sdei_listing_deadline_line(structured):
    value = structured.get('endtime') or structured.get('endTime')
    return '报名截止：' + str(value).replace('T', ' ') if value else ''


def sdei_code_only_role(item):
    role = str((item.get('structured') or {}).get('jobsort2') or '').strip()
    if not role:
        title = str(item.get('title') or '').strip()
        if ' · ' in title:
            role = title.rsplit(' · ', 1)[-1].strip()
    return bool(re.fullmatch(r'[A-Za-z]\d{3,4}|\d{5,6}', role))


def parse_sdei_position_detail(html, item, source):
    if html and html.lstrip().startswith('{'):
        payload = json.loads(html)
        if str(payload.get('code')) == '500':
            raise SdeiDetailSystemError('岗位详情返回系统错误（code=500），未核实')
    if not html or len(html.strip()) < 80:
        raise ValueError('详情页内容为空或过短；无法访问')
    if re.search(r'<(?:h1|h2|div|p)[^>]*>(?:请登录|统一身份认证|登录后查看|用户登录)<', html):
        raise ValueError('详情页需要登录，求职者无法直接查看')
    if html.strip().startswith('<div id="zoom">列表') or '<div id="zoom">列表职责</div>' in html:
        raise ValueError('非真实详情页')

    soup = BeautifulSoup(html, 'html.parser')
    fields = {}
    nodes = soup.select('.info-item')
    if not nodes:
        raise ValueError('岗位详情缺少有效结构节点(.info-item)；可能为错误页或无法访问')
    for node in nodes:
        label = node.find('strong')
        if label:
            key = label.get_text(strip=True).rstrip('：:')
            value = node.get_text(' ', strip=True)[len(label.get_text(' ', strip=True)):].strip().lstrip('：:').strip()
            fields[key] = value

    company = fields.get('单位名称', '') or sdei_position_company(item.get('structured') or {}) or item.get('company', '')
    if not company:
        parts = item.get('title', '').split(' · ')
        if len(parts) > 1 and parts[0] != '单位名称待核实':
            company = parts[0]

    # Only reject if completely empty or devoid of any recognizable job info.
    if not company and len(soup.get_text(strip=True)) < 50:
        raise ValueError('岗位详情缺少有效信息；可能为错误页或无法访问')

    structured = dict(item.get('structured') or {})
    if company:
        structured.update(companyName=company, companyname=company)
    if fields.get('学历要求'):
        structured['degreereq'] = fields['学历要求']
    if fields.get('工作地点'):
        structured['workplace'] = fields['工作地点']
    if fields.get('专业要求'):
        structured['specialty'] = fields['专业要求']

    role = structured.get('jobsort2') or (item['title'].split(' · ')[-1] if ' · ' in item['title'] else item['title'])
    display_title = (company + ' · ' + role) if company else item['title']

    body = '<div id="zoom">' + (''.join(str(node) for node in nodes) if nodes else str(soup.find('body') or html[:2000]))
    cutoff_line = _sdei_listing_deadline_line(structured)
    if cutoff_line:
        body += '<p>' + html_lib.escape(cutoff_line) + '</p>'
    body += '</div>'

    job = parse_detail(body, dict(item, title=display_title, structured=structured, kind='具体岗位'), source)
    job['kind'] = '具体岗位'
    if fields.get('专业要求'):
        job['majors'] = sorted(set(job.get('majors', []) + split_majors(fields['专业要求'])))
    if fields.get('学历要求'):
        job['education'] = fields['学历要求']
    if fields.get('工作地点'):
        job['city'] = fields['工作地点']

    job['detail_verification'] = 'verified'
    job['structured'] = structured
    return job


SDEI_REUSE_ENABLED_SOURCES = frozenset(f'{school}-positions' for school, _ in SDEI_SCHOOLS)
SDEI_REUSE_PILOT_SOURCES = SDEI_REUSE_ENABLED_SOURCES

SDEI_POSITION_COMID_RE = re.compile(
    r'^https://school\.gxjy\.sdei\.edu\.cn/([^/]+)/school/companyissueinfo/edit1/(\d+)/?$',
    re.I,
)

SDEI_REUSE_DETAIL_FIELDS = (
    'body', 'positions', 'position_count', 'majors', 'city', 'cities', 'location_evidence',
    'education', 'deadline', 'deadline_evidence', 'deadline_precision',
    'application_url', 'emails', 'graduation_years',
)

_SDEI_REUSE_PLACEHOLDER_COMPANIES = frozenset({'单位名称待核实'})
_SDEI_REUSE_PLACEHOLDER_ROLES = frozenset({'招聘岗位'})


def _norm_reuse_token(value):
    return re.sub(r'[\s()（）【】\[\]·•\-—]+', '', str(value or '')).lower()


def _extract_reuse_iso_day(value):
    text = str(value or '').strip().replace('/', '-')[:10]
    return text if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', text) else ''


def _apply_sdei_listing_deadline(job):
    value, evidence, precision = deadline(_sdei_listing_deadline_line(job.get('structured') or {}))
    if value:
        job.update(deadline=value, deadline_evidence=evidence, deadline_precision=precision)
        # parse_sdei_position_detail appends the school's list deadline as the last line.
        body = re.sub(r'(?:^|\n)报名截止：[^\n]*\Z', '', job.get('body') or '')
        job['body'] = (body + '\n' + evidence).strip()


def _sdei_deadline_key(value, precision):
    if value and precision == 'minute':
        return str(value)[:19].replace(' ', 'T')
    return _extract_reuse_iso_day(value)


def _sdei_deadlines_conflict(a, b):
    # A day-only date and a time on that day are compatible.
    return bool(a and b) and not (a.startswith(b) or b.startswith(a))


def sdei_reuse_identity(record):
    """Extract normalized identity and consistency fields symmetrically for verified jobs and pending items."""
    structured = record.get('structured') or {}
    raw_comp = (
        sdei_position_company(structured)
        or sdei_position_company(record)
        or record.get('company')
        or ''
    )
    raw_role = (
        structured.get('jobsort2')
        or structured.get('jobName')
        or structured.get('gwmc')
        or ''
    )
    if not raw_role:
        title_str = str(record.get('title') or '')
        if '·' in title_str:
            raw_role = title_str.rsplit('·', 1)[1].strip()
    comp = _norm_reuse_token(raw_comp)
    role = _norm_reuse_token(raw_role)
    if comp in _SDEI_REUSE_PLACEHOLDER_COMPANIES:
        comp = ''
    if role in _SDEI_REUSE_PLACEHOLDER_ROLES or re.fullmatch(r'[a-z]\d{3}|\d{5}', role):
        role = ''
    cities = set(record.get('cities') or [])
    if not cities:
        area = str(structured.get('areaString') or '').strip()
        if area:
            cities = set(cities_in_text(area))
    if record.get('deadline'):
        dl = _sdei_deadline_key(record['deadline'], record.get('deadline_precision'))
    else:
        value, _, precision = deadline(_sdei_listing_deadline_line(structured))
        dl = _sdei_deadline_key(value, precision)
    app_url = str(record.get('application_url') or '').strip().rstrip('/')
    return {
        'company': comp,
        'role': role,
        'cities': cities,
        'deadline': dl,
        'application_url': app_url,
    }


def _cand_reuse_identity(cand):
    if isinstance(cand.get('identity'), dict):
        ident = cand['identity']
        return {
            'company': ident.get('company', ''),
            'role': ident.get('role', ''),
            'cities': set(ident.get('cities') or ()),
            'deadline': _sdei_deadline_key(cand.get('deadline'), cand.get('deadline_precision')) or ident.get('deadline', ''),
            'application_url': ident.get('application_url', ''),
        }
    if all(k in cand for k in ('company', 'role', 'cities', 'deadline', 'application_url')) and 'structured' not in cand:
        return {
            'company': cand['company'],
            'role': cand['role'],
            'cities': set(cand.get('cities') or ()),
            'deadline': cand['deadline'],
            'application_url': cand['application_url'],
        }
    return sdei_reuse_identity(cand)


def sdei_reuse_match_status(item_info, cand):
    """Return 'match', 'conflict', or 'missing'. Both company and role must be non-empty and identical."""
    cand_info = _cand_reuse_identity(cand)
    if not item_info['company'] or not cand_info['company'] or not item_info['role'] or not cand_info['role']:
        return 'missing'
    if item_info['company'] != cand_info['company']:
        return 'conflict'
    if item_info['role'] != cand_info['role']:
        return 'conflict'
    if _sdei_deadlines_conflict(item_info['deadline'], cand_info['deadline']):
        return 'conflict'
    item_cities = set(item_info.get('cities') or ())
    cand_cities = set(cand_info.get('cities') or ())
    if item_cities and cand_cities and not (item_cities & cand_cities):
        return 'conflict'
    if item_info['application_url'] and cand_info['application_url'] and item_info['application_url'] != cand_info['application_url']:
        return 'conflict'
    return 'match'


def sdei_reuse_donors_conflict(donors):
    """Return True if any pair of verified donors for a comid disagree on core fields."""
    if len(donors) < 2:
        return False
    infos = [_cand_reuse_identity(d) for d in donors]
    for i in range(len(infos)):
        a = infos[i]
        for j in range(i + 1, len(infos)):
            b = infos[j]
            if a['company'] and b['company'] and a['company'] != b['company']:
                return True
            if a['role'] and b['role'] and a['role'] != b['role']:
                return True
            if _sdei_deadlines_conflict(a['deadline'], b['deadline']):
                return True
            if a['cities'] and b['cities'] and not (a['cities'] & b['cities']):
                return True
            if a['application_url'] and b['application_url'] and a['application_url'] != b['application_url']:
                return True
    return False


def evaluate_sdei_reuse_candidates(item, candidates, all_donors=None):
    """Conflict-first matcher shared by preview estimation and live pilot reuse."""
    if not candidates:
        return 'none', None
    item_info = sdei_reuse_identity(item)
    statuses = [sdei_reuse_match_status(item_info, cand) for cand in candidates]
    donors_to_check = all_donors if all_donors is not None else candidates
    if 'conflict' in statuses or sdei_reuse_donors_conflict(donors_to_check):
        return 'conflict', None
    matches = [cand for cand, st in zip(candidates, statuses) if st == 'match']
    if matches:
        best = max(matches, key=lambda c: (str(c.get('detail_verified_at') or c.get('verified_at') or ''), str(c.get('source_url') or '')))
        return 'match', best
    return 'missing', None


def extract_sdei_reuse_donor(job, cutoff=''):
    """Extract a serializable non-reused verified donor record for sdei_comid_cache.json."""
    if not isinstance(job, dict):
        return None
    if job.get('detail_verification') != 'verified':
        return None
    if job.get('detail_source_mode') == 'reused':
        return None
    url = str(job.get('source_url') or job.get('url') or '')
    match = SDEI_POSITION_COMID_RE.match(url)
    if not match:
        return None
    verified_at = str(job.get('detail_verified_at') or job.get('last_verified_at') or '')
    if not verified_at or (cutoff and verified_at < cutoff):
        return None
    school, comid = match.group(1).lower(), match.group(2)
    ident = sdei_reuse_identity(job)
    donor = {
        'school': school,
        'comid': comid,
        'source_id': job.get('source_id') or f'{school}-positions',
        'source_url': url,
        'detail_verified_at': verified_at,
        'verified_at': verified_at,
        'detail_verification': 'verified',
        'identity': {
            'company': ident['company'],
            'role': ident['role'],
            'cities': sorted(ident['cities']),
            'deadline': ident['deadline'],
            'application_url': ident['application_url'],
        },
    }
    for field in SDEI_REUSE_DETAIL_FIELDS:
        if field in job:
            val = job[field]
            donor[field] = copy.deepcopy(val) if isinstance(val, (list, dict)) else val
    return donor


def build_sdei_comid_cache(jobs, refresh_hours=72, now=None):
    """Build {comid: [donor, ...]} from fresh verified non-reused SDEI position records."""
    now_dt = now or dt.datetime.now(TZ)
    cutoff = (now_dt - dt.timedelta(hours=max(1, int(refresh_hours or 72)))).isoformat(timespec='seconds')
    by_comid = {}
    for job in jobs:
        donor = extract_sdei_reuse_donor(job, cutoff=cutoff)
        if not donor:
            continue
        bucket = by_comid.setdefault(donor['comid'], [])
        replaced = False
        for idx, existing in enumerate(bucket):
            if existing.get('school') == donor['school'] and existing.get('source_url') == donor['source_url']:
                if donor['verified_at'] >= str(existing.get('verified_at') or ''):
                    bucket[idx] = donor
                replaced = True
                break
        if not replaced:
            bucket.append(donor)
    return by_comid


def apply_sdei_reuse_donor(item, source, donor, now, listing_signature_fn=None):
    """Materialize a target SDEI position record by copying only verified detail fields from a clean donor."""
    target_item = dict(item, kind='具体岗位')
    job = parse_detail('<div id="zoom"></div>', target_item, source)
    job['id'] = item.get('target_id') or item_id(item)
    job['identity'] = item.get('identity', item['url'])
    job['source_id'] = source['id']
    job['source_name'] = source['name']
    job['source_url'] = item['url']
    job['published_at'] = item.get('published_at')
    job['title'] = item.get('title') or job.get('title') or ''
    job['structured'] = copy.deepcopy(item.get('structured') or {})
    job['kind'] = '具体岗位'
    if listing_signature_fn:
        sig = listing_signature_fn(item)
        if sig:
            job['listing_signature'] = sig

    job['body'] = donor.get('body') or ''
    positions = copy.deepcopy(donor.get('positions') or [])
    job['positions'] = positions
    if 'position_count' in donor:
        job['position_count'] = donor['position_count']
    elif positions:
        job['position_count'] = len(positions)
    else:
        job.pop('position_count', None)
    job['majors'] = list(donor.get('majors') or [])
    if donor.get('city'):
        job['city'] = donor['city']
    job['cities'] = list(donor.get('cities') or [])
    job['location_evidence'] = list(donor.get('location_evidence') or [])
    job['education'] = donor.get('education') or '未明确 / 见原公告'
    job['deadline'] = donor.get('deadline')
    job['deadline_evidence'] = donor.get('deadline_evidence')
    job['deadline_precision'] = donor.get('deadline_precision')
    _apply_sdei_listing_deadline(job)
    job['application_url'] = donor.get('application_url')
    job['emails'] = list(donor.get('emails') or [])
    job['graduation_years'] = list(donor.get('graduation_years') or [])

    job['excerpt'] = clean(re.sub(r'<[^>]+>', ' ', job['body']))[:300] or job.get('excerpt') or ''
    job['domestic_status'] = domestic_status(job['location_evidence'], job['cities'])
    combined = (job.get('title') or '') + '\n' + (job.get('body') or '')
    job['directions'] = [
        label for label, pattern in [
            ('财务 / 经济', r'财务|会计|审计|经济|金融|财会'),
            ('管理 / 职能', r'管理|行政|人力|人事|运营|采购|职能|管培'),
            ('技术 / 研发', r'研发|工程师|技术|算法|软件'),
            ('市场 / 销售', r'市场|销售|营销|客户经理'),
        ] if re.search(pattern, combined)
    ]
    job.update(employer_identity(job))
    job['detail_verified_at'] = donor.get('detail_verified_at') or donor.get('verified_at')
    job['detail_verification'] = 'verified'
    job['detail_source_mode'] = 'reused'
    job['detail_reused_from'] = donor['source_url']
    job['detail_reused_at'] = now
    return job


def try_reuse_sdei_position(item, source, reuse_cache, now, cutoff='', listing_signature_fn=None):
    """Attempt cross-school comid reuse strictly for pilot sources and verified non-reused donors."""
    if source.get('id') not in SDEI_REUSE_PILOT_SOURCES or not reuse_cache:
        return None
    if not requires_position_detail(item) or item.get('is_probe'):
        return None
    match = SDEI_POSITION_COMID_RE.match(str(item.get('url') or ''))
    if not match:
        return None
    school, comid = match.group(1).lower(), match.group(2)
    by_comid = reuse_cache.get('by_comid') if isinstance(reuse_cache.get('by_comid'), dict) else reuse_cache
    raw_donors = by_comid.get(comid) or []
    fresh_donors = []
    for donor in raw_donors:
        if not isinstance(donor, dict):
            continue
        if donor.get('detail_source_mode') == 'reused':
            continue
        if donor.get('detail_verification', 'verified') != 'verified':
            continue
        v_at = str(donor.get('detail_verified_at') or donor.get('verified_at') or '')
        if not v_at or (cutoff and v_at < cutoff):
            continue
        fresh_donors.append(donor)
    candidates = [d for d in fresh_donors if str(d.get('school') or '').lower() != school]
    outcome, best_donor = evaluate_sdei_reuse_candidates(item, candidates, all_donors=fresh_donors)
    if outcome != 'match' or not best_donor:
        return None
    return apply_sdei_reuse_donor(item, source, best_donor, now, listing_signature_fn=listing_signature_fn)


_EDU_REQ_HEADING_RE = re.compile(
    r'(?:^|\n)\s*(?:[一二三四五六七八九十\d]+[、.．]\s*)?[【\[]?(?:任职要求|岗位要求|任职资格|应聘条件|资格条件|岗位条件|招聘要求|招聘条件|基本要求|基本条件|岗位资格)[】\]]?\s*[：:]?'
)
_EDU_NEXT_SECTION_RE = re.compile(
    r'\n\s*(?:[一二三四五六七八九十\d]+[、.．]\s*)?[【\[]?(?:岗位职责|工作职责|工作内容|职位描述|工作地点|工作地址|薪资福利|福利待遇|薪酬福利|报名方式|投递方式|应聘方式|联系我们|联系方式|公司简介|企业简介|单位介绍|关于我们)[】\]]?\s*[：:]?'
)
_EDU_NOISE_SENTENCE_RE = re.compile(
    r'占比|比例|工作站|流动站|创新实践基地|(?<!教)师资|学位点|学科点|校友|'
    r'补贴|津贴|安家费|购房补贴|(?:年薪|月薪|起薪)\s*[:：]?\s*\d|(?:本科|硕士|博士)\s*[:：]?\s*(?:年薪|月薪)?\s*\d+(?:-\d+)?\s*[万千kKwW元]|'
    r'拥有[^，,。；;]{0,12}(?:博士|硕士)|现有[^，,。；;]{0,12}(?:博士|硕士)|团队[^，,。；;]{0,12}(?:博士|硕士)'
)
_EDU_HEADER_LINE_RE = re.compile(
    r'(?:^|\n)\s*(?:学历要求|教育水平|教育背景|最低学历|学历)[：:]\s*([^\n]+)'
)
_EDU_TEACHING_TARGET_RE = re.compile(
    r'(?:高中|初中|小学|大专|专科|本科|硕士|博士|研究生)(?:生)?(?:课程|教学|授课|辅导|学员|学生|阶段|留学|申请|备考|教研|教材|题库|班级|项目|升学|规划|顾问|咨询|考试|培训|英语|数学|语文|物理|化学|生物|地理|历史|政治|学科)'
)
_EDU_PRIORITY_ONLY_RE = re.compile(
    r'(?:全日制|统招|国家承认|国内外|普通高校|重点高校|高校|大学|985|211|双一流|海外|有|具备|持有|具有|或|及)?'
    r'(?:(?:大专|专科|高职|本科|学士|硕士研究生|硕士|博士研究生|博士|研究生|硕博|本硕)(?:及以上|以及以上|以上|或以上|或者以上)?(?:生|学历|学位|学历学位|毕业)?(?:者)?)'
    r'(?:[^，,。；;\n]{0,8}?(?:优先|加分|更佳|为佳|尤佳))'
)
_EDU_ABOVE_RE = re.compile(
    r'(?:全日制|统招|国家承认|国内外|普通高校|重点高校|高校|大学|第一学历(?:为)?|(?:学历|教育水平|教育背景)(?:要求)?[：:\s]*)?'
    r'(大专|专科|高职|本科|学士|硕士研究生|硕士|博士研究生|博士|研究生)'
    r'(?:[（(][^）)\n]{1,10}[）)]|(?:211|985|双一流)?院校|生|学历|学位|学历学位|毕业)?\s*(?:及以上|以及以上|以上|或以上|或者以上|起)'
)
_EDU_PAIR_RE = re.compile(
    r'(?:全日制|统招|国家承认|国内外|普通高校|重点高校|高校|大学|(?:学历|教育水平|教育背景)(?:要求)?[：:\s]*)?'
    r'(?:(大专|专科)\s*[、/及或与]\s*(本科)|(本科)\s*[、/及或与]\s*(硕士(?:研究生)?)|(硕士(?:研究生)?)\s*[、/及或与]\s*(博士(?:研究生)?)|(本硕博)|(本硕)|(硕博))'
    r'(?:及以上|以及以上|以上|或以上|或者以上)?'
)
_EDU_EXACT_RE = re.compile(
    r'(?:(?:全日制|统招|普通高校|国家承认|国内外|第一学历(?:为)?)\s*(大专|专科|高职|本科|学士|硕士研究生|硕士|博士研究生|博士|研究生)(?:生|学历|学位|毕业|应届)?|'
    r'(大专|专科|高职|本科|学士|硕士研究生|硕士|博士研究生|博士|研究生)(?:生)?(?:学历|学位|毕业|应届)|'
    r'(?:学历|教育水平|教育背景)(?:要求)?[：:\s]*(大专|专科|高职|本科|学士|硕士研究生|硕士|博士研究生|博士|研究生|高中|中专))'
)
_EDU_RANK_MAP = {
    '高中': (0, '高中'),
    '中专': (0, '中专'),
    '大专': (1, '大专'),
    '专科': (1, '大专'),
    '高职': (1, '大专'),
    '本科': (2, '本科'),
    '学士': (2, '本科'),
    '硕士': (3, '硕士'),
    '硕士研究生': (3, '硕士'),
    '研究生': (3, '硕士'),
    '博士': (4, '博士'),
    '博士研究生': (4, '博士'),
}


def extract_education_from_requirements(text):
    """Conservatively infer a specific position's education threshold from its requirements text."""
    if not text or not re.search(r'学历|本科|硕士|博士|大专|专科|研究生|本硕|硕博', text):
        return ''
    # Prefer explicit requirement sections and header education lines to avoid company-intro or duty noise.
    sections = []
    for hm in _EDU_HEADER_LINE_RE.finditer(text):
        sections.append(hm.group(0).strip())
    for match in _EDU_REQ_HEADING_RE.finditer(text):
        tail = text[match.end():]
        end_m = _EDU_NEXT_SECTION_RE.search(tail)
        sections.append(tail[:end_m.start()] if end_m else tail)
    target_text = '\n'.join(sections) if sections else text
    if not sections:
        # Strip obvious company-intro and duty blocks when no requirement heading exists.
        cleaned_lines = []
        skip = False
        for line in target_text.splitlines():
            stripped = line.strip()
            if re.match(r'^(?:[一二三四五六七八九十\d]+[、.．]\s*)?[【\[]?(?:公司简介|企业简介|单位介绍|关于我们|岗位职责|工作职责|工作内容)[】\]]?[：:\s]*$', stripped):
                skip = True
                continue
            if re.match(r'^(?:[一二三四五六七八九十\d]+[、.．]\s*)?[【\[]?(?:任职要求|岗位要求|任职资格|应聘条件|资格条件|薪资|工作地点)[】\]]?[：:\s]*', stripped):
                skip = False
            if not skip and not re.match(r'^(?:岗位职责|工作职责|公司简介|单位介绍)[：:]', stripped):
                cleaned_lines.append(line)
        target_text = '\n'.join(cleaned_lines)

    candidates = []  # (min_rank, is_above, label)
    unlimited = False
    for sentence in re.split(r'[\n。；;！!]+', target_text):
        sent = sentence.strip()
        if not sent or not re.search(r'学历|本科|硕士|博士|大专|专科|研究生|本硕|硕博|高中|中专', sent):
            continue
        if _EDU_NOISE_SENTENCE_RE.search(sent):
            continue
        # Remove teaching/tutoring audience mentions and preference-only ("硕士优先") clauses.
        cleaned = _EDU_TEACHING_TARGET_RE.sub(' ', sent)
        cleaned = _EDU_PRIORITY_ONLY_RE.sub(' ', cleaned)
        if re.search(r'学历不限|不限学历|学历(?:要求)?[：:\s]*不限', cleaned):
            unlimited = True
            continue
        matched_spans = []
        for m in _EDU_PAIR_RE.finditer(cleaned):
            full = m.group(0)
            has_above = bool(re.search(r'及以上|以及以上|以上|或以上|或者以上', full))
            if m.group(1):
                candidates.append((1, has_above, '大专及以上' if has_above else '大专、本科'))
            elif m.group(3) or m.group(8):
                candidates.append((2, has_above, '本科及以上' if has_above else '本科、硕士'))
            elif m.group(5) or m.group(9):
                candidates.append((3, True, '硕士及以上'))
            elif m.group(7):
                candidates.append((2, True, '本科及以上'))
            matched_spans.append((m.start(), m.end()))
        for m in _EDU_ABOVE_RE.finditer(cleaned):
            rank, norm = _EDU_RANK_MAP[m.group(1)]
            label = '博士' if rank == 4 else f'{norm}及以上'
            candidates.append((rank, True, label))
            matched_spans.append((m.start(), m.end()))
        for m in _EDU_EXACT_RE.finditer(cleaned):
            if any(not (m.end() <= s or m.start() >= e) for s, e in matched_spans):
                continue
            token = m.group(1) or m.group(2) or m.group(3)
            if not token or token not in _EDU_RANK_MAP:
                continue
            # Avoid matching "非全日制硕士" or "本科生" in non-requirement phrases like "与本科生合作".
            start = max(0, m.start() - 3)
            if re.search(r'非|面向|协助|指导|带领|配合|服务', cleaned[start:m.start()]):
                continue
            rank, norm = _EDU_RANK_MAP[token]
            candidates.append((rank, False, norm))

    if candidates:
        min_rank = min(c[0] for c in candidates)
        max_rank = max(c[0] for c in candidates)
        any_above = any(c[1] for c in candidates)
        lowest = [c for c in candidates if c[0] == min_rank]
        # Prefer explicit "及以上" over bare single label at the same minimum rank.
        lowest.sort(key=lambda c: (not c[1], len(c[2])))
        best = lowest[0]
        if any_above and not best[1] and min_rank < 4:
            # e.g. "全日制本科及以上，特别优秀者可放宽至大专" -> "大专及以上" so bachelor/master applicants match too.
            norm_min = next((v[1] for v in _EDU_RANK_MAP.values() if v[0] == min_rank), '')
            if norm_min:
                return f'{norm_min}及以上'
        if not any_above and max_rank > min_rank:
            # Distinct non-above ranks such as "本科学历，有经验可放宽至大专" -> "大专、本科".
            rank_labels = {1: '大专', 2: '本科', 3: '硕士', 4: '博士'}
            if min_rank in rank_labels and max_rank in rank_labels:
                return '、'.join(rank_labels[r] for r in range(min_rank, max_rank + 1))
        return best[2]
    if unlimited:
        return '不限'
    if re.search(r'(?:^|\n)\s*招聘项目[：:\s]*博士(?:登陆|人才|专项|计划|校园)', text):
        return '博士'
    return ''


def extract_job_sectors(title, company, text, fields=None, structured=None, source=None, kind='招聘公告'):
    """Derive employer sector tags from employer identity and structured nature, never duty/benefit prose."""
    fields = fields or {}
    structured = structured or {}
    source = source or {}
    source_sectors = list(source.get('sectors') or [])

    nature_parts = []
    for key in ('单位性质', '企业性质', '机构性质', '所属行业', '单位行业', '单位类别'):
        val = fields.get(key)
        if isinstance(val, str) and val.strip():
            nature_parts.append(val.strip())
    for key in ('company_property', 'industry_category', 'enterpriseNature', 'industry', 'xzyjmc', 'hyyjmc', 'unitProperty', 'dwXz'):
        val = structured.get(key)
        if isinstance(val, str) and val.strip():
            nature_parts.append(val.strip())
    for m in re.finditer(r'(?:^|\n)\s*(?:单位性质|企业性质|机构性质|所属行业|单位行业|单位类别)\s*[：:]\s*([^\n。；;]{1,40})', text or ''):
        nature_parts.append(m.group(1).strip())
    nature_text = '\n'.join(nature_parts)

    comp = (company or '').strip()
    inst = (source.get('institution') or '').strip()
    raw_title_head = (title or '').splitlines()[0].strip()
    if ' · ' in raw_title_head:
        title_entity = raw_title_head.split(' · ', 1)[0].strip()
    elif kind == '具体岗位' and comp:
        title_entity = ''
    else:
        title_entity = raw_title_head
    if title_entity in {'招聘单位见原页面', '单位名称待核实'}:
        title_entity = ''

    employer_entity = ' '.join(filter(None, [comp, title_entity]))
    entity_text = ' '.join(filter(None, [comp, inst, title_entity]))
    is_explicit_bank_employer = (
        bool(re.search(r'银行|农信|农村信用社|农商行|村镇银行', employer_entity))
        and not re.search(r'保险|人寿|财险|产险|寿险|再保险', employer_entity)
    )
    is_explicit_insurer = (
        bool(re.search(r'保险|人寿|财险|产险|寿险|再保险|太保|人保', entity_text))
        and not re.search(r'银行|农信|信用社|农商行|村镇银行', employer_entity)
    )
    is_corp_entity = bool(re.search(r'有限公司|股份有限公司|有限责任公司|集团公司|合伙企业|事务所', employer_entity))

    intro_sentences = [
        seg.strip()
        for seg in re.split(r'[。！？；;\n]+', (text or '')[:1200])
        if seg.strip()
        and not re.search(
            r'参照|体检|标准|客户|服务对象|合作(?:伙伴|单位|客户|银行|机构)|对接|面向|涵盖|培训|公考|备考|辅导|考生',
            seg,
        )
    ]
    clean_intro = '\n'.join(intro_sentences)

    sectors = []
    if not is_explicit_insurer and (
        re.search(r'银行|农信|农村信用社|农商行|村镇银行', entity_text)
        or (not comp and re.search(r'(?:总行|分行|支行)(?=.*招聘)|柜员', raw_title_head))
        or re.search(r'商业银行|政策性银行|银行业', nature_text)
        or (source.get('adapter') == 'official_bank' and any('银行' in s for s in source_sectors))
    ):
        sectors.append('银行')

    if not is_explicit_bank_employer and (
        (re.search(r'保险|人寿|财险|产险|寿险|再保险', entity_text)
         and not re.search(r'社会保险|医疗保险事业|社保中心|养老保险经办', entity_text))
        or re.search(r'保险(?:业|公司|集团|机构)', nature_text)
        or ('保险' in source_sectors and not re.search(r'银行|农信|信用社|农商行|村镇银行', employer_entity))
    ):
        sectors.append('保险')

    is_professional_partnership = bool(re.search(r'(?:会计师|律师|税务师)事务所|特殊普通合伙|普通合伙', employer_entity))
    soe_haystack = re.sub(
        r'(?:央?国企|国有企业|中央企业|省属企业|市属企业)(?:审计|业务|客户|项目|咨询|顾问|服务|贷款|金融)',
        '',
        f'{entity_text}\n{nature_text}\n{raw_title_head}\n{clean_intro}',
    )
    if not is_professional_partnership and re.search(
        r'国有企业|国有独资|国有控股|央企|中央企业|省属企业|市属企业|省属国企|市属国企|国资控股|国有全资|国企',
        soe_haystack,
    ):
        sectors.append('国企')

    if not is_corp_entity and re.search(r'事业单位', f'{entity_text}\n{nature_text}\n{raw_title_head}\n{clean_intro}'):
        sectors.append('事业单位')

    if not is_corp_entity and re.search(r'(?<!参照)公务员|参公|选调生', f'{entity_text}\n{nature_text}\n{raw_title_head}'):
        sectors.append('公务员')

    return sectors or list(source_sectors or ['企业 / 其他'])


class SourceDetailExpired(ValueError):
    """The official detail endpoint explicitly declares this information expired."""


class SourceMaintenance(RuntimeError):
    """The official upstream platform explicitly displays a planned maintenance notice."""


_MAINTENANCE_TITLE_RE = re.compile(r'停机迁移|停机维护|系统停机|系统维护|系统升级维护|平台维护')
_MAINTENANCE_BODY_RE = re.compile(r'暂停服务|迁移至|敬请谅解|维护期间|停机迁移|停机维护')


def detect_planned_maintenance(html_text):
    """Return a concise maintenance summary only when an explicit notice page is shown."""
    if not html_text:
        return ''
    cleaned_html = re.sub(r'<(?:script|style)[^>]*>.*?</(?:script|style)>', ' ', html_text, flags=re.I | re.S)
    title_match = re.search(r'<title[^>]*>(.*?)</title>', cleaned_html, flags=re.I | re.S)
    title_text = re.sub(r'\s+', ' ', clean(title_match.group(1))) if title_match else ''
    body_text = re.sub(r'\s+', ' ', clean(re.sub(r'<[^>]+>', ' ', cleaned_html))).strip()
    if not (_MAINTENANCE_TITLE_RE.search(title_text) or (
        _MAINTENANCE_TITLE_RE.search(body_text[:200]) and _MAINTENANCE_BODY_RE.search(body_text[:400])
    )):
        return ''
    if not _MAINTENANCE_BODY_RE.search(body_text[:600]):
        return ''
    summary = re.sub(r'^(?:(?:停机\s*迁移|停机\s*维护|系统\s*维护)\s*公告\s*)+', '', body_text).strip()
    summary = re.sub(r'\s*联系邮箱[:：].*$', '', summary).strip()
    return (summary or title_text)[:120]


class EmptyAnnouncement(ValueError):
    """A recognizable source template with no announcement fields."""


class TalkWithoutRecruitment(ValueError):
    """The school lists a talk but provides no usable recruitment article."""


def parse_detail(html, item, source, *, fetched=False):
    root=Tree(html).root
    metas={n.attrs.get('name','').lower():n.attrs.get('content','') for n in root.find('meta')}
    structured=item.get('structured') or {}
    fields={}
    if item.get('sdu_detail'):
        body = root
        title = item['title']
        company = item.get('company', '')
        published = item.get('published_at')
        page_text = ''
        fields['工作地点'] = structured.get('workCity')
        fields['职位投递网址链接'] = item.get('application_url')
    elif source.get('adapter') == 'sdu_talks':
        article, company = sdu_recruitment_body(html)
        body = Tree(article).root
        title = item['title']
        published = None  # 举办日期 is not the publication date.
        page_text = ''
    elif source.get('channel') == 'talks':
        page_text = clean(root.text())
        inline_calendar = item.get('inline_talk_content') and extract_talk_event(
            dict(item, id=item_id(item), source_id=source['id'], source_url=item.get('url', ''))
        )
        if not inline_calendar and not re.search(r'宣讲时间|宣讲类别|宣讲学校', page_text):
            raise ValueError('talk detail missing event information')
        # Select the recruitment article, excluding school navigation, event
        # location and gated contacts. Retain its tables and QR images.
        candidates = [n for n in root.find() if n.tag in {'div', 'article', 'section'}
                      and re.search(r'招聘对象|招聘岗位|岗位及专业|招聘简章|招聘需求', n.text())
                      and re.search(r'工作地点|简历投递|投递简历|投递方式|投递邮箱|招聘流程|网申|应聘方式|应聘流程', n.text())]
        if not candidates:
            raise TalkWithoutRecruitment('talk detail missing recruitment content')
        body = root if inline_calendar else min(candidates, key=lambda n: len(n.text()))
        title = item['title']
        match = re.search(r'单位名称\s*[：:]\s*([^\n]+)', page_text)
        company = re.split(r'联系人\s*[：:]|单位地址\s*[：:]', match[1])[0].strip() if match else ''
        if not company:
            for key in ('companyName', 'enterpriseName'):
                value = structured.get(key)
                if isinstance(value, str) and value.strip():
                    company = value.strip()
                    break
        published_match = re.search(r'发布日期\s*[：:]\s*(20\d{2}-\d{2}-\d{2})', page_text)
        published = published_match[1] if published_match else None
    elif source.get('adapter')=='wondercv':
        titles=root.find(cls='hero-title')
        if not titles: raise ValueError('public recruitment title missing')
        title=clean(titles[0].text())
        for node in root.find(cls='side-stat'):
            labels=node.find('span'); values=node.find('strong')
            if labels and values: fields[clean(labels[0].text())]=clean(values[0].text())
        company=fields.get('所属企业','')
        published=item.get('published_at')
        # Retain public factual metadata only; never copy editorial guides or reveal gated contacts.
        facts=''.join('<p>'+html_lib.escape(k+'：'+v)+'</p>' for k,v in fields.items())
        jobs=root.find(id='jobs')
        if jobs:
            facts+=''.join('<p>岗位：'+html_lib.escape(clean(n.text()))+'</p>' for n in jobs[0].find('strong'))
        facts+='<p>此条为第三方公开招聘线索，工作地和资格尚未通过企业原公告交叉核验。请打开来源核对投递方式。</p>'
        body=Tree('<div>'+facts+'</div>').root
    elif source['id']=='nankai':
        contents=root.find(cls='zpnr')
        if not contents:
            notice = BeautifulSoup(html, 'html.parser')
            if notice.title and notice.title.get_text(strip=True) == '跳转提示' and re.search(r'操作失败[！!]?\s*该信息已过期[！!]?', notice.get_text(' ', strip=True)):
                raise SourceDetailExpired('南开官方明确提示该信息已过期')
            raise ValueError('announcement body missing')
        body=contents[0]
        titles=root.find(cls='title1')
        companies=root.find(cls='company')
        title=clean(titles[0].text()) if titles else item['title']
        company=clean(companies[0].text()) if companies else ''
        if '代发' in company: company=''
        for node in root.find(cls='zpxx'):
            parts=clean(node.text()).split('：',1)
            if len(parts)==2:
                fields[parts[0]]=parts[1].strip()
        dates=root.find(cls='date')
        date_match=re.search(r'发布时间：(20\d{2}-\d{2}-\d{2})',dates[0].text()) if dates else None
        published=date_match[1] if date_match else item.get('published_at')
    elif source['id']=='sdu':
        contents=root.find(cls='bd_one')
        if not contents: raise ValueError('announcement body missing')
        body=contents[0]
        titles=root.find(cls='ggName')
        if (titles and not clean(titles[0].text()) and body.find(id='zpxxtab')
                and body.find(id='tdnr') and not any(clean(n.text()) or n.find('img') or n.find('a')
                                                    for n in body.find(id='tdnr'))):
            raise EmptyAnnouncement('山东大学返回空白招聘模板')
        title=clean(titles[0].text()) if titles else item['title']
        company=''
        dates=root.find(cls='ggTime')
        match=re.search(r'20\d{2}-\d{2}-\d{2}',dates[0].text()) if dates else None
        published=match[0] if match else item.get('published_at')
    elif source.get('adapter')=='upc':
        contents=root.find(cls='ck-content') or root.find(id='zoom')
        body=contents[0] if contents else root
        title=item['title']
        company=structured.get('dwmc') or item.get('company') or ''
        published=item.get('published_at')
    elif source.get('adapter')=='jinan_cms':
        contents=(root.find(id='zoom') or root.find(cls='TRS_Editor') or
                  root.find(id='vsb_content') or root.find(cls='news_content') or
                  root.find(cls='article') or root.find(cls='content') or root.find('body'))
        body=contents[0] if contents else root
        title=metas.get('articletitle') or item['title']
        company=item.get('company') or ''
        published=(metas.get('pubdate') or item.get('published_at') or '')[:10] or None
    elif source.get('adapter')=='qdhrss':
        contents=root.find(cls='wencon') or root.find(cls='article') or root.find(id='zoom')
        body=contents[0] if contents else root
        title=metas.get('articletitle') or item['title']
        company='青岛市人社局'
        published=(metas.get('pubdate') or item.get('published_at') or '')[:10] or None
    elif source.get('adapter')=='sdei_news':
        contents=root.find(cls='x1_tit2') or root.find(cls='sub_x')
        body=contents[0] if contents else root
        titles=root.find(cls='xl_tit')
        dates=root.find(cls='time')
        title=clean(titles[0].text()) if titles else item['title']
        company=''
        published=clean(dates[0].text())[:10] if dates else item.get('published_at')
    elif source.get('adapter')=='official_bank':
        contents=(root.find(id='Zoom2') or root.find(cls='detailContent') or root.find(cls='today-news-con')
                  or root.find(cls='news-content') or root.find(cls='e_richText-7')
                  or root.find(cls='trs_editor_view') or root.find(cls='view') or root.find(cls='psbc_contentbox')
                  or root.find(cls='tckMain') or root.find(cls='datail_con')
                  or root.find(cls='article_con') or root.find(cls='rt-cont') or root.find(cls='show_text'))
        body=contents[0] if contents else root
        title=metas.get('articletitle') or item['title']
        company=source.get('institution','')
        published=(metas.get('pubdate') or item.get('published_at') or '')[:10] or None
    else:
        contents=root.find(id='zoom')
        if not contents:
            raise ValueError('announcement body missing')
        body=contents[0]
        title=metas.get('articletitle') or item['title']
        company=structured.get('companyname') or structured.get('companyName') or structured.get('enterpriseName') or ''
        if source.get('adapter') == 'sdei' and source.get('channel') == 'positions':
            company = sdei_position_company(structured)
        published=(metas.get('pubdate') or item.get('published_at') or '')[:10] or None
    text=clean(body.text())
    if (fetched and not text and body.attrs.get('id') == 'zoom'
            and not any(body.find(tag) for tag in ('img', 'a', 'iframe', 'script', 'object', 'video'))):
        raise EmptyAnnouncement('原公告的正文区域为空')
    if len(text)<30:
        text=(text+'\n公告文字较少或以图片展示，请打开原公告查看完整岗位与报名要求。').strip()
    combined=title+'\n'+text
    types=[]
    if source.get('adapter')=='wondercv' or re.search(r'校园招聘|校招|春招|秋招|春季校园|秋季校园|应届.*招聘|高校毕业生.*招聘|20\d{2}[届屆].*(?:招聘|春招|秋招|提前批|管培生)|(?<!\d)2\d[届屆](?:春招|秋招|招聘)',combined): types.append('校招')
    if re.search(r'社会招聘|社招|社会公开招聘|公开招聘(?:公告|人员|工作人员)|事业单位招聘',combined): types.append('社招')
    if source.get('default_type') and source['default_type'] not in types:
        types.append(source['default_type'])
    years=extract_graduation_years(combined)
    if source.get('adapter')=='offerjack':
        batch=structured.get('recruitmentBatch') or ''
        if re.search('社招|社会',batch): types=['社招']
        elif re.search('秋招|春招|校招|提前批',batch): types=['校招']
        # A list such as 2026/2027届 explicitly names both eligible cohorts.
        structured_years=[y for y in re.findall(r'20\d{2}',structured.get('graduationYear') or '') if VALID_GRADUATION_YEAR_MIN <= int(y) <= VALID_GRADUATION_YEAR_MAX]
        years=sorted(set(years+structured_years))
    job_kind = item.get('kind', '招聘公告')
    sectors = extract_job_sectors(title, company, text, fields=fields, structured=structured, source=source, kind=job_kind)
    # City evidence comes from job-location fields/sections/tables, never a headquarters paragraph.
    location_evidence=[]
    if fields.get('工作地域'): location_evidence.append(fields['工作地域'])
    if fields.get('工作地点'): location_evidence.append('工作地点：'+fields['工作地点'])
    if fields.get('用人单位所在地'): location_evidence.append('用人单位所在地：'+fields['用人单位所在地'])
    location_evidence = extract_locations_from_text(location_evidence, text, title, company)
    for table in body.find('table'):
        rows=table.find('tr')
        if rows and re.search('工作地点|工作城市|招聘地点',rows[0].text()):
            headers=rows[0].find('td') or rows[0].find('th')
            indexes=[i for i,c in enumerate(headers) if re.search('工作地点|工作城市|招聘地点',c.text())]
            for row in rows[1:]:
                cells=row.find('td')
                for i in indexes:
                    if i<len(cells): location_evidence.append(clean(cells[i].text()))
    location_evidence = filter_institution_locations(location_evidence)
    cities=work_cities(location_evidence)
    # Province platform supplies a standard administrative code even for district-only labels.
    code=str(structured.get('workplace2') or '')
    if len(code)==6 and code in CODE_CITY:
        city=CODE_CITY[code]
        if city not in cities: cities.append(city)
        location_evidence.append(f"岗位工作地行政区划代码 {code}，归属{city}（来源结构化字段）")
    possible=[city for city in cities_in_text(combined) if city not in cities]
    location_status=domestic_status(location_evidence,cities)
    expires,expires_text,precision=deadline(text)
    application_url=None
    if fields.get('职位投递网址链接'):
        m=re.search(r'https?://[^\s<>，。；）]+',fields['职位投递网址链接'])
        if m: application_url=safe_url(m[0],item['url'],True)
    if source.get('adapter')=='offerjack' and structured.get('deliveryAddress'):
        address=structured.get('deliveryAddress')
        delivery=job_links.destination(address)
        if delivery and delivery!=item['url']: application_url=delivery
    if source.get('adapter')=='upc':
        if structured.get('dwwz'):
            raw_dwwz = clean(str(structured['dwwz']))
            if not re.match(r'^https?://', raw_dwwz, re.I):
                raw_dwwz = (
                    'https://' + raw_dwwz
                    if re.fullmatch(r'(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s<>，。；）]*)?', raw_dwwz, re.I)
                    else ''
                )
            website = safe_url(raw_dwwz, item['url'], True) if raw_dwwz else None
            if (website and website != item['url']
                    and (urllib.parse.urlsplit(website).hostname or '').lower() != 'career.upc.edu.cn'
                    and re.search(r'job|career|campus|apply|hr|zhaopin|hire|recruit|zp', website, re.I)):
                application_url = website
        elif item.get('application_url'):
            application_url=item['application_url']
    if source.get('adapter') in _ACTIVE_LISTING_ADAPTERS and item.get('application_url'):
        application_url=safe_url(item['application_url'],item['url'],True)
    links=[]
    attachments=[]
    for node in body.find('img'):
        url=safe_url(node.attrs.get('src',''),item['url'])
        if url and node.attrs.get('src'):
            attachments.append({'title':'招聘图片（文字未自动识别）','url':url})
    for a in body.find('a'):
        url=safe_url(a.attrs.get('href',''),item['url'],True)
        if not url: continue
        name=clean(a.text()) or '查看链接'
        if _APPLICATION_FILE_RE.search(urllib.parse.urlsplit(url).path) or re.search('附件|岗位表|报名表',name):
            attachments.append({'title':name[:100],'url':url})
        else: links.append({'title':name[:100],'url':url})
    if not application_url:
        # Unlabelled sentences are a fallback only when all routes agree.
        candidates = set()
        for line in text.splitlines():
            if not re.search(r'报名|应聘|网申|投递|招聘网站|招聘网', line, re.I):
                continue
            for raw_url in re.findall(r'https?://[^\s<>，。；（）」)"“”】]+', line, re.I):
                candidate = _text_application_url(raw_url, item['url'])
                if candidate:
                    candidates.add(candidate)
        if len(candidates) == 1:
            application_url = candidates.pop()
    emails=[]
    if source['id'] == 'sdu':
        emails = sdu_submission_emails(text)
    for line in text.splitlines():
        if re.search('报名|投递|简历|应聘',line):
            emails.extend(re.findall(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}',line))
    emails=list(dict.fromkeys(emails))
    directions=[label for label,pattern in [('财务 / 经济',r'财务|会计|审计|经济|金融|财会'),('管理 / 职能',r'管理|行政|人力|人事|运营|采购|职能|管培'),('技术 / 研发',r'研发|工程师|技术|算法|软件'),('市场 / 销售',r'市场|销售|营销|客户经理')] if re.search(pattern,combined)]
    secondary=source.get('adapter') in {'wondercv','offerjack'}
    positions=extract_all_positions(
        body_html_or_soup=html,
        text=text,
        attachments=attachments,
        fetch_attachment_fn=fetch_bytes,
    )
    raw_edu = fields.get('学历要求') or structured.get('degreereq') or structured.get('graduationYear') or structured.get('Degree') or structured.get('education_required_label') or ''
    cleaned_edu = re.sub(r'(?:20)?\d{2}\s*届(?:[\s,/、，|-]*(?:20)?\d{2}\s*届)*', '', str(raw_edu))
    cleaned_edu = re.sub(r'\s+', ' ', cleaned_edu)
    cleaned_edu = re.sub(r'^[\s,/、，|-]+|[\s,/、，|-]+$', '', cleaned_edu).strip()
    if not cleaned_edu and item.get('kind') == '具体岗位':
        cleaned_edu = extract_education_from_requirements(text)
    cleaned_edu = cleaned_edu or '未明确 / 见原公告'
    raw_job=refine_facts({'id': item.get('target_id') or hashlib.sha256(item.get('identity',item['url']).encode()).hexdigest()[:20],
            'identity': item.get('identity', item['url']),
            'title':title,'company':company,
            'source_id':source['id'],'source_name':source['name'],'source_url':item['url'],
            'published_at':published,'date_label':'更新' if source.get('adapter')=='offerjack' else '收录' if secondary else '发布',
            'provenance':'第三方线索' if secondary else '公开原始来源',
            'kind':item.get('kind','招聘公告'),'types':types,'graduation_years':years,
            'sectors':sectors,'directions':directions,'cities':cities,'possible_cities':possible,
            'location_evidence':location_evidence[:12],'province_possible':'山东' in combined,
            'domestic_status':location_status,
            'education':cleaned_edu,
            'deadline':expires,'deadline_evidence':expires_text,'deadline_precision':precision,
            'application_url':application_url,'emails':emails,'attachments':attachments,'links':links[:20],
            'qr_attachment':bool(re.search(r'扫码|二维码',text)),
            'excerpt':text[:300],'body':text[:18000], 'classification_note':'标签根据公告文字整理；具体岗位资格请核对原文。'}, fresh_detail=True)
    raw_job['sectors'] = extract_job_sectors(
        raw_job['title'],
        raw_job.get('company', ''),
        text,
        fields=fields,
        structured=structured,
        source=source,
        kind=raw_job.get('kind', '招聘公告'),
    )
    raw_majors_text = fields.get('专业要求') or structured.get('specialty') or ''
    if raw_majors_text:
        parsed_majors = split_majors(str(raw_majors_text))
        if parsed_majors:
            raw_job['majors'] = sorted(set((raw_job.get('majors') or []) + parsed_majors))
    if source.get('channel') == 'talks':
        raw_job['detail_verification'] = 'verified'
        raw_job['classification_note'] = '宣讲会中的招聘简章；工作地点按招聘正文提取，宣讲结束不代表网申截止。'
        # Append event metadata only after extracting recruitment facts. Venue
        # and event dates must never seed work-city or deadline inference.
        event_lines = []
        for label, pattern in (
            ('宣讲类别', r'宣讲类别\s*[：:]\s*([^\n]+)'),
            ('宣讲时间', r'宣讲时间\s*[：:]\s*([^\n]+)'),
            ('宣讲学校', r'宣讲学校\s*[：:]\s*([^\n]+)'),
            ('举办地点', r'举办地点\s*[：:]\s*([^\n]+)'),
        ):
            event_match = re.search(pattern, page_text)
            if event_match:
                value = re.split(r'宣讲时间\s*[：:]|宣讲学校\s*[：:]|举办地点\s*[：:]|宣讲类别\s*[：:]', event_match[1])[0].strip()
                event_lines.append(f'{label}：{value}')
        if event_lines:
            raw_job['body'] += '\n\n宣讲活动信息：\n' + '\n'.join(event_lines)
        raw_job['talk_event'] = extract_talk_event(dict(raw_job, structured=structured))
    if source.get('adapter') == 'offerjack':
        raw_job['structured'] = structured
        job_links.clean_job_links(raw_job)
    raw_job.update(employer_identity(raw_job))
    return enrich_job_with_positions(raw_job, positions)


def sdu_submission_emails(text):
    return re.findall(r'简历投递邮箱[：:\s]*([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})', text)


def compute_lifecycle_stage(job, now_str):
    if job.get('listing_status') == 'withdrawn':
        return 'expired'
    if job.get('listing_status') == 'unconfirmed':
        return 'unconfirmed'
    deadline = job.get('deadline')
    today = (now_str or '')[:10]
    if deadline and today and deadline < today:
        return 'expired'
    title = job.get('title', '')
    text = job.get('body', '') or job.get('excerpt', '')
    combined = title + '\n' + text[:1000]
    if re.search(r'笔试名单|面试名单|笔试安排|面试通知|资格复审|拟录用|录取公示', combined):
        return 'selection'
    recent = job.get('recent_change') or {}
    if recent.get('type') == 'deadline_extended' or re.search(r'延长|延期|推迟', title):
        return 'extended'
    if re.search(r'补录|补招|追加|第[二两三]批|续聘', title):
        return 'supplemental'
    if deadline and today:
        try:
            d1 = dt.date.fromisoformat(today)
            d2 = dt.date.fromisoformat(deadline[:10])
            if 0 <= (d2 - d1).days <= 3:
                return 'expiring_soon'
        except Exception:
            pass
    return 'accepting'


def detect_job_events(job, old, now, changed):
    """Detect changes between previous and incoming versions of a job."""
    today = (now or '')[:10]
    pub_date = (job.get('published_at') or today)[:10]

    timeline = list(old.get('timeline') or []) if old else []
    recent_change = old.get('recent_change') if old else None

    # Base initial publication event
    if not timeline:
        timeline.append({
            'date': pub_date,
            'timestamp': job.get('published_at') or now,
            'type': 'published',
            'title': '首次发布',
            'detail': f'来源于 {job.get("source_name", "招聘信息渠道")}',
            'source': job.get('source_name', ''),
        })

    title = job.get('title', '')
    text = job.get('body', '') or job.get('excerpt', '')

    if not old:
        # First seen - check if announcement itself announces an extension, supplemental or selection
        if re.search(r'延长|延期|推迟', title) or re.search(r'经研究.*?延长|报名时间延长至|截止时间延长至', text):
            dl = job.get('deadline')
            detail = f'报名截止时间延期至 {dl}' if dl else '报名截止时间已延期（见原公告）'
            recent_change = {'type': 'deadline_extended', 'label': '截止延期', 'date': pub_date, 'detail': detail}
            timeline.append({
                'date': pub_date,
                'timestamp': job.get('published_at') or now,
                'type': 'deadline_extended',
                'title': '截止延期',
                'detail': detail,
            })
        elif re.search(r'补录|补招|追加|第[二两三]批|续聘', title):
            detail = '启动补录 / 追加招聘批次'
            recent_change = {'type': 'supplemental', 'label': '补录招募', 'date': pub_date, 'detail': detail}
            timeline.append({
                'date': pub_date,
                'timestamp': job.get('published_at') or now,
                'type': 'supplemental',
                'title': '补录招募启动',
                'detail': detail,
            })
        elif re.search(r'笔试|面试|初试|复试|录用名单|拟录用|体检通知|公示', title):
            detail = '发布考核选拔或录用进展通知'
            recent_change = {'type': 'selection_stage', 'label': '考核进展', 'date': pub_date, 'detail': detail}
            timeline.append({
                'date': pub_date,
                'timestamp': job.get('published_at') or now,
                'type': 'selection_stage',
                'title': '考核选拔进展',
                'detail': detail,
            })

        if job.get('position_count'):
            timeline.append({
                'date': pub_date,
                'timestamp': job.get('published_at') or now,
                'type': 'positions_updated',
                'title': '岗位表就绪',
                'detail': f'包含 {job.get("position_count")} 个具体招聘岗位与专业要求',
            })
    elif changed:
        event_type = None
        event_title = None
        diff_snippets = []

        was_pending_stub = (not old.get('body')) or str(old.get('classification_note') or '').startswith('仅核实')

        # 1. Deadline change (ignore BYSJY rolling +365d horizon shifts)
        old_dl = old.get('deadline') or ''
        new_dl = job.get('deadline') or ''
        is_rolling_dl = False
        if old_dl and new_dl and new_dl > old_dl:
            try:
                cd_d = dt.date.fromisoformat(today[:10])
                nd_d = dt.date.fromisoformat(str(new_dl)[:10])
                od_d = dt.date.fromisoformat(str(old_dl)[:10])
                if (nd_d - cd_d).days >= 330 and (od_d - cd_d).days >= 300 and (nd_d - od_d).days <= 14:
                    is_rolling_dl = True
            except Exception:
                pass
        if old_dl and new_dl and new_dl > old_dl and not is_rolling_dl:
            diff_snippets.append(f'报名截止时间延长至 {new_dl}（原截止时间：{old_dl}）')
            event_type = 'deadline_extended'
            event_title = '截止延期'
        elif not old_dl and new_dl:
            diff_snippets.append(f'明确报名截止时间为 {new_dl}')
            event_type = 'deadline_extended'
            event_title = '明确截止时间'
        elif old_dl and new_dl and new_dl < old_dl:
            diff_snippets.append(f'报名截止时间调整为 {new_dl}（原截止时间：{old_dl}）')
            event_type = 'deadline_extended'
            event_title = '截止调整'

        # 2. Supplemental
        old_supp = bool(re.search(r'补录|补招|追加|第[二两三]批|续聘', old.get('title', '')))
        new_supp = bool(re.search(r'补录|补招|追加|第[二两三]批|续聘', job.get('title', '')))
        if new_supp and not old_supp:
            diff_snippets.append('招聘变更为补录 / 追加招聘批次')
            if not event_type:
                event_type = 'supplemental'
                event_title = '补录招募'

        # 3. Selection stage
        old_sel = bool(re.search(r'笔试|面试|初试|复试|录用名单|拟录用|公示', old.get('title', '')))
        new_sel = bool(re.search(r'笔试|面试|初试|复试|录用名单|拟录用|公示', job.get('title', '')))
        if new_sel and not old_sel:
            diff_snippets.append('发布笔试/面试或录用公示通知')
            if not event_type:
                event_type = 'selection_stage'
                event_title = '考核进展'

        # 4. Position & Major updates
        old_pc = old.get('position_count') or 0
        new_pc = job.get('position_count') or 0
        old_majors = set(old.get('majors') or [])
        new_majors = set(job.get('majors') or [])
        if new_pc != old_pc or (new_majors - old_majors):
            added = list(new_majors - old_majors)[:3]
            major_text = f"，新增专业：{'、'.join(added)}" if added else ''
            if was_pending_stub and old_pc == 0 and new_pc > 0:
                diff_snippets.append(f'首次提取 {new_pc} 个职位{major_text}')
                if not event_type:
                    event_type = 'positions_updated'
                    event_title = '岗位表就绪'
            elif new_pc < old_pc:
                diff_snippets.append(f'岗位数量缩减为 {new_pc} 个职位（原 {old_pc} 个）')
                if not event_type:
                    event_type = 'positions_updated'
                    event_title = '岗位缩减'
            elif new_pc > old_pc > 0:
                diff_snippets.append(f'岗位数量增加至 {new_pc} 个职位（原 {old_pc} 个）{major_text}')
                if not event_type:
                    event_type = 'positions_updated'
                    event_title = '岗位增加'
            else:
                diff_snippets.append(f'岗位需求变动为 {new_pc} 个职位{major_text}')
                if not event_type:
                    event_type = 'positions_updated'
                    event_title = '岗位表更新'

        # 5. Work location / Cities change
        old_cities = set(old.get('cities') or [])
        new_cities = set(job.get('cities') or [])
        if old_cities != new_cities:
            added_cities = sorted(list(new_cities - old_cities))
            removed_cities = sorted(list(old_cities - new_cities))
            if was_pending_stub and added_cities:
                diff_snippets.append(f'首次补全工作地点「{"、".join(sorted(new_cities))}」')
                if not event_type:
                    event_type = 'content_updated'
                    event_title = '地点补全'
            else:
                if added_cities and not removed_cities:
                    diff_snippets.append(f'工作地点新增「{"、".join(added_cities)}」')
                elif added_cities and removed_cities:
                    diff_snippets.append(f'工作地点调整为「{"、".join(sorted(new_cities))}」（新增{"、".join(added_cities)}）')
                elif removed_cities and new_cities:
                    diff_snippets.append(f'工作地点调整为「{"、".join(sorted(new_cities))}」')
                if not event_type:
                    event_type = 'content_updated'
                    event_title = '地点调整'

        # 6. Application URL update
        old_app = (old.get('application_url') or '').strip()
        new_app = (job.get('application_url') or '').strip()
        norm_zhiye_app = lambda u: re.sub(r'(/(?:campus|social)/detail\?jobAdId=)[0-9a-fA-F-]+$', r'\1', u)
        if new_app != old_app and norm_zhiye_app(new_app) != norm_zhiye_app(old_app):
            if new_app and not old_app:
                diff_snippets.append('新增网申投递入口')
            elif new_app and old_app:
                diff_snippets.append('网申投递入口已更新为最新链接')
            else:
                diff_snippets.append('网申投递方式调整')
            if not event_type:
                event_type = 'content_updated'
                event_title = '入口更新'

        # 7. Attachments change
        old_atts = [(a.get('title') or '').strip() for a in old.get('attachments') or [] if isinstance(a, dict) and a.get('title')]
        new_atts = [(a.get('title') or '').strip() for a in job.get('attachments') or [] if isinstance(a, dict) and a.get('title')]
        added_atts = [t for t in new_atts if t not in old_atts]
        if added_atts:
            sample_att = added_atts[0]
            if len(sample_att) > 20: sample_att = sample_att[:19] + '…'
            att_text = f'新增/更新附件「{sample_att}」' + (f' 等 {len(added_atts)} 个文件' if len(added_atts) > 1 else '')
            diff_snippets.append(att_text)
            if not event_type:
                event_type = 'content_updated'
                event_title = '附件变动'

        # 8. Education requirement change
        old_edu = (old.get('education') or '').strip()
        new_edu = (job.get('education') or '').strip()
        if old_edu and new_edu and old_edu != new_edu:
            diff_snippets.append(f'学历要求调整为「{new_edu}」（原要求：{old_edu}）')
            if not event_type:
                event_type = 'content_updated'
                event_title = '资格调整'

        # 9. Substantive text changes in announcement body / excerpt
        if not diff_snippets and not is_rolling_dl:
            old_text = re.sub(r'<[^>]+>', ' ', old.get('body') or old.get('excerpt') or '')
            new_text = re.sub(r'<[^>]+>', ' ', job.get('body') or job.get('excerpt') or '')
            old_lines = set(line.strip() for line in old_text.splitlines() if len(line.strip()) >= 5)
            new_lines = [line.strip() for line in new_text.splitlines() if len(line.strip()) >= 5]
            added_lines = [line for line in new_lines if line not in old_lines]
            if added_lines:
                added_sample = ' '.join(added_lines)
                if re.search(r'待遇|薪资|津贴|年薪|月薪|福利', added_sample):
                    diff_snippets.append('公告正文补充薪酬福利与待遇说明')
                elif re.search(r'投递|邮箱|简历|报名|入口|方式|流程', added_sample):
                    diff_snippets.append('公告正文补充简历投递与报名流程说明')
                elif re.search(r'专业|学科|学历|要求|条件|资格|生源', added_sample):
                    diff_snippets.append('公告正文微调应聘条件与资格要求')
                else:
                    sample = added_lines[0]
                    if len(sample) > 24: sample = sample[:23] + '…'
                    diff_snippets.append(f'正文变动：补充「{sample}」')
            else:
                diff_snippets.append('招聘公告正文说明已同步最新修订')
            if not event_type:
                event_type = 'content_updated'
                event_title = '内容更新'

        if diff_snippets:
            final_detail = '；'.join(diff_snippets[:2])
            detected_event = {
            'date': today,
            'timestamp': now,
            'type': event_type or 'content_updated',
            'title': event_title or '信息更新',
            'detail': final_detail,
        }
            recent_change = {
                'type': event_type or 'content_updated',
                'label': event_title or '信息更新',
                'date': today,
                'detail': final_detail,
            }
            timeline.append(detected_event)

    # Deduplicate timeline events by (date, type, title)
    seen_keys = set()
    deduped_timeline = []
    for evt in timeline:
        key = (evt.get('date'), evt.get('type'), evt.get('title'))
        if key not in seen_keys:
            seen_keys.add(key)
            deduped_timeline.append(evt)

    deduped_timeline.sort(key=lambda e: e.get('date') or '')
    return deduped_timeline, recent_change


def inline_announcement_fingerprint(item, source):
    """Cache complete SDEI recruitment articles and structured Zhiye/Haier inline listings.

    Bump the version when announcement parsing rules change. The normal
    refresh window still forces periodic attachment and parser revalidation.
    """
    adapter = source.get('adapter')
    if not item.get('inline_html'):
        return None
    structured = item.get('structured') or {}
    if adapter == 'sdei':
        eligible = source.get('channel') == 'announcements' or (
            source.get('channel') == 'talks' and item.get('inline_talk_content'))
        if not eligible:
            return None
        facts = {'version': 1, 'source': source['id'], 'url': item['url'],
                 'title': item.get('title'), 'published_at': item.get('published_at'),
                 'html': item['inline_html'],
                 'fields': {key: structured.get(key) for key in (
                     'companyname', 'companyName', 'enterpriseName', 'degreereq',
                     'graduationYear', 'Degree', 'education_required_label')}}
        return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

    if adapter in (_ACTIVE_LISTING_ADAPTERS - {'hotjob_jobs'}):
        # Explicitly exclude volatile timestamp/counter fields (PostDate, ChangeDate,
        # update_time, hr_view_time, viewcs) and published_at so daily upstream
        # bumps without content changes reuse cached parses.
        stable_keys = (
            'companyname', 'companyName', 'enterpriseName', 'Org',
            'ClassificationOne', 'ClassificationTwo', 'Category', 'Kind', 'Station',
            'xwinfo', 'xwinfo_other', 'bu_name', 'pt_name', 'xw_name', 'department', 'func_desc', 'fun_name',
            'JobAdName', 'job_name', 'jobname', 'name',
            'EndTime', 'EndDate', 'ExpireDate', 'endtime', 'endTime', 'end_time', 'expire_time', 'deadline',
            'Degree', 'degreereq', 'education_required_label', 'education', 'graduationYear',
            'YearsOfWorking', 'work_experience_label', 'HeadCount',
            'Salary', 'salary_label', 'salary',
            'LocNames', 'DetailAddress', 'location', 'addr', 'city', 'workplace', 'areaString',
            'Duty', 'duty', 'Require', 'require', 'requirement', 'requirements',
            'job_desc', 'job_require', 'job_duty', 'jobdescribe', 'workexp',
            'majors', 'Majors', 'major', 'major_name', 'specialty',
        )
        item_overrides = {
            key: item.get(key)
            for key in ('deadline', 'education', 'department', 'duty', 'requirement', 'majors')
            if item.get(key) is not None
        }
        facts = {
            'version': 2,
            'source': source['id'],
            'url': item.get('url'),
            'application_url': item.get('application_url'),
            'title': item.get('title'),
            'company': item.get('company'),
            'html': item['inline_html'],
            'fields': {key: structured.get(key) for key in stable_keys},
            **({'item_fields': item_overrides} if item_overrides else {}),
        }
        return hashlib.sha256(json.dumps(facts, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()

    return None


def compute_job_fingerprint(job):
    """Compute content-based fingerprint ignoring volatile metadata, timestamps, and unstructured raw payloads."""
    core = {
        'title': (job.get('title') or '').strip(),
        'company': (job.get('company') or '').strip(),
        'cities': sorted(job.get('cities') or []),
        'deadline': job.get('deadline'),
        'education': (job.get('education') or '').strip(),
        'types': sorted(job.get('types') or []),
        'graduation_years': sorted(job.get('graduation_years') or []),
        'application_url': (job.get('application_url') or '').strip(),
        'emails': sorted(job.get('emails') or []),
        'attachments': sorted([
            ((a.get('title') or '').strip(), (a.get('url') or '').strip())
            for a in (job.get('attachments') or []) if isinstance(a, dict)
        ]),
        'positions': sorted([
            ((p.get('position_name') or p.get('name') or '').strip(), (p.get('city') or '').strip(), (p.get('education') or '').strip(),
             ','.join(sorted(p.get('majors') or [])))
            for p in (job.get('positions') or []) if isinstance(p, dict)
        ]),
        'body_text': re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', job.get('body') or job.get('excerpt') or '')).strip(),
    }
    if job.get('source_id', '').endswith('-talks'):
        event = extract_talk_event(job)
        core['talk_event'] = {k: v for k, v in event.items() if k not in {'city', 'city_resolution'}} if event else None
    return hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def repair_sdu_urls(jobs):
    """Repair transport URLs, preserving every historical ID and its identity."""
    repaired = {}
    for identifier, original in jobs.items():
        job = dict(original)
        if job.get('source_id') == 'sdu':
            old_url = job.get('source_url', '')
            if 'jobcareer.sdu.edu.cn/eweb/jygl/index.somodcode=' in old_url:
                job.setdefault('identity', old_url)
                job['source_url'] = old_url.replace('index.somodcode=', 'index.so?modcode=', 1)
            app_url = job.get('application_url') or ''
            if 'jobcareer.sdu.edu.cn/eweb/jygl/index.somodcode=' in app_url:
                job['application_url'] = app_url.replace('index.somodcode=', 'index.so?modcode=', 1)
        structured_uuid = str((job.get('structured') or {}).get('Id') or '').strip()
        if re.fullmatch(r'[0-9a-fA-F-]{36}', structured_uuid):
            url_repaired = False
            for url_field in ('source_url', 'application_url'):
                url_value = str(job.get(url_field) or '')
                if re.search(r'/(?:campus|social)/detail\?jobAdId=\d+$', url_value):
                    if url_field == 'source_url':
                        job.setdefault('identity', url_value)
                    job[url_field] = re.sub(r'jobAdId=\d+$', f'jobAdId={structured_uuid}', url_value)
                    url_repaired = True
            if url_repaired and job.get('content_fingerprint'):
                job['content_fingerprint'] = compute_job_fingerprint(job)
                if job.get('fingerprint_version') == 3:
                    job['fingerprint'] = job['content_fingerprint']
        repaired[identifier] = job
    return repaired


def item_id(item):
    return item.get('target_id') or hashlib.sha256(item.get('identity', item['url']).encode()).hexdigest()[:20]


LISTING_FIELDS = ('listing_status', 'listing_checked_at', 'listing_missing_count', 'listing_missing_at', 'source_unavailable')


def unavailable_announcement(old, now):
    row = dict(old, source_unavailable=True, listing_checked_at=now, probe_attempt_at=now)
    last = old.get('listing_missing_at')
    count = old.get('listing_missing_count') or 0
    if not last or dt.datetime.fromisoformat(now) - dt.datetime.fromisoformat(last) >= dt.timedelta(hours=6):
        row['listing_missing_at'] = now
        count += 1
    row.update(listing_missing_count=count, listing_status='withdrawn' if count >= 2 else 'unconfirmed')
    return row
LISTING_CHECK_REFRESH_SECONDS = 24 * 3600


def _listing_check_fresh(old_checked_at, now_dt):
    if not old_checked_at:
        return False
    try:
        delta = (now_dt - dt.datetime.fromisoformat(old_checked_at)).total_seconds()
    except ValueError:
        return False
    return 0 <= delta < LISTING_CHECK_REFRESH_SECONDS


def reconcile_listings(jobs, source_id, seen_ids, complete, now):
    """Only consecutive complete inventories can establish an official removal."""
    result = dict(jobs)
    now_dt = dt.datetime.fromisoformat(now)
    for identifier, old in jobs.items():
        if old.get('source_id') != source_id:
            continue
        if identifier in seen_ids:
            if (
                old.get('listing_status') == 'active'
                and old.get('listing_missing_count', 0) == 0
                and 'listing_missing_at' not in old
                and _listing_check_fresh(old.get('listing_checked_at'), now_dt)
                and old.get('lifecycle_stage') == compute_lifecycle_stage(old, now)
            ):
                continue
            job = dict(old)
            job.update(listing_status='active', listing_checked_at=now, listing_missing_count=0)
            job.pop('listing_missing_at', None)
            job['lifecycle_stage'] = compute_lifecycle_stage(job, now)
        elif complete:
            job = dict(old)
            last_missing = old.get('listing_missing_at')
            count = old.get('listing_missing_count', 0)
            # A manual rerun minutes later is not an independent verification.
            if not last_missing or (now_dt - dt.datetime.fromisoformat(last_missing)).total_seconds() >= 6 * 3600:
                count += 1
                job['listing_missing_at'] = now
            job.update(listing_status='withdrawn' if count >= 2 else 'unconfirmed',
                       listing_missing_count=count, listing_checked_at=now)
            job['lifecycle_stage'] = compute_lifecycle_stage(job, now)
        else:
            continue
        result[identifier] = job
    return result


_ISO_DAY_RE = re.compile(r'20\d{2}-\d{2}-\d{2}')


def _valid_iso_day(value):
    day = str(value or '').strip()[:10]
    return day if _ISO_DAY_RE.fullmatch(day) else ''


def _earliest_initial_pub_from_timeline(row, max_day):
    timeline = row.get('timeline')
    if not isinstance(timeline, list):
        return ''
    candidates = sorted(
        day
        for day in (
            _valid_iso_day(evt.get('date'))
            for evt in timeline
            if isinstance(evt, dict) and evt.get('type') == 'published'
        )
        if day and (not max_day or day <= max_day)
    )
    return candidates[0] if candidates else ''


def _lock_initial_publication(job, old):
    """Prevent ATS daily PostDate refreshes from overwriting an existing job's initial publication date."""
    if not old or job.get('kind') == '宣讲会':
        return job, old.get('source_published_at') if old else None

    first_seen_day = _valid_iso_day(old.get('first_seen_at'))
    old_pub = old.get('published_at')
    old_pub_day = _valid_iso_day(old_pub)
    source_pub = old.get('source_published_at')

    if first_seen_day and old_pub_day and old_pub_day > first_seen_day:
        locked_pub = _earliest_initial_pub_from_timeline(old, first_seen_day) or first_seen_day
        source_pub = source_pub or old_pub
    else:
        locked_pub = old_pub

    locked_day = _valid_iso_day(locked_pub)
    new_pub = job.get('published_at')
    new_pub_day = _valid_iso_day(new_pub)

    if locked_day and new_pub_day and new_pub_day > locked_day:
        effective_pub = locked_pub
        source_pub = new_pub
    elif not locked_day and first_seen_day and new_pub_day and new_pub_day > first_seen_day:
        effective_pub = first_seen_day
        source_pub = new_pub
    elif locked_pub != old_pub:
        effective_pub = locked_pub
    else:
        return job, source_pub

    return dict(job, published_at=effective_pub), source_pub


def merge(previous, incoming, now):
    # Old malformed and correct SDU URLs can both have saved browser records.
    # Refresh their facts together and collapse only the public presentation.
    incoming = {job['id']: job for job in incoming}
    by_url = {}
    for old in previous.values():
        if old.get('source_id') == 'sdu':
            by_url.setdefault(sdu_record_id(old['source_url']), []).append(old)
    for job in list(incoming.values()):
        if job.get('source_id') == 'sdu':
            for alias in by_url.get(sdu_record_id(job['source_url']), []):
                if alias['id'] not in incoming:
                    incoming[alias['id']] = dict(job, id=alias['id'], identity=alias.get('identity', alias['source_url']))
    result = dict(previous)
    counts = {'new': 0, 'changed': 0, 'unchanged': 0}
    for job in incoming.values():
        fingerprint = compute_job_fingerprint(job)
        old = previous.get(job['id'])
        changed = False
        if old:
            old_fp = old.get('content_fingerprint')
            if not old_fp or old.get('fingerprint_version') != 3:
                old_fp = compute_job_fingerprint(dict(old, cities=public_record(old).get('cities', old.get('cities', []))))
            changed = bool(old_fp != fingerprint)

        locked_job, preserved_source_pub = _lock_initial_publication(job, old)
        timeline, recent_change = detect_job_events(locked_job, old, now, changed)

        # Heal any historical timeline '首次发布' event whose date drifted past first_seen_at
        if old and timeline:
            first_seen_day = _valid_iso_day(old.get('first_seen_at'))
            locked_day = _valid_iso_day(locked_job.get('published_at')) or first_seen_day
            if first_seen_day and locked_day:
                for evt in timeline:
                    if isinstance(evt, dict) and evt.get('type') == 'published':
                        evt_day = _valid_iso_day(evt.get('date'))
                        if evt_day and evt_day > first_seen_day:
                            evt['date'] = locked_day

        # Clear out legacy generic boilerplate if no substantive change occurred
        if not changed and recent_change and recent_change.get('detail') == '招聘公告正文或附件内容已同步最新变动':
            recent_change = None
            if timeline:
                timeline = [e for e in timeline if e.get('detail') != '招聘公告正文或附件内容已同步最新变动']

        stage = compute_lifecycle_stage({**locked_job, 'recent_change': recent_change}, now)
        row = dict(locked_job, fingerprint=fingerprint, content_fingerprint=fingerprint, fingerprint_version=3,
                   first_seen_at=old.get('first_seen_at', now) if old else now,
                   updated_at=now if changed or not old else old.get('updated_at', now), last_verified_at=now,
                   revision=old.get('revision', 1) + int(changed) if old else 1,
                   timeline=timeline, recent_change=recent_change, lifecycle_stage=stage)
        if old and (job.get('detail_verification') == 'failed' or job.get('source_unavailable')):
            row['last_verified_at'] = old.get('last_verified_at') or now
        if preserved_source_pub:
            row['source_published_at'] = preserved_source_pub
        result[job['id']] = row
        counts['changed' if changed else 'unchanged' if old else 'new'] += 1
    return result, counts


def atomic_json(path,value,pretty=True,sort_keys=False):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2 if pretty else None,
                               separators=None if pretty else (',',':'),sort_keys=sort_keys),encoding='utf-8')
    os.replace(temp,path)


_CAMPAIGN_COMPANY_SUFFIX_RE = re.compile(
    r'[-—–·•](?:研后|考研后|补录|补招|秋招|春招|校招|提前批|寒假|暑期|冬令营|夏令营)?(?:专场|补录|补招|批次|招聘)$'
)


def normalize_company(name):
    if not name:
        return ''
    c = re.sub(r'\s+', '', name).translate(str.maketrans('（）', '()'))
    c = re.sub(r'\((?:中国|集团|有限|股份|分公司|有限责任|特殊普通合伙|普通合伙).*?\)', '', c)
    without_campaign = _CAMPAIGN_COMPANY_SUFFIX_RE.sub('', c)
    if len(without_campaign) >= 2:
        c = without_campaign
    c = re.sub(r'(?:有限责任公司|股份有限公司|有限公司|集团有限公司|集团|(?:会计师|律师|税务师)事务所)(?=(?:[\u4e00-\u9fa5]{2,10}?(?:分行|支行|分公司|分所|中心|办事处))?$)', '', c)
    return c.strip()


def normalize_title_core(title):
    if not title:
        return ''
    t = re.sub(r'\s+', '', title).translate(str.maketrans('（）', '()'))
    t = re.sub(r'^[【\[\(（][^】\]\)）]{1,20}[】\]\)）]', '', t)
    t = re.sub(r'(?:校园招聘(?:简章|公告|启事)?|招聘(?:简章|公告|启事|信息)?|简章|公告|启事|专场)$', '', t)
    t = re.sub(r'(20\d{2})年$', r'\1', t)
    return t.strip()


_COHORT_CHAIN_WITH_CAMPAIGN_RE = re.compile(
    r'((?:20\d{2})(?:\s*[/、,，\-—–~至及和]\s*(?:20\d{2}|\d{2}))*)\s*(?:届|应届|年应届|年(?:高校)?毕业|(?=校园招聘|校招))'
)
_COHORT_CHAIN_STRICT_RE = re.compile(
    r'((?:20\d{2})(?:\s*[/、,，\-—–~至及和]\s*(?:20\d{2}|\d{2}))*)\s*(?:届|应届|年应届|年(?:高校)?毕业)'
)
_COHORT_CHAIN_TOKEN_RE = re.compile(r'([/、,，\-—–~至及和]?)\s*(20\d{2}|\d{2})')
_GENERIC_ANNOUNCEMENT_TAIL_RE = re.compile(
    r'^(?:面向(?:我校|高校|全国|社会))?'
    r'(?:(?:20\d{2}(?:[/、,，\-—–~至及和](?:20)?\d{2})*(?:年(?:度)?|届|应届|年应届|年(?:高校)?毕业)?))*'
    r'(?:面向(?:我校|高校|全国|社会|(?:20\d{2}(?:[/、,，\-—–~至及和](?:20)?\d{2})*)?届)?|诚聘|招贤纳士|人才)?'
    r'(?:春季|秋季|暑期|寒假|校园|高校|毕业生|应届生|应届毕业生|线上|线下|网络|空中|专场|公开|社会|联合){0,3}'
    r'(?:校园招聘|校招|春招|秋招|社招|招聘|引才)'
    r'(?:公告|简章|启事|信息|计划|通知|专场|合集|汇总|职位|岗位|启动|火热进行中|进行中|正式启动)?$'
)


def extract_title_cohorts(title, include_campaign_lookahead=True):
    if not title:
        return []
    pattern = _COHORT_CHAIN_WITH_CAMPAIGN_RE if include_campaign_lookahead else _COHORT_CHAIN_STRICT_RE
    found = set()
    for chain in pattern.findall(title):
        prev_year = None
        for sep, raw in _COHORT_CHAIN_TOKEN_RE.findall(chain):
            if len(raw) == 4:
                year = int(raw)
            else:
                two = int(raw)
                if not (20 <= two <= 39):
                    prev_year = None
                    continue
                year = 2000 + two
            if not (2020 <= year <= 2035):
                prev_year = None
                continue
            if sep in {'-', '—', '–', '~', '至'} and prev_year is not None and 0 < year - prev_year <= 4:
                for y in range(prev_year, year + 1):
                    found.add(str(y))
            else:
                found.add(str(year))
            prev_year = year
    return sorted(found)


def resolve_effective_cohorts(title_cohorts, graduation_years=None, campaign_years=None):
    grad = sorted({y for y in (graduation_years or []) if y})
    title = sorted({y for y in (title_cohorts or []) if y})
    if title:
        # Only expand to body-derived graduation_years when the title itself already
        # names multiple cohorts (e.g. "2026/2027届" with body "2025/2026/2027届").
        # Explicit single-cohort titles ("2026届" vs "2027届") keep their own cohort
        # so separate annual campaigns whose bodies both mention ["2026", "2027"]
        # never collide.
        if len(title) >= 2 and len(grad) >= len(title) and all(y in grad for y in title):
            return grad
        return title
    if grad:
        return grad
    return sorted({y for y in (campaign_years or []) if y})


def _extract_dedup_phase_and_batch(title):
    t = title or ''
    phase = '校招'
    if re.search(r'春(?:季校园招聘|季招聘|招).*?补[录招]|补[录招].*?春[季招]', t):
        phase = '春招补录'
    elif re.search(r'秋(?:季校园招聘|季招聘|招).*?补[录招]|补[录招].*?秋[季招]', t):
        phase = '秋招补录'
    elif re.search(r'补录|补招|追加|第[二两三]批|续聘', t):
        phase = '补录'
    elif re.search(r'提前批', t):
        phase = '提前批'
    elif re.search(r'春(?:季校园招聘|季招聘|招)', t):
        phase = '春招'
    elif re.search(r'秋(?:季校园招聘|季招聘|招)', t):
        phase = '秋招'
    elif re.search(r'社招|社会', t):
        phase = '社招'
    elif re.search(r'实习', t):
        phase = '实习'
    batch_m = re.search(r'(第[一二两三四五1-5]批|第[一二两三四五1-5]期)', t)
    return phase, (batch_m.group(1) if batch_m else '')


def _is_generic_announcement_title(title, company, norm_comp):
    t = re.sub(r'\s+', '', title or '').translate(str.maketrans('（）', '()'))
    while True:
        stripped = re.sub(r'^[【\[][^】\]]{1,24}[】\]]', '', t)
        if stripped == t:
            break
        t = stripped
    comp_clean = re.sub(r'\s+', '', company or '').translate(str.maketrans('（）', '()'))
    if comp_clean and t.startswith(comp_clean):
        t = t[len(comp_clean):]
    elif norm_comp and t.startswith(norm_comp):
        t = re.sub(r'^(?:有限责任|股份有限|有限|集团有限|集团)?(?:公司)?', '', t[len(norm_comp):])
    t = re.sub(r'^(?:\([^)]{1,24}\))+', '', t)
    t = re.sub(r'^[·•—\-:：]+', '', t)
    return bool(t and _GENERIC_ANNOUNCEMENT_TAIL_RE.match(t))


def _norm_content_for_dedup(value):
    text = re.sub(r'[\s\u200b-\u200d\ufeff]+', '', value or '')
    text = re.sub(r'^(?:单位介绍|企业简介|公司简介|企业介绍|公司介绍|单位简介)[:：]', '', text)
    return re.sub(r'(?:…|\.{2,})+$', '', text)


def _text_matches_with_optional_header(a, b, min_overlap, min_ratio=0.0, max_header_offset=50):
    if a == b:
        return True
    max_len = max(len(a), len(b))
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= min_overlap and longer.startswith(shorter):
        if min_ratio <= 0.0 or (len(shorter) / max_len) >= min_ratio:
            return True
    for lead, shifted in ((a, b), (b, a)):
        if len(lead) < min_overlap:
            continue
        idx = shifted.find(lead[:min_overlap])
        if 0 < idx <= max_header_offset:
            overlap_len = min(len(lead), len(shifted) - idx)
            if (
                overlap_len >= min_overlap
                and (min_ratio <= 0.0 or (overlap_len / max_len) >= min_ratio)
                and shifted[idx:idx + overlap_len] == lead[:overlap_len]
            ):
                return True
    return False


def _content_matches_for_generic_repost(parent, job):
    b1 = _norm_content_for_dedup(parent.get('body'))
    b2 = _norm_content_for_dedup(job.get('body'))
    if len(b1) >= 100 and len(b2) >= 100:
        return _text_matches_with_optional_header(b1, b2, 120, 0.85)
    e1 = _norm_content_for_dedup(parent.get('excerpt'))
    e2 = _norm_content_for_dedup(job.get('excerpt'))
    if len(e1) >= 60 and len(e2) >= 60:
        return _text_matches_with_optional_header(e1, e2, 60)
    return False


def _dates_within_days(d1, d2, max_days=120):
    s1 = _valid_iso_day(d1)
    s2 = _valid_iso_day(d2)
    if not s1 or not s2:
        return True
    try:
        dt1 = dt.date.fromisoformat(s1)
        dt2 = dt.date.fromisoformat(s2)
        return abs((dt1 - dt2).days) <= max_days
    except ValueError:
        return True


def _merge_job_into_parent(parent, job):
    existing_urls = {parent.get('source_url')} | {s.get('url') for s in parent['duplicate_sources'] if s.get('url')}
    existing_ids = {parent.get('id')} | set(parent.get('duplicate_ids', []))
    duplicate_facts = job.get('primary_facts') or {
        field: value for field, value in job.items()
        if field not in {'duplicate_ids', 'duplicate_sources', 'primary_facts', 'fingerprint', 'content_fingerprint', 'details_available', 'search_text'}
    }
    if (not job.get('source_unavailable') and not parent.get('source_unavailable')
            and (job.get('listing_checked_at') or '') > (parent.get('listing_checked_at') or '')):
        parent.update({field: job.get(field) for field in LISTING_FIELDS})
    if (
        not job.get('source_unavailable')
        and job.get('listing_status') != 'withdrawn'
        and isinstance(job.get('availability_evidence'), dict)
        and job['availability_evidence'].get('verified')
    ):
        cur_ev = parent.get('availability_evidence')
        cand_ev = job['availability_evidence']
        if (
            not isinstance(cur_ev, dict)
            or not cur_ev.get('verified')
            or (cand_ev.get('kind') == 'long_term' and cur_ev.get('kind') != 'long_term')
            or (
                cur_ev.get('kind') == cand_ev.get('kind')
                and (cand_ev.get('checked_at') or '') > (cur_ev.get('checked_at') or '')
            )
        ):
            parent['availability_evidence'] = cand_ev
    job_url = job.get('source_url', '')
    if not job_url or job_url not in existing_urls or job['id'] not in existing_ids:
        parent['duplicate_sources'].append({
            'id': job['id'],
            'identity': job.get('identity'),
            'source': job.get('source_name') or job.get('source_id', ''),
            'source_name': job.get('source_name', ''),
            'title': job.get('source_name', ''),
            'announcement_title': job.get('title', ''),
            'url': job_url,
            'facts': duplicate_facts,
            **({'published_at': job['published_at']} if job.get('published_at') else {}),
            **({'application_url': job['application_url']} if job.get('application_url') else {}),
        })
        if job_url:
            existing_urls.add(job_url)
    for ds in job.get('duplicate_sources') or []:
        ds_url = ds.get('url', '')
        ds_id = ds.get('id')
        if ds_id in existing_ids or (not ds_id and ds_url in existing_urls):
            continue
        parent['duplicate_sources'].append(dict(ds))
        if ds_url:
            existing_urls.add(ds_url)
    # A second-pass merge absorbs a whole group. Copying its source facts
    # above must not mark their IDs as already written to the restore list.
    for dup_id in (job['id'], *job.get('duplicate_ids', [])):
        if dup_id not in existing_ids:
            parent['duplicate_ids'].append(dup_id)
            existing_ids.add(dup_id)

    if job.get('published_at'):
        if not parent.get('published_at'):
            p_first = _valid_iso_day(parent.get('first_seen_at'))
            p_ver = _valid_iso_day(parent.get('last_verified_at'))
            j_pub = _valid_iso_day(job.get('published_at'))
            if p_first and p_ver > p_first and j_pub > p_first:
                parent['published_at'] = p_first
            else:
                parent['published_at'] = job['published_at']
        elif job['published_at'] < parent['published_at']:
            parent['published_at'] = job['published_at']
    if not parent.get('application_url') and job.get('application_url'):
        parent['application_url'] = job['application_url']
    if job.get('deadline'):
        if (
            not parent.get('deadline')
            or job['deadline'] > parent['deadline']
            or (job['deadline'] == parent['deadline'] and not parent.get('deadline_precision') and job.get('deadline_precision'))
        ):
            parent['deadline'] = job['deadline']
            parent['deadline_evidence'] = job.get('deadline_evidence')
            parent['deadline_precision'] = job.get('deadline_precision')
    if job.get('emails'):
        parent['emails'] = list(dict.fromkeys(parent.get('emails', []) + job['emails']))
    if job.get('cities'):
        parent['cities'] = sorted(set(parent.get('cities', []) + job['cities']))
    if job.get('location_evidence'):
        parent['location_evidence'] = list(dict.fromkeys(parent.get('location_evidence', []) + job['location_evidence']))
    if job.get('graduation_years'):
        parent['graduation_years'] = sorted(set(parent.get('graduation_years', []) + job['graduation_years']))
    if job.get('types'):
        parent['types'] = sorted(set(parent.get('types', []) + job['types']))
    if job.get('attachments'):
        att_urls = {a.get('url') for a in parent.get('attachments', [])}
        for a in job['attachments']:
            if a.get('url') not in att_urls:
                parent.setdefault('attachments', []).append(a)
                att_urls.add(a.get('url'))
    if job.get('links'):
        parent_min_cohort = _job_min_cohort(parent, parent.get('body', ''))
        link_urls = {lk.get('url') for lk in parent.get('links', []) if isinstance(lk, dict)}
        for lk in job['links']:
            if not isinstance(lk, dict) or not lk.get('url') or lk.get('url') in link_urls:
                continue
            if _is_past_cohort_recruitment_url(lk.get('url'), lk.get('title'), parent_min_cohort):
                continue
            parent.setdefault('links', []).append(lk)
            link_urls.add(lk['url'])
    if parent.get('provenance') == '第三方线索' and job.get('provenance') == '公开原始来源':
        parent['source_name'] = job['source_name']
        parent['source_url'] = job['source_url']
        parent['source_id'] = job['source_id']
        parent['provenance'] = '公开原始来源'
        parent['title'] = job['title']
        if job.get('body'):
            parent['body'] = job['body']
            parent['excerpt'] = job.get('excerpt', parent.get('excerpt', ''))
    else:
        if (
            '面向我校' in (parent.get('title') or '')
            and job.get('title')
            and '面向我校' not in job['title']
            and not (parent.get('provenance') == '公开原始来源' and job.get('provenance') == '第三方线索')
        ):
            parent['title'] = job['title']
        if len(job.get('body', '')) > len(parent.get('body', '')) + 200:
            parent['body'] = job['body']
            parent['excerpt'] = job.get('excerpt', parent.get('excerpt', ''))

    # Merge positions across duplicate sources
    if job.get('positions'):
        current_positions = parent.get('positions') or []
        combined_positions = deduplicate_positions(current_positions + job['positions'])
        enrich_job_with_positions(parent, combined_positions)

    # Merge timeline events across duplicate sources
    if job.get('timeline'):
        p_timeline = [dict(event) for event in (parent.get('timeline') or [])]
        p_keys = {(e.get('date'), e.get('type'), e.get('title')) for e in p_timeline}
        for e in job['timeline']:
            k = (e.get('date'), e.get('type'), e.get('title'))
            if k not in p_keys:
                p_timeline.append(dict(e))
                p_keys.add(k)
        p_timeline.sort(key=lambda e: e.get('date') or '')
        has_first_published = False
        for evt in p_timeline:
            if evt.get('type') == 'published' or evt.get('title') == '首次发布':
                if not has_first_published:
                    has_first_published = True
                    evt['type'] = 'published'
                    evt['title'] = '首次发布'
                else:
                    evt['type'] = 'source_repost'
                    evt['title'] = '跨渠道发布'
                    src = evt.get('source') or job.get('source_name', '')
                    if src and '同步发布' not in evt.get('detail', ''):
                        evt['detail'] = f'在「{src}」同步发布'
        parent['timeline'] = p_timeline

    # Merge recent_change with priority
    change_prio = {
        'deadline_extended': 5,
        'supplemental': 4,
        'selection_stage': 3,
        'positions_updated': 2,
        'content_updated': 1,
    }
    if job.get('recent_change'):
        if not parent.get('recent_change'):
            parent['recent_change'] = job['recent_change']
            if (job.get('updated_at') or '') > (parent.get('updated_at') or ''):
                parent['updated_at'] = job['updated_at']
        else:
            curr_p = change_prio.get(parent['recent_change'].get('type'), 0)
            new_p = change_prio.get(job['recent_change'].get('type'), 0)
            curr_is_placeholder = parent['recent_change'].get('detail') == '招聘公告正文或附件内容已同步最新变动'
            new_is_placeholder = job['recent_change'].get('detail') == '招聘公告正文或附件内容已同步最新变动'
            if new_p > curr_p or (new_p == curr_p and curr_is_placeholder and not new_is_placeholder):
                parent['recent_change'] = job['recent_change']
                if (job.get('updated_at') or '') > (parent.get('updated_at') or ''):
                    parent['updated_at'] = job['updated_at']

    if not parent.get('lifecycle_stage') and job.get('lifecycle_stage'):
        parent['lifecycle_stage'] = job['lifecycle_stage']


def _position_condition_signature(job):
    """Differentiate distinct official direct job postings with different hiring conditions."""
    if job.get('kind') != '具体岗位':
        return ''
    sid = job.get('source_id') or ''
    if sid not in _OFFICIAL_DIRECT_POSITION_SOURCES and not official_brand(sid, job.get('employer_brand')):
        return ''
    structured = job.get('structured') or {}
    types = sorted(str(t).strip() for t in (job.get('types') or []) if str(t).strip())
    edu = re.sub(r'\s+', '', str(job.get('education') or ''))
    if edu == '未明确/见原公告':
        edu = ''
    body = str(job.get('body') or job.get('excerpt') or '')

    def _body_field(label):
        m = re.search(rf'(?:^|\n){label}\s*[：:]\s*([^\n]+)', body)
        return clean(m[1]) if m else ''

    salary = clean(str(structured.get('Salary') or structured.get('salary_label') or _body_field('薪资') or ''))
    exp = clean(str(structured.get('YearsOfWorking') or structured.get('work_experience_label') or _body_field('工作经验') or ''))
    duty = clean(str(structured.get('Duty') or ''))
    req = clean(str(structured.get('Require') or ''))
    if duty or req:
        content = re.sub(r'\s+', '', f'{duty}\n{req}')
    else:
        kept_lines = [
            line.strip() for line in body.splitlines()
            if line.strip() and not re.match(r'^(?:招聘单位|岗位名称|工作地点|报名截止时间|发布时间)\s*[：:]', line.strip())
        ]
        content = re.sub(r'\s+', '', '\n'.join(kept_lines))
    if not (types or edu or salary or exp or content):
        fallback = str(job.get('identity') or job.get('application_url') or job.get('source_url') or job.get('id') or '')
        return hashlib.sha256(fallback.encode('utf-8')).hexdigest()[:12]
    payload = json.dumps(
        {'t': types, 'e': edu, 's': salary, 'x': exp, 'c': content},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()[:12]


def deduplicate(jobs, checks=None):
    """Collapse same-opportunity reposts and cross-channel listings.
    Preserve every source URL, application URLs, and differing job/location facts.
    """
    groups = {}
    sdu_keys = {}
    for job in sorted(jobs, key=lambda j: (j.get('first_seen_at', ''), j['id'])):
        text = re.sub(r'\s+', '', job.get('body', ''))
        dedup_company = effective_dedup_company(job)
        company = re.sub(r'\s+', '', dedup_company or '')
        kind = job.get('kind', '招聘公告')
        cities = tuple(sorted(job.get('cities', [])))
        norm_comp = normalize_company(company)
        norm_title = normalize_title_core(job.get('title', ''))

        if job.get('source_id', '').endswith('-talks'):
            # A campus event is a distinct source record, even when its
            # recruitment text describes the same campaign as an announcement.
            key = ('talk', job['id'])
        elif kind == '具体岗位':
            if not company or not job.get('title'):
                key = ('position_fallback', job['id'])
            else:
                pos_sig = job.get('position_signature') or _position_condition_signature(job)
                compact_title = re.sub(r'\s+', '', job['title'])
                key = ('position', norm_comp, compact_title, cities, pos_sig) if pos_sig else ('position', norm_comp, compact_title, cities)
        else:
            # Keep campaign years separate from graduation cohorts.  A title
            # such as ``2026年校园招聘`` may recruit the 2027届 cohort; use
            # explicit cohorts and let fuller body-derived graduation_years win
            # when it already covers every cohort named in the title.
            title_cohorts = extract_title_cohorts(job.get('title', ''), include_campaign_lookahead=True)
            campaign_years = re.findall(r'(20\d{2})\s*(?:年(?:度)?\s*)?(?=校园招聘|校招)', job.get('title', ''))
            cohorts = tuple(resolve_effective_cohorts(title_cohorts, job.get('graduation_years', []), campaign_years))
            phase, batch_tag = _extract_dedup_phase_and_batch(job.get('title', ''))

            if not company and not norm_title:
                key = ('announcement_id', job['id'])
            elif norm_comp and cohorts and '校招' in job.get('types', ['校招']):
                key = ('campus_announcement', norm_comp, cohorts, phase, batch_tag)
            elif norm_comp and norm_title:
                key = ('announcement_norm', norm_comp, norm_title)
            elif norm_title:
                key = ('announcement_title', norm_title, cities)
            else:
                key = ('announcement_exact', re.sub(r'\s+', '', job['title']), company, text)

        if job.get('source_id') == 'sdu':
            key = sdu_keys.setdefault(job.get('source_url'), key)
        if key not in groups:
            primary_facts = {field: value for field, value in job.items()
                             if field not in {'duplicate_ids', 'duplicate_sources', 'primary_facts', 'fingerprint', 'content_fingerprint', 'details_available', 'search_text'}}
            groups[key] = dict(job, duplicate_sources=[], duplicate_ids=[], primary_facts=primary_facts)
            if isinstance(job.get('attachments'), list):
                groups[key]['attachments'] = list(job['attachments'])
            if isinstance(job.get('links'), list):
                groups[key]['links'] = list(job['links'])
        else:
            _merge_job_into_parent(groups[key], job)

    # Pass 2: collapse generic cross-channel announcement reposts (e.g. "面向我校招聘"
    # lacking graduation_years + "2027届校园招聘" from another university) ONLY when
    # company, phase, batch, recruitment type, cohort compatibility, date window, and
    # normalized body/excerpt all match strictly.
    result = []
    generic_buckets = {}
    for item in groups.values():
        company = re.sub(r'\s+', '', item.get('company') or '')
        norm_comp = normalize_company(company)
        kind = item.get('kind', '招聘公告')
        if (
            not norm_comp
            or kind == '具体岗位'
            or item.get('source_id', '').endswith('-talks')
            or not _is_generic_announcement_title(item.get('title', ''), company, norm_comp)
        ):
            result.append(item)
            continue
        phase, batch_tag = _extract_dedup_phase_and_batch(item.get('title', ''))
        bucket_key = (norm_comp, phase, batch_tag)
        candidates = generic_buckets.setdefault(bucket_key, [])
        item_types = set(item.get('types') or ['校招'])
        item_cohorts = set(resolve_effective_cohorts(
            extract_title_cohorts(item.get('title', ''), include_campaign_lookahead=True),
            item.get('graduation_years', []),
            re.findall(r'(20\d{2})\s*(?:年(?:度)?\s*)?(?=校园招聘|校招)', item.get('title', '')),
        ))
        merged = False
        for existing in candidates:
            ex_types = set(existing.get('types') or ['校招'])
            if ('社招' in ex_types) != ('社招' in item_types) or ('实习' in ex_types) != ('实习' in item_types):
                continue
            ex_cohorts = set(resolve_effective_cohorts(
                extract_title_cohorts(existing.get('title', ''), include_campaign_lookahead=True),
                existing.get('graduation_years', []),
                re.findall(r'(20\d{2})\s*(?:年(?:度)?\s*)?(?=校园招聘|校招)', existing.get('title', '')),
            ))
            if ex_cohorts and item_cohorts and not (ex_cohorts <= item_cohorts or item_cohorts <= ex_cohorts):
                continue
            if not _dates_within_days(existing.get('published_at'), item.get('published_at')):
                continue
            if not _content_matches_for_generic_repost(existing, item):
                continue
            _merge_job_into_parent(existing, item)
            merged = True
            break
        if not merged:
            candidates.append(item)
            result.append(item)

    employer_hosts = {}
    for source in SOURCES:
        if source.get('adapter') in (_ACTIVE_LISTING_ADAPTERS | {'official_bank'}):
            employer = source['name'].split('·')[0].strip()
            employer_hosts.setdefault(employer, set()).add(urllib.parse.urlsplit(source['url']).hostname)
    evidence = job_links.recruitment_evidence(jobs, checks or {}, dt.datetime.now(TZ).date().isoformat())
    for item in result:
        job_links.select_routes(item, checks or {}, employer_hosts, evidence)
        primary = item['primary_facts']
        if primary.get('source_unavailable'):
            # Keep the card ID and its original record for snapshot restoration.
            options = [s for s in item['duplicate_sources'] if s.get('url') and s['url'] != item['source_url']
                       and not s['facts'].get('source_unavailable') and s['facts'].get('listing_status') != 'withdrawn'
                       and not str(s['facts'].get('classification_note') or '').startswith('仅核实')]
            if options:
                best = options[0]  # already ranked by availability and provenance
                item['alternate_source_url'] = best['url']
                item['alternate_source_name'] = best['source_name']
                item['listing_status'] = best['facts'].get('listing_status') or 'unconfirmed'
                item['lifecycle_stage'] = compute_lifecycle_stage(item, best['facts'].get('last_verified_at'))

    return result


_ONLINE_EVENT_RE = re.compile(r'线上|在线|直播|空中宣讲|腾讯会议|网络会议|云宣讲')
_ONLINE_TITLE_RE = re.compile(r'线上宣讲|在线宣讲|空中宣讲|云宣讲|直播宣讲|线上招聘宣讲|线上专场|空中专场')


def extract_talk_event(job):
    """Read event facts independently of recruitment work cities and deadlines."""
    cancelled = bool(re.search(r'已取消|已停办|取消宣讲', job.get('title', '')))
    structured = job.get('structured') or {}
    body = job.get('body') or ''

    def field(key, label):
        value = structured.get(key)
        if isinstance(value, str) and value.strip():
            return clean(value)[:200]
        match = re.search(rf'{label}\s*[：:]\s*([^\n]+)', body)
        return match[1].strip()[:200] if match else ''

    raw_date = field('fairDate', '宣讲时间')
    match = re.search(r'(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})', raw_date)
    if not match:
        return None
    try:
        date = dt.date(*(int(part) for part in match.groups())).isoformat()
    except ValueError:
        return None
    time_text = field('fairStartTime', '宣讲时间')
    start = re.search(r'(?<!\d)([01]?\d|2[0-3]):[0-5]\d', time_text)
    end_text = field('fairEndTime', '宣讲时间')
    times = re.findall(r'(?<!\d)(?:[01]?\d|2[0-3]):[0-5]\d', end_text)
    end = times[-1] if len(times) > 1 else (times[0] if structured.get('fairEndTime') else '')
    school = field('schoolName', '宣讲学校') or _sdei_talk_school_name(job)
    venue = field('fairAddress', '举办地点')
    fair_type = field('fairType', '宣讲类别')
    title_text = clean(str(job.get('title') or ''))
    if not school:
        return None
    dedicated_talk = job.get('source_id') == 'sdu-talks' or bool(_sdei_talk_school_name(job))
    publishing_school = school
    school = resolve_event_school(publishing_school, venue)
    mode = ''
    if fair_type:
        has_online = bool(_ONLINE_EVENT_RE.search(fair_type))
        has_offline = '线下' in fair_type
        if has_online and has_offline:
            mode = 'hybrid'
        elif has_online:
            mode = 'online'
        elif has_offline:
            mode = 'offline'
    if not mode:
        if _ONLINE_EVENT_RE.search(venue):
            mode = 'online'
        elif venue:
            mode = 'offline'
        elif _ONLINE_TITLE_RE.search(title_text):
            mode = 'online'
        else:
            mode = 'unknown'
    if mode == 'online':
        city, city_resolution = None, {'method': 'unknown', 'reason': 'online'}
    else:
        city, city_resolution = resolve_event_city(school, venue)
    return {'id': job['id'], 'date': date,
            **({'source_school': publishing_school} if school != publishing_school else {}),
            'start_time': start[0] if start else None, 'end_time': end or None,
            'school': school[:80], 'venue': venue, 'city': city, 'city_resolution': city_resolution,
            'url': job.get('source_url', ''), 'status': 'cancelled' if cancelled else 'scheduled',
            'event_type': ('interview' if re.search(r'面试', job.get('title', '')) else
                           'test' if re.search(r'笔试|测评|考试', job.get('title', '')) else
                           'job_fair' if re.search(r'双选会|招聘会', job.get('title', '')) else
                           'talk' if re.search(r'宣讲', job.get('title', '')) else
                           'guidance' if re.search(r'指导|辅导', job.get('title', '')) else
                           'talk' if job.get('kind') == '宣讲会' or dedicated_talk else 'unknown'),
            'mode': mode}


def calendar_record(item, source, old=None):
    """Publish only official event facts immediately; queue recruitment detail separately."""
    if old and (old.get('structured') or {}).get('fairDate') == (item.get('structured') or {}).get('fairDate'):
        # Some official lists contain only date/title; do not erase the venue
        # actually read from the matching detail on every later head pass.
        item = dict(item, structured={**(old.get('structured') or {}), **(item.get('structured') or {})})
    identifier = item.get('target_id') or hashlib.sha256(item.get('identity', item['url']).encode()).hexdigest()[:20]
    event = extract_talk_event(dict(item, id=identifier, source_id=source['id'], source_url=item['url']))
    cancelled = bool(re.search(r'已取消|已停办|取消宣讲', item.get('title', '')))
    if not event and not (old and cancelled):
        return None
    if old and old.get('detail_verification') == 'verified':
        if extract_talk_event(old) == event and old.get('title') == item['title']:
            return None  # a list refresh must not renew recruitment-detail freshness
        row = dict(old)
        row['detail_verified_at'] = old.get('detail_verified_at') or old.get('last_verified_at')
    else:
        row = {'id': identifier, 'kind': '宣讲会', 'company': '', 'cities': [], 'types': [],
               'sectors': [], 'location_evidence': [], 'domestic_status': 'unknown',
               'deadline_precision': None,
               'graduation_years': [], 'directions': [], 'positions': [], 'application_url': None,
               'published_at': None, 'deadline': None, 'education': '招聘条件待核实',
               'detail_verification': 'pending', 'event_verification': 'official_list',
               'body': '学校官方日程已核实；岗位、资格及投递方式请查阅原文。',
               'excerpt': '学校官方日程已核实；招聘详情待补全。',
               'classification_note': '仅核实官方宣讲日程，未据此推断岗位资格或工作地点。'}
    row.update(title=item['title'], source_id=source['id'], source_name=source['name'],
               source_url=item['url'], structured=item.get('structured', {}), talk_event=event)
    return row


def talk_company_names(job):
    name = job.get('company') or ''
    names = {normalize_company(name)} if name else set()
    if name:
        # Only accept an alias explicitly declared next to the legal employer.
        pattern = re.escape(name) + r'\s*[（(]\s*(?:以下简称|简称)\s*[“\"‘]?([\u4e00-\u9fa5A-Za-z0-9]{3,15})'
        match = re.search(pattern, (job.get('body') or '')[:1200])
        if match:
            names.add(normalize_company(match[1]))
    return names - {''}


def talk_campaign_phase(title):
    if re.search(r'春招|春季招聘', title):
        return '春'
    if re.search(r'秋招|秋季招聘', title):
        return '秋'
    return None


def attach_talk_events(jobs):
    """Attach a dated talk only when one matching employer/cohort campaign wins."""
    from collections import defaultdict
    campaigns = defaultdict(list)
    for job in jobs:
        job.pop('talk_attached_to', None)
        job.pop('talk_events', None)
        if job.get('source_id', '').endswith('-talks') or job.get('kind') == '具体岗位':
            continue
        if '校招' not in job.get('types', []) or not job.get('graduation_years'):
            continue
        for name in talk_company_names(job):
            campaigns[name].append(job)

    for talk in jobs:
        if not talk.get('source_id', '').endswith('-talks'):
            continue
        event = talk.get('talk_event')
        years = set(talk.get('graduation_years') or [])
        if not event or not years or not talk.get('company'):
            continue
        candidates = {}
        for name in talk_company_names(talk):
            for campaign in campaigns[name]:
                campaign_years = set(campaign.get('graduation_years') or [])
                if not years.intersection(campaign_years):
                    continue
                talk_phase = talk_campaign_phase(talk.get('title') or '')
                campaign_phase = talk_campaign_phase(campaign.get('title') or '')
                if talk_phase and campaign_phase and talk_phase != campaign_phase:
                    continue
                # Prefer the same legal employer and exact cohort. Never use
                # application URLs alone as evidence of a shared campaign.
                score = (int(normalize_company(talk['company']) == normalize_company(campaign.get('company'))),
                         int(years == campaign_years))
                candidates[campaign['id']] = (score, campaign)
        if not candidates:
            continue
        ranked = sorted(candidates.values(), key=lambda item: item[0], reverse=True)
        if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
            continue
        campaign = ranked[0][1]
        campaign.setdefault('talk_events', []).append(event)
        talk['talk_attached_to'] = campaign['id']

    for job in jobs:
        if job.get('talk_events'):
            job['talk_events'].sort(key=lambda event: (event['date'], event.get('start_time') or '', event['id']))


def public_record(job, link_repairs=None):
    """Recompute derived location labels from retained text, without advancing verification time."""
    row = {k:v for k,v in job.items() if k!='fingerprint'}
    for field in job_links.ROUTE_FIELDS:
        row.pop(field, None)
    row.pop('link_check', None)
    row.pop('alternate_source_url', None)
    row.pop('alternate_source_name', None)
    if row.get('source_id') == 'sdu' and not row.get('emails'):
        row['emails'] = sdu_submission_emails(row.get('body') or '')
    # The SDEI list HTML has already been parsed into body, links and
    # attachments. Keep the original in collector state, not in every repost.
    structured = row.get('structured') or {}
    if 'gonggaoContent' in structured or 'fairDetail' in structured:
        row['structured'] = {k:v for k,v in structured.items() if k not in ('gonggaoContent', 'fairDetail')}
    # Repair cached links without changing job IDs or verification timestamps.
    hotjob = HOTJOB_SOURCES.get(row.get('source_id'))
    if hotjob:
        post_id = structured.get('postId') or urllib.parse.parse_qs(
            urllib.parse.urlsplit(row.get('source_url') or '').query).get('postId', [''])[0]
        if row['source_id'] == 'whchem-social':
            row.update(source_url=WHCHEM_SOCIAL_CHANNEL, application_url=None)
        elif post_id:
            row['source_url'] = row['application_url'] = hotjob_detail_url(hotjob, post_id)
    structured_uuid = str((row.get('structured') or {}).get('Id') or '').strip()
    if re.fullmatch(r'[0-9a-fA-F-]{36}', structured_uuid):
        for url_field in ('source_url', 'application_url'):
            url_value = str(row.get(url_field) or '')
            if re.search(r'/(?:campus|social)/detail\?jobAdId=\d+$', url_value):
                row[url_field] = re.sub(r'jobAdId=\d+$', f'jobAdId={structured_uuid}', url_value)
    if (row.get('source_id') in _OFFICIAL_DIRECT_POSITION_SOURCES and row.get('kind') == '具体岗位'
            and _is_downgraded_same_host_home_url(row.get('source_url'), row.get('application_url'))):
        row['application_url'] = row['source_url']
    if row.get('source_id') in _OFFICIAL_DIRECT_POSITION_SOURCES and _is_placeholder_company(row.get('company')):
        resolved_company = _SOURCE_INSTITUTIONS.get(row['source_id'])
        if resolved_company:
            row.setdefault('company_original', row.get('company'))
            row['company'] = resolved_company
    row.update(employer_identity(row))
    if row.get('event_verification') == 'official_list' and row.get('detail_verification') == 'failed':
        event_only = calendar_record({'url': row['source_url'], 'title': row['title'],
            'target_id': row['id'], 'structured': row.get('structured', {})},
            {'id': row['source_id'], 'name': row['source_name']})
        if event_only:
            # Retain failed recruitment facts in raw state, expose only the verified event.
            row = {**{k: row[k] for k in ('first_seen_at', 'updated_at', 'last_verified_at', 'revision') if k in row}, **event_only}
    if row.get('kind') != '宣讲会':
        row = refine_facts(row)
        row['employment_type'] = employment_type((row.get('title') or '') + '\n' + (row.get('body') or ''))
        row['availability_evidence'] = availability_evidence(
            row,
            official_active_source=row.get('source_id') in _ACTIVE_LISTING_SOURCES,
        )
    if row.get('source_id', '').endswith('-talks'):
        # Older retained state predates the dedicated event field. Rebuild it
        # from structured list data and the event lines already in the body.
        row['talk_event'] = extract_talk_event(row)
    row['provenance']='第三方线索' if row.get('source_id') in {'wondercv','offerjack'} else '公开原始来源'
    row.setdefault('kind','招聘公告')
    if job_links.clean_job_links(row) and link_repairs is not None:
        link_repairs[row.get('source_id', 'unknown')] += 1
    if row['kind'] == '宣讲会':
        return row  # an event title must not infer job location, cohort or eligibility
    observed_day = max((str(row.get(field) or '')[:10] for field in ('first_seen_at', 'last_verified_at', 'updated_at')), default='')
    published_day = _valid_iso_day(row.get('published_at'))
    if observed_day and published_day and published_day > observed_day:
        row['source_published_at'] = row['published_at']
        row['published_at'] = None
        row['publication_note'] = '来源发布日期晚于首次收录，日期待核实；按首次收录时间展示。'
    else:
        first_seen_day = _valid_iso_day(row.get('first_seen_at'))
        verified_day = _valid_iso_day(row.get('last_verified_at'))
        if first_seen_day and verified_day > first_seen_day and published_day and published_day > first_seen_day:
            row['source_published_at'] = row['published_at']
            row['published_at'] = _earliest_initial_pub_from_timeline(row, first_seen_day) or first_seen_day

    combined_text=row.get('title','')+'\n'+(row.get('body') or row.get('excerpt') or '')
    extra_years=extract_graduation_years(combined_text)
    row['graduation_years']=sorted(set(row.get('graduation_years',[])+extra_years))
    label=LOCATION_LABEL
    # Preserve structured regions, table cells and district-code evidence; re-read text sections.
    evidence=[s for s in row.get('location_evidence',[]) if not re.match(label,s)]
    # Some structured location fields do not appear in body; retain their first value line.
    for old in row.get('location_evidence',[]):
        if re.match(label,old):
            parts=old.splitlines()
            value=re.sub('^'+label+r'[\]】 ：:\t]*','',parts[0]).strip()
            if not value and len(parts)>1: value=parts[1]
            if value: evidence.append('工作地点：'+value)
    evidence = extract_locations_from_text(evidence, row.get('body', ''), row.get('title', ''), row.get('company', ''))
    if row.get('source_id') == 'upc':
        body_and_title = (row.get('body', '') + '\n' + row.get('title', ''))
        pos_text = ' '.join((p.get('city', '') or '') + ' ' + (p.get('name', '') or '') for p in (row.get('positions') or []))
        # ``用人单位所在地`` is a registration address, not a work location.
        # Do not use a city mentioned only in that field to validate an old
        # generic ``工作地点`` evidence value carried by a historical record.
        work_text = re.sub(r'用人单位所在地[：:\s]*[^\n。；;]{0,160}', '', body_and_title)
        work_label = re.compile(
            r'(?:工作地点|工作地址|上班地点|上班地址|工作城市|岗位地点|工作地域|招聘地点|工作区域|意向工作地|意向城市|工作地|招聘城市|所属分行|所属分公司)[：:\s，、]*(.*)'
        )
        work_lines = work_text.splitlines()
        work_values = []
        for idx, line in enumerate(work_lines):
            match = work_label.search(line)
            if not match:
                continue
            value = match.group(1).strip()
            if not value and idx + 1 < len(work_lines):
                value = work_lines[idx + 1].strip()
            if value:
                work_values.append(value[:160])
        work_location_text = ' '.join(work_values) + ' ' + pos_text
        sanitized_evidence = []
        for ev in evidence:
            m = re.match(r'^工作地点[：:\s]*(.*)', ev)
            if m:
                ev_val = m[1].strip()
                matched_cities = cities_in_text(ev_val)
                if matched_cities and all(c not in work_location_text for c in matched_cities):
                    continue
            sanitized_evidence.append(ev)
        evidence = sanitized_evidence
    if row.get('positions'):
        evidence = [line for line in evidence if not line.startswith('岗位表标注工作地点：')]
        evidence.extend('岗位表标注工作地点：' + str(position['city']) for position in row['positions'] if position.get('city'))
    evidence = filter_institution_locations(evidence)
    row['location_evidence']=list(dict.fromkeys(evidence))
    row['cities']=work_cities(evidence)
    row['domestic_status']=domestic_status(row['location_evidence'],row['cities'])
    if 'graduation_years' in row:
        row['graduation_years']=[y for y in row['graduation_years'] if VALID_GRADUATION_YEAR_MIN <= int(y) <= VALID_GRADUATION_YEAR_MAX]
    if not row.get('types') and row.get('kind') == '具体岗位' and re.search(r'-(?:positions|jobs)$', row.get('source_id') or ''):
        row['types'] = ['校招']
    if row.get('education'):
        edu_clean = re.sub(r'(?:20)?\d{2}\s*届(?:[\s,/、，|-]*(?:20)?\d{2}\s*届)*', '', str(row['education']))
        edu_clean = re.sub(r'\s+', ' ', edu_clean)
        edu_clean = re.sub(r'^[\s,/、，|-]+|[\s,/、，|-]+$', '', edu_clean).strip()
        row['education'] = edu_clean or '未明确 / 见原公告'
    if row.get('kind') == '具体岗位' and (
        not row.get('education')
        or row.get('education') == '未明确 / 见原公告'
        or (row.get('education') == '不限' and re.search(r'-(?:positions|jobs)$', row.get('source_id') or ''))
    ):
        inferred_edu = extract_education_from_requirements(row.get('body') or '')
        if inferred_edu and (row.get('education') != '不限' or inferred_edu != '不限'):
            row['education'] = inferred_edu
    if row.get('source_id')=='wondercv':
        row['types']=list(dict.fromkeys(row['types']+['校招']))
        combined=row['title']+'\n'+row.get('body','')
        extra_years=extract_graduation_years(combined)
        row['graduation_years']=sorted(set(row['graduation_years']+extra_years))
        if not row.get('deadline'):
            row['deadline'],row['deadline_evidence'],row['deadline_precision']=deadline(row.get('body',''))
    if not row.get('timeline'):
        timeline, recent_change = detect_job_events(row, None, row.get('published_at') or '', False)
        row['timeline'] = timeline
        if not row.get('recent_change') and recent_change:
            row['recent_change'] = recent_change
    if not row.get('lifecycle_stage'):
        row['lifecycle_stage'] = compute_lifecycle_stage(row, row.get('updated_at') or row.get('published_at') or '')
    pos_sig = _position_condition_signature(row)
    if pos_sig:
        row['position_signature'] = pos_sig
    return row


def public_summary(job):
    """Keep listing/filter fields in the index; full announcement text lives separately."""
    heavy={
        'body','attachments','links','emails','qr_attachment','deadline_evidence','unverified_application_url',
        'possible_cities','province_possible','details_available','company_original',
        'positions','primary_facts','structured','identity','fingerprint','content_fingerprint','inline_announcement_fingerprint','fingerprint_version',
        'probe_attempt_at','listing_missing_count','listing_missing_at','listing_signature',
        'detail_verification','event_verification','publication_note','detail_verified_at','source_published_at',
    }
    row={k:v for k,v in job.items() if k not in heavy}
    if job.get('emails'):
        row['emails'] = job['emails'][:1]
    if job.get('positions'):
        row['position_matches'] = [{k: p[k] for k in ('name', 'city', 'majors', 'education', 'cohort') if k in p}
                                   for p in job['positions']]
    # The full timeline remains in the detail. Retain all recent change events
    # needed by filters; initial publication/reposts are derived from metadata.
    row['timeline'] = [event for event in (row.get('timeline') or [])
                       if event.get('type') not in {'published', 'source_repost'}]
    if 'duplicate_sources' in row and isinstance(row['duplicate_sources'], list):
        cleaned_sources = []
        for s in row['duplicate_sources']:
            s_clean = dict(s)
            s_clean.pop('facts', None)
            s_clean.pop('identity', None)
            cleaned_sources.append(s_clean)
        row['duplicate_sources'] = cleaned_sources
    return row


def build_search_text(job):
    body = job.get('body', '')
    identity = [job.get('employer_brand'), job.get('company_department')]
    if any(identity):
        body = '\n'.join(value for value in [*identity, body] if value)
    if not job.get('positions'):
        return body
    parts = [body] if body else []
    for p in job['positions']:
        if p.get('name'): parts.append(p['name'])
        if p.get('majors'): parts.extend(p['majors'])
        if p.get('education'): parts.append(p['education'])
        if p.get('city'): parts.append(p['city'])
        if p.get('notes'): parts.append(p['notes'])
    return '\n'.join(parts)


def schedule_enabled():
    value=os.environ.get('JOB_RADAR_SCHEDULE_ENABLED','')
    return value.strip().lower() in {'1','true','yes','on'}


def block_applies_to_runner(s_info, s_def, explicit_runner=None):
    """Return True when a recorded host cooldown belongs to the current runner egress."""
    if explicit_runner is None:
        explicit_runner = (os.environ.get('JOB_RADAR_RUNNER') or '').strip().lower()
    if not explicit_runner:
        return True
    prior_runner = (s_info.get('blocked_runner') or '').strip().lower()
    if not prior_runner:
        prior_runner = 'nas' if (s_def and s_def.get('adapter') == 'sdei') else 'cloud'
    return prior_runner == explicit_runner


def _attach_queue_stats(
    status,
    prior_pending_urls,
    final_pending,
    expired_pruned_urls=(),
    fetched_urls=(),
    reused_urls=(),
    cache_dequeued_urls=(),
):
    final_pending = list(final_pending or [])
    final_pending_urls = {i['url'] for i in final_pending if i.get('url')}
    drained_urls = prior_pending_urls - final_pending_urls
    fetched_set = drained_urls & set(fetched_urls or ())
    reused_set = (drained_urls - fetched_set) & set(reused_urls or ())
    cache_set = (drained_urls - fetched_set - reused_set) & set(cache_dequeued_urls or ())
    expired_set = (drained_urls - fetched_set - reused_set - cache_set) & set(expired_pruned_urls or ())
    fetched = len(fetched_set)
    reused = len(reused_set)
    cache_dequeued = len(cache_set)
    expired_pruned = len(expired_set)
    completed = fetched + reused
    status.update(summarize_pending_queue(final_pending))
    status['pending_before'] = len(prior_pending_urls)
    status['pending_added'] = len(final_pending_urls - prior_pending_urls)
    status['pending_completed'] = completed
    status['pending_completed_fetched'] = fetched
    status['pending_completed_reused'] = reused
    status['pending_cache_dequeued'] = cache_dequeued
    status['pending_expired_pruned'] = expired_pruned
    status['pending_drained'] = len(drained_urls)


def _sync_source_pending_from_state(source, pending_map):
    if not isinstance(pending_map, dict):
        return source
    sid = source.get('id')
    if not sid:
        return source
    queue = pending_map.get(sid, [])
    if not isinstance(queue, list):
        return source
    row = dict(source)
    row.update(summarize_pending_queue(queue))
    return row


_ATS_TEST_RECORD_RE = re.compile(r'仅供测试使用|^测试(?:专业公司|岗位|职位)$')
_SEARCH_HOT_SHARD_BYTES = 512 * 1024


def _parse_snapshot_now(value, fallback):
    raw = str(value or '').strip()
    if raw:
        try:
            parsed = dt.datetime.fromisoformat(raw.replace('Z', '+00:00'))
            return parsed.astimezone(TZ) if parsed.tzinfo else parsed.replace(tzinfo=TZ)
        except ValueError:
            pass
    return fallback


def _is_search_job_expired(job, snapshot_now_dt):
    """Mirror lib/jobs.ts:isExpired(job, now) so active/expired search shards align cleanly."""
    is_talk = job.get('kind') == '宣讲会' or str(job.get('source_id') or '').endswith('-talks')
    talk_event = job.get('talk_event')
    if is_talk and isinstance(talk_event, dict) and talk_event.get('status') == 'cancelled':
        return True
    if job.get('listing_status') == 'withdrawn':
        return True
    if (_ATS_TEST_RECORD_RE.search(str(job.get('company') or '').strip()) or
            _ATS_TEST_RECORD_RE.search(str(job.get('title') or '').strip())):
        return True
    dl = str(job.get('deadline') or '').strip()
    if dl:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', dl):
            try:
                y, m, d = (int(part) for part in dl.split('-'))
                dl_dt = dt.datetime(y, m, d, 23, 59, 59, 999000, tzinfo=TZ)
                return dl_dt < snapshot_now_dt
            except ValueError:
                return False
        try:
            parsed = dt.datetime.fromisoformat(dl.replace('Z', '+00:00'))
            dl_dt = parsed.astimezone(TZ) if parsed.tzinfo else parsed.replace(tzinfo=TZ)
            return dl_dt < snapshot_now_dt
        except ValueError:
            return False
    return False


def _recent_search_months(snapshot_now_dt, count=6):
    y, m = snapshot_now_dt.year, snapshot_now_dt.month
    months = set()
    for _ in range(count):
        months.add(f'{y:04d}-{m:02d}')
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    return months


def _search_bucket_key(job, recent_months, *, monthly_recent=True):
    raw = str(job.get('published_at') or job.get('first_seen_at') or job.get('updated_at') or '').strip()
    match = re.match(r'^(\d{4})-(\d{2})', raw)
    if not match:
        return 'undated'
    ym = f'{match.group(1)}-{match.group(2)}'
    if monthly_recent and ym in recent_months:
        return ym
    return match.group(1)


def _search_entry_bytes(job_id, text):
    return len(json.dumps([job_id, text], ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 2


def _stable_hash_slot(key, bucket_count):
    return int(hashlib.sha256(str(key or '').encode('utf-8')).hexdigest()[:8], 16) % bucket_count


def partition_search_shards(
    public_jobs,
    search_texts,
    snapshot_now_dt,
    chunks_fn,
    *,
    chunk_bytes=4 * 1024 * 1024,
    hot_bytes=_SEARCH_HOT_SHARD_BYTES,
):
    """Partition full-text search entries into active-first, source-grouped stable shards.

    - Active and expired opportunities never share a shard, letting default searches
      (showExpired=false) skip expired shards completely.
    - Recent 6 months get monthly buckets and older dates get yearly buckets, keeping
      shard count compact (~15-20 active, ~5-8 expired) while keeping historical shard
      hashes immutable across daily publishes.
    - Within each bucket, entries are sorted deterministically by (source_id, company, id)
      so identical employers/sources sit adjacent inside gzip/Brotli sliding windows.
    """
    if not public_jobs:
        return []
    curr_month = f'{snapshot_now_dt.year:04d}-{snapshot_now_dt.month:02d}'
    recent_months = _recent_search_months(snapshot_now_dt, 6)
    target_bytes = max(1024, int(chunk_bytes * 0.875))

    active_jobs = []
    expired_jobs = []
    for job in public_jobs:
        if _is_search_job_expired(job, snapshot_now_dt):
            expired_jobs.append(job)
        else:
            active_jobs.append(job)

    def sort_key(job):
        return (str(job.get('source_id') or ''), str(job.get('company') or ''), str(job['id']))

    def emit_group(group_jobs, *, group_recent_months, peel_hot):
        if not group_jobs:
            return []
        hot_rows = []
        bucket_map = {}
        total_group_bytes = sum(_search_entry_bytes(j['id'], search_texts[j['id']]) for j in group_jobs)
        enable_hot = peel_hot and total_group_bytes > hot_bytes * 2
        hot_size = 32
        for job in group_jobs:
            bkey = _search_bucket_key(job, group_recent_months, monthly_recent=bool(group_recent_months))
            if enable_hot and bkey == curr_month:
                eb = _search_entry_bytes(job['id'], search_texts[job['id']])
                if not hot_rows or hot_size + eb <= hot_bytes:
                    hot_rows.append(job)
                    hot_size += eb
                    continue
            bucket_map.setdefault(bkey, []).append(job)

        out_batches = []
        if hot_rows:
            hot_rows.sort(key=sort_key)
            for batch in chunks_fn([[j['id'], search_texts[j['id']]] for j in hot_rows]):
                out_batches.append(batch)

        dated_keys = sorted((k for k in bucket_map if k != 'undated'), reverse=True)
        if 'undated' in bucket_map:
            dated_keys.append('undated')

        for bkey in dated_keys:
            rows = bucket_map[bkey]
            rows.sort(key=sort_key)
            bucket_bytes = 32 + sum(_search_entry_bytes(j['id'], search_texts[j['id']]) for j in rows)
            if bucket_bytes <= chunk_bytes:
                for batch in chunks_fn([[j['id'], search_texts[j['id']]] for j in rows]):
                    out_batches.append(batch)
                continue
            raw_sub = max(2, (bucket_bytes + target_bytes - 1) // target_bytes)
            sub_count = 1
            while sub_count < raw_sub:
                sub_count *= 2
            subs = [[] for _ in range(sub_count)]
            for job in rows:
                source_key = str(job.get('source_id') or '') or str(job['id'])
                subs[_stable_hash_slot(source_key, sub_count)].append(job)
            for sub in subs:
                if not sub:
                    continue
                for batch in chunks_fn([[j['id'], search_texts[j['id']]] for j in sub]):
                    out_batches.append(batch)
        return out_batches

    active_batches = emit_group(active_jobs, group_recent_months=recent_months, peel_hot=True)
    # Expired jobs isolate current month vs historical years so daily expirations never churn old years
    expired_batches = emit_group(expired_jobs, group_recent_months={curr_month}, peel_hot=False)
    return active_batches + expired_batches


def export_snapshot(state, public_dir, days=180, changes=None):
    """Publish the index last; immutable assets cannot mix across refreshes."""
    from snapshot_assets import chunks, CHUNK_BYTES, MAX_ASSET_BYTES, FIRST_INDEX_BYTES, DETAIL_TARGET_BYTES, prune_unused_job_assets
    try:
        from build_radar_sqlite import shanghai_day as sqlite_shanghai_day, sort_jobs_by_newest
    except ImportError:
        from scripts.build_radar_sqlite import shanghai_day as sqlite_shanghai_day, sort_jobs_by_newest
    jobs=repair_sdu_urls(state['jobs'])
    eligible = [j for j in jobs.values() if publishable_job(j)]
    snap_day = sqlite_shanghai_day(state.get('last_run_at')) or dt.datetime.now(TZ).date().isoformat()
    repairs = Counter()
    now = dt.datetime.now(TZ)
    checks = {k: v for k, v in job_links.load_checks().items()
              if now - dt.datetime.fromisoformat(v['at']) <= dt.timedelta(days=7)}
    public_jobs=sort_jobs_by_newest(deduplicate([public_record(j, repairs) for j in eligible], checks), snap_day)
    link_quality = job_links.apply_checks(public_jobs, checks, now)
    link_quality.update(repaired=sum(repairs.values()), repaired_by_source=dict(repairs))
    attach_talk_events(public_jobs)
    assets=public_dir/'job-assets'
    assets.mkdir(parents=True,exist_ok=True)
    def encode(payload):
        return json.dumps(payload,ensure_ascii=False,separators=(',',':'),sort_keys=True).encode('utf-8')
    def encode_ordered(payload):
        return json.dumps(payload,ensure_ascii=False,separators=(',',':'),sort_keys=False).encode('utf-8')
    def write_asset(prefix, content):
        if len(content) > MAX_ASSET_BYTES:
            raise ValueError(f'Generated {prefix} asset exceeds 25 MiB; publication stopped')
        name=prefix+'-'+hashlib.sha256(content).hexdigest()[:20]+'.json'
        target=assets/name
        if not target.exists(): target.write_bytes(content)
        return '/job-assets/'+name
    def asset(prefix, payload):
        return write_asset(prefix, encode(payload))

    detail_shards = {}
    def write_details(key, rows):
        content = encode({'schema_version':1, 'jobs':rows})
        if len(content) > DETAIL_TARGET_BYTES:
            if len(key) == 2:
                largest = max(rows, key=lambda jid: len(encode(rows[jid])))
                print(f'::warning::detail-{key} {len(content)/1048576:.2f} MiB, '
                      f'largest job {largest} {len(encode(rows[largest]))/1048576:.2f} MiB', flush=True)
            if len(rows) > 1 and all(len(jid) > len(key) for jid in rows):
                parts = {}
                for jid, row in rows.items():
                    parts.setdefault(jid[:len(key)+1], {})[jid] = row
                for child, group in parts.items():
                    write_details(child, group)
                return
        detail_shards[key] = write_asset('detail-'+key, content)
    shards={}
    for job in public_jobs:
        shards.setdefault(job['id'][:2],{})[job['id']]=job
    for key, rows in shards.items():
        write_details(key, rows)
    snapshot_now_dt = _parse_snapshot_now(state.get('last_run_at'), now)
    search_texts = {j['id']: build_search_text(j) for j in public_jobs}
    search_chunks = partition_search_shards(
        public_jobs,
        search_texts,
        snapshot_now_dt,
        chunks,
        chunk_bytes=CHUNK_BYTES,
    )
    search_shards = [write_asset('search', encode_ordered({'jobs': dict(batch)})) for batch in search_chunks]
    search_url = search_shards[0] if search_shards else asset('search', {'jobs': {}})
    snapshot={'schema_version':2,'generated_at':state['last_run_at'],
              'last_success_at':max((j['last_verified_at'] for j in jobs.values() if j.get('last_verified_at')),default=None),
              'schedule_enabled':schedule_enabled(),'raw_records':len(eligible),
              'withheld_records':len(jobs)-len(eligible),
              'duplicates_merged':len(eligible)-len(public_jobs),'coverage_days':days,'cities':CITIES,
              'detail_shards':detail_shards,'search_url':search_url,
              'jobs':[public_summary(j) for j in public_jobs],
              'sources':[public_calendar_source(_sync_source_pending_from_state(source, state.get('pending'))) for source in state['sources'].values()],
              'changes':changes or {},'projection_version':1,'link_quality':link_quality}
    from city_coverage import build_city_coverage
    snapshot['coverage_url'] = asset('coverage', build_city_coverage(dict(snapshot, jobs=public_jobs)))
    if len(search_shards) > 1:
        snapshot['search_shards']=search_shards[1:]
    # A small first shard lets the browser preview recent opportunities quickly;
    # subsequent shards keep the existing throughput-friendly size. No rows or
    # filter/search facts are discarded to make the preview smaller.
    batches=list(chunks(snapshot['jobs'], first_budget=FIRST_INDEX_BYTES))
    disk_snapshot=snapshot
    if len(batches) > 1:
        snapshot['schema_version']=3
        snapshot['index_count']=len(snapshot['jobs'])
        snapshot['index_shards']=[asset('index',{'jobs':batch}) for batch in batches]
        disk_snapshot=dict(snapshot,jobs=[])
    if len(json.dumps(disk_snapshot,ensure_ascii=False,separators=(',',':')).encode('utf-8')) > MAX_ASSET_BYTES:
        raise ValueError('Snapshot metadata exceeds 25 MiB; publication stopped')
    atomic_json(public_dir/'jobs.json',disk_snapshot,pretty=False,sort_keys=True)
    atomic_json(public_dir/'snapshot-manifest.json', {
        'schema_version': 1, 'generated_at': snapshot['generated_at'],
        'raw_records': len(eligible),
        'index_sha256': hashlib.sha256((public_dir/'jobs.json').read_bytes()).hexdigest(),
    }, pretty=False)
    prune_unused_job_assets(public_dir, disk_snapshot)
    return snapshot


PAGINATION_FIELDS = (
    'resume_page', 'list_complete', 'total_items', 'early_exit_safe',
    'completed_history_days', 'target_history_days', 'patrol_page',
    'last_full_scan_at', 'last_patrol_at', 'coverage_warning', 'patrol_turn', 'last_list_read_at',
    'last_execution_at', 'consecutive_list_failures', 'source_retry_after', 'head_scan_at', 'head_discovered',
    'head_scan_pages', 'head_scan_parsed', 'last_backfill_attempt_at'
)


def run(args):
    worker_budget = getattr(args, 'worker_budget', 0)
    detail_cutoff = time.monotonic() + worker_budget - 6 if worker_budget else None
    data_dir=Path(getattr(args,'data_dir','') or (ROOT/'data')).expanduser()
    data_dir.mkdir(parents=True,exist_ok=True)
    collector_runtime.configure_shared_pacing(getattr(args, 'rate_state', None))
    sdei_session_dir = getattr(args, 'sdei_session_dir', '') or ''
    if sdei_session_dir or _sdei_session_dir is not None:
        configure_sdei_session_dir(sdei_session_dir)
    else:
        _sdei_run_code_500_ids.clear()
    public_dir=Path(getattr(args,'public_dir','') or (ROOT/'public')).expanduser()
    public_dir.mkdir(parents=True,exist_ok=True)
    path=data_dir/'state.json'
    previous=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'jobs':{},'sources':{}}
    previous['jobs'] = repair_sdu_urls(previous['jobs'])
    initial_jobs = dict(previous['jobs'])
    queues = dict(previous.get('pending', {}))
    journal = data_dir / 'progress.jsonl'
    journal.write_text('', encoding='utf-8')
    def persist_job(job, item, verified=True, terminal=False, reused=False):
        with journal.open('a', encoding='utf-8') as handle:
            handle.write(json.dumps({
                'job': job, 'url': item['url'], 'verified': verified,
                'terminal': terminal, 'reused': reused,
            }, ensure_ascii=False) + '\n')
    sdei_reuse_cache = None
    reuse_cache_arg = getattr(args, 'sdei_reuse_cache', '') or ''
    if reuse_cache_arg:
        reuse_cache_path = Path(reuse_cache_arg)
        if reuse_cache_path.exists():
            try:
                sdei_reuse_cache = json.loads(reuse_cache_path.read_text(encoding='utf-8'))
            except Exception:
                sdei_reuse_cache = None
    now=dt.datetime.now(TZ).isoformat(timespec='seconds')
    cutoff=(dt.datetime.now(TZ)-dt.timedelta(days=args.days)).date().isoformat()
    incoming=[]
    head_only = bool(getattr(args, 'head_only', False))
    drain_queue_only = bool(getattr(args, 'drain_queue_only', False)) and not head_only
    from collection_plan import retry_due, defer_detail, prioritize_details, listing_signature
    sources=dict(previous['sources'])
    source_filter = set(filter(None, (getattr(args, 'sources', '') or '').split(',')))
    source_pack = getattr(args, 'source_pack', '') or ''
    if source_pack:
        pack_source_ids = set(source_pack_ids(source_pack))
        if source_filter and source_filter != pack_source_ids:
            raise ValueError('--sources and --source-pack select different source sets')
        source_filter = pack_source_ids
    deep_scan_arg = getattr(args, 'deep_scan', None)
    if deep_scan_arg is True:
        is_deep_scan = True
    elif deep_scan_arg is False:
        is_deep_scan = False
    else:
        is_deep_scan = False  # history is continued by cursors, not Sunday fan-out
    active_sdei_schools, sdei_group = get_active_sdei_schools(
        now_dt=dt.datetime.now(TZ),
        force_group=getattr(args, 'sdei_group', None),
        deep_scan=is_deep_scan
    )
    schools_with_new_announcements = set()
    explicit_runner = (os.environ.get('JOB_RADAR_RUNNER') or '').strip().lower()
    current_runner = explicit_runner or 'cloud'

    host_blocked_until: dict[str, str] = {}
    for s_id, s_info in previous.get('sources', {}).items():
        b_until = s_info.get('blocked_until')
        if b_until:
            s_def = next((s for s in SOURCES if s['id'] == s_id), None)
            if s_def and block_applies_to_runner(s_info, s_def, explicit_runner):
                s_host = urllib.parse.urlsplit(s_def['url']).netloc
                if s_host not in host_blocked_until or b_until > host_blocked_until[s_host]:
                    host_blocked_until[s_host] = b_until

    for source in SOURCES:
        if source_filter and source['id'] not in source_filter: continue
        source = {k: v for k, v in source.items() if not k.startswith('_')}
        source_started = time.monotonic()
        now=dt.datetime.now(TZ).isoformat(timespec='seconds')
        inventory_complete = False
        inventory_ids = set()
        is_active_listing_source = source.get('adapter') in _ACTIVE_LISTING_ADAPTERS
        if source['id']=='nankai' and args.nankai_area:
            source['url']=f'https://career.nankai.edu.cn/correcruit/index/sel_area/{args.nankai_area}.html'
        prior_source = previous.get('sources', {}).get(source['id'], {})
        old_pending = {i['url']: i for i in queues.get(source['id'], []) if i.get('url')}
        prior_pending_urls = set(old_pending)
        # Confirm persistent missing links once more, even if the old queue
        # deferred them for days. Other failures keep their normal backoff.
        is_jinan_aggregator = source['id'] == 'jinan' or source.get('adapter') == 'jinan_cms'
        confirm_missing = set()
        if is_jinan_aggregator:
            confirm_missing = {
                err['url'] for err in prior_source.get('errors', [])
                if err.get('url') in old_pending and str(err.get('reason', '')).startswith(('HTTP Error 404:', 'HTTP Error 410:'))
                and old_pending[err['url']].get('detail_failures', 0) >= 2
            }
        expired_pruned_urls = set()
        fetched_urls = set()
        reused_urls = set()
        cache_dequeued_urls = set()
        status=dict(source,last_attempt_at=now,last_success_at=prior_source.get('last_success_at'),pages=0,discovered=0,parsed=0,cached=0,probed=0,detail_attempted=0,detail_failed=0,detail_skipped=0,errors=[],status='ok',coverage='近期分页，非全量历史')
        for field in PAGINATION_FIELDS:
            if field in prior_source:
                status[field] = prior_source[field]
        host = urllib.parse.urlsplit(source['url']).netloc
        own_block = prior_source.get('blocked_until') if block_applies_to_runner(prior_source, source, explicit_runner) else None
        candidate_blocks = [t for t in (own_block, host_blocked_until.get(host)) if t]
        prior_blocked = max(candidate_blocks) if candidate_blocks else None
        if prior_blocked:
            try:
                blocked_dt = dt.datetime.fromisoformat(prior_blocked)
                if blocked_dt > dt.datetime.now(TZ):
                    status['status'] = 'blocked'
                    status['blocked_until'] = prior_blocked
                    status['blocked_runner'] = current_runner
                    status['coverage'] = f'上游安全策略拦截(HTTP 403/420)；持续冷却至 {prior_blocked[:19]}，保留历史记录'
                    if 'total_items' in prior_source:
                        status['total_items'] = prior_source['total_items']
                    status['elapsed_seconds'] = round(time.monotonic() - source_started, 2)
                    _attach_queue_stats(status, prior_pending_urls, queues.get(source['id'], []))
                    sources[source['id']] = status
                    print(source['id'], 'blocked (cooling down until', prior_blocked[:19] + ')', flush=True)
                    continue
            except Exception:
                pass
        if source.get('adapter') == 'sdei':
            school = source['school']
            channel = source['channel']
            is_single_explicit_source = bool(source_filter and source_filter == {source['id']})
            if not is_single_explicit_source and not drain_queue_only:
                if school not in active_sdei_schools:
                    pos_id = f'{school}-positions'
                    pos_prior = previous.get('sources', {}).get(pos_id, {})
                    pos_last_succ = pos_prior.get('last_success_at')
                    pos_needs_catchup = (
                        pos_prior.get('list_complete') is False or
                        pos_prior.get('status') in {'failed', 'partial'} or
                        bool(pos_prior.get('errors')) or
                        not pos_last_succ or
                        (dt.datetime.now(TZ) - dt.datetime.fromisoformat(pos_last_succ)).total_seconds() > 96 * 3600
                    )
                    if not (channel == 'positions' and pos_needs_catchup):
                        status['status'] = 'deferred'
                        status['coverage'] = f'高校4组轮转排期本轮休眠（当前活跃：第{sdei_group}组），保留历史数据'
                        if 'total_items' in prior_source:
                            status['total_items'] = prior_source['total_items']
                        if 'blocked_until' in prior_source:
                            status['blocked_until'] = prior_source['blocked_until']
                        status['elapsed_seconds'] = round(time.monotonic() - source_started, 2)
                        _attach_queue_stats(status, prior_pending_urls, queues.get(source['id'], []))
                        sources[source['id']] = status
                        print(source['id'], 'deferred 0 0', flush=True)
                        continue
        list_fetch = fetch
        if current_runner == 'nas' and source['id'] in {'upc', 'upc-talks-public'}:
            list_fetch = upc_nas_reader(status)
        try:
            api_adapters = {
                'sdei', 'sdei_news', 'offerjack', 'upc', 'jinan_cms',
                'sdu_jobs', 'sdu_talks', 'bysjy_talks', 'bysjy_jobs',
                'js91_talks', 'tongji_talks', 'scu_talks',
            } | _ACTIVE_LISTING_ADAPTERS
            if not drain_queue_only:
                if source.get('adapter') == 'jysd_talks':
                    calendar_robots = check_jysd_robots(fetch, source, DEFAULT_USER_AGENT)
                if source.get('adapter') == 'scu_talks':
                    calendar_robots = check_scu_robots(fetch, source, DEFAULT_USER_AGENT)
                if source.get('adapter') == 'public_home_calendar':
                    calendar_robots = check_home_calendar_robots(list_fetch, source, DEFAULT_USER_AGENT)
            first, sdnu_options = '', {}
            if not drain_queue_only and source.get('adapter') not in api_adapters:
                if source.get('adapter') == 'sdnu_graduate':
                    first, sdnu_options = school_list_document(source['url'], current_runner)
                    status['list_route'] = 'runner-proxy' if sdnu_options else 'direct'
                elif source['id'] == 'nankai':
                    first = fetch(source['url'], timeout=6, retries=0)
                elif source.get('legacy_tls'):
                    first = list_fetch(source['url'], legacy_tls=True)
                else:
                    first = list_fetch(source['url'])
            if not drain_queue_only and not source.get('adapter') and source['id'] not in {'nankai','sdu'}: query,endpoint=gov_query(first)
            # Bind new links to old IDs before calendar, cache and queue lookup.
            if source['id'] in {'sdu', 'sdu-talks'}:
                sdu_records = {sdu_record_id(j['source_url']): j for j in previous['jobs'].values()
                               if j.get('source_id') == source['id']}
            known=set()
            items=[]
            list_complete = False
            is_offerjack=source.get('adapter')=='offerjack'
            is_active_listing_source=source.get('adapter') in _ACTIVE_LISTING_ADAPTERS
            offerjack_cities=([args.target_city] if args.target_city else collection_cities()) if is_offerjack else []
            offerjack_query_limit=(getattr(args,'offerjack_pages',0) or 1000) if is_offerjack else 0
            page_budget=0 if drain_queue_only else (offerjack_query_limit*len(offerjack_cities) if is_offerjack else args.pages)
            if source.get('adapter') == 'hotjob_jobs' and not drain_queue_only:
                page_budget = max(page_budget, 25)
            if source['id'] == 'nankai':
                page_budget = min(page_budget, 2)  # newest page + one resumed page; reserve detail time
            if head_only:
                page_budget = 2 if source.get('channel') in {'announcements', 'talks'} else 1
            if source.get('channel') == 'talks':
                page_budget = min(page_budget, 2)
            # When a positions source already carries a heavy due detail backlog
            # (>=40), cap backfill list pagination to page 1 so we keep newest
            # postings fresh while spending the bounded source budget draining
            # existing details instead of piling +20 older rows every run.
            due_backlog = (
                sum(
                    1 for q in queues.get(source['id'], [])
                    if not args.refresh_hours or retry_due(q, dt.datetime.now(TZ))
                )
                if (source.get('channel') == 'positions' or source['id'] == 'sdei-news') and not head_only and not is_deep_scan
                else 0
            )
            # Keep reading the latest page. Alternate with normal history scans
            # on the provincial feed so a persistent backlog cannot stop paging.
            news = source['id'] == 'sdei-news'
            drain_backlog = (not drain_queue_only and due_backlog >= (30 if news else 40)
                             and not (news and prior_source.get('backlog_pass')))
            if news:
                status['backlog_pass'] = drain_backlog
            if drain_backlog:
                page_budget = 1
            offerjack_city_index=0
            offerjack_page=1
            offerjack_limited=False
            # Independent numbered announcement/calendar lists can resume.
            # Live inventories need a complete single-run view for withdrawal
            # detection; OfferJack has cities.
            resumable = (source.get('adapter') in {'sdei', 'sdei_news', 'upc', 'jinan_cms', 'official_bank', 'qdhrss', 'wondercv',
                                                 'sdu_jobs', 'nankai_talks', 'pku_talks', 'bysjy_talks', 'bysjy_jobs', 'js91_talks', 'tongji_talks', 'jysd_talks', 'scu_talks'}
                         or source['id'] in {'nankai', 'jinan'})
            # BYSJY exposes only a look-ahead row, not an exact last-page number.
            # Its first-page "total=2" must never reset a deeper saved cursor.
            exact_page_count = source.get('adapter') not in {'bysjy_talks', 'bysjy_jobs'}
            # Target historical window
            target_history_days = max(args.days, getattr(args, 'history_days', 180)) if resumable else args.days
            cutoff = (dt.datetime.now(TZ) - dt.timedelta(days=target_history_days)).date().isoformat()
            status['target_history_days'] = target_history_days

            prior_completed = prior_source.get('completed_history_days')
            is_history_complete = (prior_completed is not None and int(prior_completed) >= target_history_days)
            prev_complete = (prior_source.get('list_complete') is True) and is_history_complete

            last_patrol = prior_source.get('last_patrol_at')
            is_patrol_due = False
            if is_history_complete:
                if last_patrol:
                    try:
                        is_patrol_due = (dt.datetime.now(TZ) - dt.datetime.fromisoformat(last_patrol)).total_seconds() > 72 * 3600
                    except Exception:
                        is_patrol_due = True
                else:
                    is_patrol_due = True

            resume_page = max(2, int(prior_source.get('resume_page') or 2)) if resumable else 2
            patrol_page = max(2, int(prior_source.get('patrol_page') or 2))
            resumed_tail = resumable and not is_history_complete and (resume_page > 2 or
                (page_budget == 1 and int(prior_source.get('resume_page') or 1) > 1))
            patrol_turn = bool(prior_source.get('patrol_turn'))
            deep_patrolled = False
            total = 0
            status['list_complete'] = False
            if source.get('adapter') == 'hotjob_jobs':
                hotjob_pages = hotjob_inventory(source, status)
            for slot in range(1,page_budget+1):
                if head_only:
                    page = slot
                elif drain_backlog:
                    page = 1
                elif resumable:
                    if slot == 1:
                        if page_budget > 1:
                            page = 1
                        elif not is_history_complete:
                            page = int(prior_source.get('resume_page') or 1)
                        else:
                            page = patrol_page if ((is_patrol_due or is_deep_scan) and patrol_turn) else 1
                    else:
                        cursor = resume_page if not is_history_complete else patrol_page
                        page = cursor + (slot - 2 if page_budget > 1 else 0)
                else:
                    page = slot
                if resumable and not head_only and not drain_backlog and not is_history_complete:
                    status['resume_page'] = resume_page if page == 1 else page
                try:
                    if is_offerjack:
                        if offerjack_city_index>=len(offerjack_cities):
                            status['coverage']='已查询全部配置城市的公开首屏'
                            break
                        offerjack_city=offerjack_cities[offerjack_city_index]
                        try:
                            found,total=offerjack_list(offerjack_page,offerjack_city)
                        except PublicPaginationLimit as exc:
                            if offerjack_page==1: raise
                            offerjack_limited=True
                            offerjack_query_limit=1
                            if not status['errors']:
                                status['errors'].append({'url':'https://www.offerjack.cn/','reason':str(exc)[:200]})
                            offerjack_city_index+=1
                            offerjack_page=1
                            continue
                        page_number=offerjack_page
                    elif source.get('adapter') in {'sdu_jobs', 'sdu_talks'}:
                        talks = source['adapter'] == 'sdu_talks'
                        sdu_path = 'recruitmentFair/ajax_frontRecruitfair' if talks else 'recruitmentinfo/ajax_frontRecruitinfo'
                        form = {'pageNo': page, 'pageSize': 15}
                        if not talks:
                            form['positionType'] = '1'
                        payload = json.loads(fetch(f'{SDU_BASE}/f/{sdu_path}', form=form, referer=source['url']))
                        found, total = sdu_page(payload, talks)
                        source['_total_items'] = payload['object']['count']
                        for item in found:
                            old = sdu_records.get(sdu_record_id(item['url']))
                            if old:
                                item.update(target_id=old['id'], identity=old.get('identity') or old['source_url'])
                    elif source.get('adapter')=='sdnu_graduate':
                        found, total = sdnu_graduate_list(first, source['url']), 2
                    elif source.get('adapter')=='nankai_talks':
                        page_url = source['url'] if page == 1 else f'https://career.nankai.edu.cn/recruitment/index2/p/{page}.html'
                        found, total = nankai_calendar(first if page == 1 else fetch(page_url), source['url'])
                    elif source.get('adapter')=='pku_talks':
                        payload = json.loads(fetch('https://scc.pku.edu.cn/f/recruitmentFair/ajax_frontRecruitfair',
                            form={'pageNo': page, 'pageSize': 20, 'fairType': 1}, referer=source['url']))
                        found, total = pku_calendar(payload, source['url'])
                    elif source.get('adapter')=='tongji_talks':
                        payload = json.loads(fetch('https://tj91.tongji.edu.cn/f/recruitmentFair/ajax_frontRecruitfair',
                            form={'pageNo': page, 'pageSize': 20, 'fairType': ''}, referer=source['url']))
                        found, total = tongji_calendar(payload, source['url'])
                        source['_total_items'] = payload['object']['count']
                    elif source.get('adapter')=='jysd_talks':
                        page_url = source['url'] if page == 1 else f'https://job.hdu.edu.cn/teachin/index/do1/job.hdu.edu.cn/domain/hdu/page/{page}'
                        if calendar_robots and not calendar_robots.can_fetch(DEFAULT_USER_AGENT, page_url):
                            raise PermissionError('Calendar robots denies collection')
                        if page == 1:
                            try:
                                found, total = jysd_calendar(first, source)
                            except ValueError:
                                canonical = 'https://job.hdu.edu.cn/teachin/index/do1/job.hdu.edu.cn/domain/hdu'
                                alternate = None
                                if '统一身份认证平台' not in first and (not calendar_robots or calendar_robots.can_fetch(DEFAULT_USER_AGENT, canonical)):
                                    try:
                                        alternate = jysd_calendar(fetch(canonical), source)
                                    except ValueError:
                                        pass  # Both list URLs returned a shell.
                                if alternate:
                                    found, total = alternate
                                else:
                                    found = hdu_home_calendar(fetch, calendar_robots, DEFAULT_USER_AGENT, dt.datetime.now(TZ).date())
                                    total = 1
                                    source['_total_items'] = len(found)
                                    status['list_route'] = 'hdu-home-calendar'
                        else:
                            found, total = jysd_calendar(fetch(page_url), source)
                    elif source.get('adapter')=='scu_talks':
                        scu_base = 'https://jy.scu.edu.cn/index/index/employ.html'
                        offline_url = f'{scu_base}?type=1' if page == 1 else f'{scu_base}?type=1&page={page}'
                        online_url = f'{scu_base}?type=3' if page == 1 else f'{scu_base}?type=3&page={page}'
                        if calendar_robots:
                            for check_u in (offline_url, online_url):
                                if not calendar_robots.can_fetch(DEFAULT_USER_AGENT, check_u):
                                    raise PermissionError('SCU calendar robots denies collection')
                        off_items, off_total = ([], 1)
                        on_items, on_total = ([], 1)
                        side_errors = []
                        sides_attempted = 0
                        last_exc = None
                        if page == 1 or page <= status.get('_scu_offline_total', 1):
                            sides_attempted += 1
                            try:
                                off_items, off_total = scu_calendar(fetch(offline_url, referer=scu_base,
                                    request_stage='scu_offline_list'), source, mode='offline')
                                if page == 1:
                                    status['_scu_offline_total'] = off_total
                            except Exception as exc:
                                # A host-wide rejection makes the next request a
                                # local cooldown hit, hiding the actual HTTP status.
                                if getattr(exc, 'code', None) in {403, 420, 429, 483} or isinstance(exc, collector_runtime.HostPaused):
                                    raise
                                last_exc = exc
                                side_errors.append({'url': offline_url, 'reason': f'线下列表采集失败：{str(exc)[:180]}'})
                        if page == 1 or page <= status.get('_scu_online_total', 1):
                            sides_attempted += 1
                            try:
                                on_items, on_total = scu_calendar(fetch(online_url, referer=scu_base,
                                    request_stage='scu_online_list'), source, mode='online')
                                if page == 1:
                                    status['_scu_online_total'] = on_total
                            except Exception as exc:
                                if last_exc is None or not isinstance(exc, collector_runtime.HostPaused):
                                    last_exc = exc
                                side_errors.append({'url': online_url, 'reason': f'线上列表采集失败：{str(exc)[:180]}'})
                        if side_errors and len(side_errors) >= max(1, sides_attempted):
                            if page == 1:
                                raise last_exc if last_exc is not None else RuntimeError('; '.join(err['reason'] for err in side_errors))
                            status['errors'].extend(side_errors)
                            break
                        if side_errors:
                            status['errors'].extend(side_errors)
                        seen_scu = set()
                        found = []
                        for row_item in off_items + on_items:
                            if row_item['url'] not in seen_scu:
                                seen_scu.add(row_item['url'])
                                found.append(row_item)
                        total = max(status.get('_scu_offline_total', off_total), status.get('_scu_online_total', on_total))
                    elif source.get('adapter')=='public_home_calendar':
                        found, total = public_home_calendar(first, source)
                        if source['id'] == 'sjtu-campus-events' and 'xjhxx/kzxj' in first:
                            try:
                                online = sjtu_online_calendar(fetch, calendar_robots, DEFAULT_USER_AGENT)
                                found = list({i['url']: i for i in found + online}.values())
                                status['online_calendar_count'] = len(online)
                            except (OSError, ValueError, TimeoutError) as exc:
                                status['errors'].append({'url': source['url'], 'reason': f'空中宣讲列表未取得：{exc}'[:180]})
                    elif source.get('adapter')=='bysjy_talks':
                        query = urllib.parse.urlencode({'start': (page-1)*20, 'count': 21,
                            'k': '', 'address': '', 'professionals': '', 'career_type': '',
                            'type': 'inner', 'day': '', 'is_yun_career': ''})
                        payload = json.loads(fetch(urllib.parse.urljoin(source['url'], '/module/getcareers')+'?'+query,
                            referer=source['url'], extra_headers={'X-Requested-With': 'XMLHttpRequest'}))
                        rows = bysjy_calendar(payload, source)
                        found, total = rows[:20], page+1 if len(rows)>20 else page
                    elif source.get('adapter')=='bysjy_jobs':
                        found, total = bysjy_jobs_list(source, page)
                    elif source.get('adapter')=='js91_talks':
                        try:
                            payload = fetch_json_post(urllib.parse.urljoin(source['url'], '/web/wsjysc/lbxq/getXjhPageList'),
                                {'current': page, 'size': 20, 'xxxs': '', 'fbsj': '', 'ssxx': source['school_code'],
                                 'keyword': '', 'xxdm': source['school_code']}, referer=source['url'])
                        except (urllib.error.HTTPError, ValueError) as exc:
                            if isinstance(exc, urllib.error.HTTPError) and exc.code not in {405, 503}:
                                raise
                            notice = ''
                            try:
                                notice = detect_planned_maintenance(fetch(source['url'], timeout=6, retries=0))
                            except Exception:
                                notice = ''
                            if notice:
                                raise SourceMaintenance(notice) from exc
                            raise
                        found, total = js91_calendar(payload, source)
                    elif source.get('adapter')=='sdei':
                        # Fetch both calendar head pages at once. History cursors stay on 20 rows.
                        source['_calendar_head'] = head_only and source.get('channel') == 'talks'
                        found,total=sdei_list(source,page)
                    elif source.get('adapter')=='sdei_news':
                        found,total=sdei_news_list(page, source=source)
                    elif source.get('adapter')=='upc':
                        found,total=upc_list(page, read=list_fetch)
                    elif source.get('adapter')=='jinan_cms':
                        found,total=jinan_cms_list(source,page)
                    elif source.get('adapter')=='official_bank':
                        page_url=official_bank_page_url(source,page)
                        html=first if page==1 else fetch(page_url, legacy_tls=bool(source.get('legacy_tls')))
                        found,total=official_bank_list(html,source['url'],source)
                    elif source.get('adapter')=='zhiye_jobs':
                        found,total=zhiye_jobs_list(source,page)
                    elif source.get('adapter')=='zk_jobs':
                        found,total=zk_jobs_list(source,page,prior_jobs=previous['jobs'])
                    elif source.get('adapter')=='sinotruk_jobs':
                        found,total=sinotruk_jobs_list(source,page)
                    elif source.get('adapter')=='ciic_ihr_jobs':
                        found,total=ciic_ihr_jobs_list(source,page)
                    elif source.get('adapter')=='sdhsg_jobs':
                        found,total=sdhsg_jobs_list(source,page)
                    elif source.get('adapter')=='hotjob_jobs':
                        found, complete = next(hotjob_pages)
                        total = (page if complete else page + 1) if status['total_items'] else 0
                    elif source.get('adapter')=='haier_jobs':
                        found,total=haier_jobs_list(page)
                    elif source.get('adapter')=='haier_campus':
                        found,total=haier_campus_list(source,page)
                    elif source.get('adapter')=='qdhrss':
                        page_url=source['url'] if page==1 else urllib.parse.urljoin(source['url'],f'index_{page-1}.shtml')
                        html=first if page==1 else fetch(page_url)
                        found,total=qdhrss_list(html,source['url'])
                    elif source.get('adapter')=='wondercv':
                        html=first if page==1 else fetch(f'https://www.wondercv.com/xiaozhao/page/pn{page}/')
                        found,total=wonder_list(html,source['url'])
                    elif source['id']=='nankai':
                        area=f'/sel_area/{args.nankai_area}' if args.nankai_area else ''
                        html=first if page==1 else fetch(f'https://career.nankai.edu.cn/correcruit/index{area}/p/{page}.html', timeout=6, retries=0)
                        found,total=nankai_list(html,source['url'])
                    else:
                        q=dict(query,paramJson=json.dumps({'pageNo':page,'pageSize':15}))
                        html=json.loads(fetch(urllib.parse.urljoin(source['url'],endpoint)+'?'+urllib.parse.urlencode(q)))['data']['html']
                        found,total=gov_list(html,source['url'],source=source)
                    status['pages']+=1
                    if page > 1:
                        deep_patrolled = True
                    if '_total_items' in source:
                        status['total_items'] = source.pop('_total_items')
                    elif total is not None and status['pages'] == 1 and source.get('adapter') != 'hotjob_jobs':
                        status['total_items'] = total
                    if ((page_number if is_offerjack else page)==1 and not found and total!=0 and
                            not source.get('allow_empty_pages')):
                        raise ValueError('no announcement links; parser or source may have changed')
                    repeated=bool(found) and all(i.get('identity',i['url']) in known for i in found)
                    if repeated and not is_offerjack and source.get('adapter') != 'hotjob_jobs':
                        raise ValueError('pagination repeated; coverage incomplete')
                except Exception as exc:
                    if not items: raise
                    status['errors'].append({'url':source['url'],'reason':f'列表分页中断：{exc}'[:200]})
                    status['coverage']=f'已读取 {status["pages"]} 页；分页中断，保留此前发现的记录'
                    break
                if source.get('channel') == 'talks':
                    dates = [i.get('structured', {}).get('fairDate', '') for i in found]
                    status['latest_calendar_date'] = max([status.get('latest_calendar_date', '')] + [d[:10] for d in dates if d])
                    for event_item in found:
                        event_job = calendar_record(event_item, source, previous['jobs'].get(item_id(event_item)))
                        if event_job:
                            persist_job(event_job, event_item, verified=False)
                            incoming.append(event_job)
                            status['calendar_listed'] = status.get('calendar_listed', 0) + 1
                for item in found:
                    if item.get('identity',item['url']) not in known:
                        known.add(item.get('identity',item['url']))
                        if item.get('is_active_listing') or not item['published_at'] or item['published_at']>=cutoff:
                            items.append(dict(item, detail_queued_at=old_pending.get(item['url'], {}).get('detail_queued_at') or now))
                if status.get('list_route') == 'hdu-home-calendar':
                    status['coverage'] = f'宣讲列表不可用，已从杭电首页就业日历核对 {len(found)} 场；保留历史翻页进度'
                    break
                if source.get('adapter') == 'sdnu_graduate':
                    status['coverage'] = '已读取研究生校园招聘最新列表页；旧通知未追溯'
                    break
                if source.get('adapter') == 'public_home_calendar':
                    list_complete = False
                    status['coverage'] = '已读学校首页公开活动窗口；不是完整日历，窗口外安排尚未取得'
                    if 'online_calendar_count' in status:
                        status['coverage'] += f"；另读取空中宣讲首页 {status['online_calendar_count']} 场"
                    break
                if head_only or drain_backlog:
                    checkpoint_status = dict(status)
                    for field in PAGINATION_FIELDS:
                        if field in prior_source:
                            checkpoint_status[field] = prior_source[field]
                    backlog = {i['url']: i for i in queues.get(source['id'], [])}
                    backlog.update({i['url']: i for i in items})
                    atomic_json(data_dir/'checkpoint.json', {'run_at':now, 'source':checkpoint_status,
                        'pending':list(backlog.values()), 'inventory_complete':False, 'inventory_ids':[]})
                if resumable and not head_only and not drain_backlog:
                    if not is_history_complete:
                        if page == 1 and exact_page_count:
                            resume_page = min(resume_page, max(2, total))
                        status['resume_page'] = resume_page if page == 1 and page_budget > 1 else page + 1
                    else:
                        if page == 1 and exact_page_count:
                            patrol_page = min(patrol_page, max(2, total))
                        if page > 1:
                            status['patrol_page'] = page + 1
                    # Persist list discoveries before the next request. A hard
                    # timeout must not advance the cursor and lose these jobs.
                    backlog = {i['url']: i for i in queues.get(source['id'], [])}
                    backlog.update({i['url']: i for i in items})
                    atomic_json(data_dir/'checkpoint.json', {
                        'run_at':now, 'source':status, 'pending':list(backlog.values()),
                        'inventory_complete':False, 'inventory_ids':[],
                    })
                # Safe early exit for reverse-chronological feeds when all items already exist
                is_chrono_feed = source.get('adapter') in {'sdei', 'sdei_news', 'jinan_cms', 'qdhrss'} and source.get('channel') != 'talks'
                prev_ok = prior_source.get('status') == 'ok' and not prior_source.get('errors')
                prev_complete = (prior_source.get('list_complete') is True) and is_history_complete
                no_pending = not previous.get('pending', {}).get(source['id'])
                if (head_only and page == 1 and page_budget > 1 and found
                        and source.get('channel') != 'talks'
                        and source.get('adapter') not in {'sdu_talks', 'offerjack'}):
                    prev_total = prior_source.get('total_items')
                    curr_total = status.get('total_items') if status.get('total_items') is not None else total
                    total_unchanged = (prev_total is None or curr_total is None or curr_total <= prev_total)
                    def _head_item_unchanged(it):
                        old_row = previous['jobs'].get(item_id(it))
                        if not old_row:
                            return False
                        if old_row.get('title') != it.get('title') or old_row.get('published_at') != it.get('published_at'):
                            return False
                        if not publishable_job(old_row) or old_row.get('classification_note', '').startswith('仅核实'):
                            return False
                        sig = listing_signature(it)
                        if sig and old_row.get('listing_signature') and old_row.get('listing_signature') != sig:
                            return False
                        if 'inline_html' in it and not requires_position_detail(it):
                            fp = inline_announcement_fingerprint(it, source)
                            if fp and old_row.get('inline_announcement_fingerprint') and old_row.get('inline_announcement_fingerprint') != fp:
                                return False
                        return True
                    if total_unchanged and all(_head_item_unchanged(i) for i in found):
                        status['early_exit'] = True
                        break
                if (is_chrono_feed and not is_deep_scan and not is_patrol_due and found and page == 1
                        and prev_ok and prev_complete and no_pending
                        and not resumed_tail
                        and prior_source.get('early_exit_safe', True)):
                    source_known = [j for j in previous['jobs'].values() if j.get('source_id') == source['id']]
                    prev_total = prior_source.get('total_items')
                    if prev_total is not None and source_known:
                        all_found_exist = all(item_id(i) in previous['jobs'] for i in found)
                        max_known_date = max((j.get('published_at') or '') for j in source_known)
                        max_page_date = max((i.get('published_at') or '') for i in found)
                        not_newer = (max_page_date <= max_known_date) if (max_known_date and max_page_date) else True
                        curr_total = status.get('total_items') if status.get('total_items') is not None else total
                        total_not_increased = (curr_total <= prev_total)
                        if all_found_exist and not_newer and total_not_increased:
                            status['coverage'] = '首屏公告已全量覆盖且无新发布，安全早停'
                            status['early_exit'] = True
                            list_complete = True
                            break
                if is_offerjack:
                    if offerjack_page>=min(total,offerjack_query_limit):
                        if total>offerjack_query_limit:
                            offerjack_limited=True
                        offerjack_city_index+=1
                        offerjack_page=1
                    elif found and all(i['published_at'] and i['published_at']<cutoff for i in found):
                        offerjack_city_index+=1
                        offerjack_page=1
                    else:
                        offerjack_page+=1
                    if offerjack_city_index>=len(offerjack_cities):
                        status['coverage']='已查询全部配置城市的公开首屏'
                        break
                    continue
                if source.get('_calendar_head') and len(found) >= 40 and page < total:
                    break
                if page>=total:
                    inventory_complete = True
                    list_complete = True
                    status['coverage']=('已读取官网当前全部在架岗位' if is_active_listing_source else
                                        '已读至来源列表末页（保留所选时间范围）')
                    if source.get('bank_type') in {'psbc', 'bankoftianjin'} and total == 0:
                        status['coverage'] = '官网本栏目当前没有公告，已保留历史记录'
                    elif is_active_listing_source and total == 0:
                        status['coverage'] = '官网当前暂无在招岗位，已保留历史记录'
                    if resumable:
                        status['completed_history_days'] = target_history_days
                        status['last_full_scan_at'] = now
                        status['last_patrol_at'] = now
                        status['resume_page'] = 1
                        status['patrol_page'] = 2
                    break
                if (found and not any(i.get('is_active_listing') for i in found) and
                        all(i['published_at'] and i['published_at']<cutoff for i in found)):
                    list_complete = True
                    status['coverage']=f'已读至 {target_history_days} 天前；更早公告未读取'
                    if resumable:
                        status['completed_history_days'] = target_history_days
                        status['last_full_scan_at'] = now
                        status['last_patrol_at'] = now
                        status['resume_page'] = 1
                        status['patrol_page'] = 2
                    break
            else:
                list_complete = False
                if drain_backlog:
                    status['coverage'] = f'优先消化积压详情（待采 {due_backlog} 条），本轮仅刷新首屏并集中补齐详情'
                else:
                    status['coverage']=(f'已读取前 {page_budget} 页；官网仍有在架岗位未读取'
                                        if is_active_listing_source else
                                        f'最近 {page_budget} 页；仍有更早公告未读取')
                if resumable and not head_only and source.get('channel') == 'talks':
                    next_page = status.get('patrol_page') if is_history_complete else status.get('resume_page')
                    status['coverage'] = f'本轮读取 {status["pages"]} 页；下轮继续第 {next_page or 2} 页，尚未完成本轮列表巡查'
            if status['errors']:
                list_complete = False
                if source.get('adapter') == 'scu_talks':
                    status['coverage'] = '部分列表采集失败，已保留成功侧场次与历史记录'
                if is_patrol_due:
                    status['coverage_warning'] = '深页巡查已超72小时目标，且本轮因错误未能完全完成'
            elif is_patrol_due and is_history_complete:
                if deep_patrolled:
                    status['last_patrol_at'] = now
                    if status.get('patrol_page', 2) > total:
                        status['patrol_page'] = 2
            status['list_complete'] = list_complete
            if drain_queue_only:
                for field in PAGINATION_FIELDS:
                    if field in prior_source:
                        status[field] = prior_source[field]
                status['drain_queue_only'] = True
                status['coverage'] = f'直奔待采队列补齐详情（入队 {len(prior_pending_urls)} 条）；跳过重复列表翻页'
                inventory_complete = False
            elif drain_backlog:
                for field in PAGINATION_FIELDS:
                    if field in prior_source:
                        status[field] = prior_source[field]
                status['list_complete'] = False
                status['early_exit_safe'] = False
            elif resumable and not head_only and status.get('list_route') != 'hdu-home-calendar':
                status['early_exit_safe'] = list_complete and not resumed_tail
                if list_complete:
                    status['resume_page'] = 1
                elif not is_history_complete and page_budget >= 3 and status.get('resume_page', 2) > 2:
                    status['resume_page'] -= 1
                if page_budget == 1 and is_history_complete and (is_patrol_due or is_deep_scan):
                    status['patrol_turn'] = not patrol_turn
                else:
                    status['patrol_turn'] = False
            status['pages_read'] = status['pages']
            if is_offerjack and offerjack_limited:
                reason = ('未登录时每个查询仅开放第 1 页、最多 20 条；后续记录未读取'
                          if offerjack_query_limit == 1 else '查询达到分页预算；后续记录未读取')
                status['coverage'] = f'已读取 {status["pages"]} 个公开列表页；{reason}'
                if not status['errors']:
                    status['errors'].append({'url':'https://www.offerjack.cn/','reason':reason})
            # Verified discovery seed keeps a useful baseline even under the bounded first crawl.
            if source['id']=='nankai' and not drain_queue_only:
                seed='https://career.nankai.edu.cn/correcruit/content/id/117451.html'
                if seed not in {i['url'] for i in items}:
                    items.append({'url':seed,'title':'浪潮集团2027届校园招聘简章','published_at':'2026-09-01'})
            status['discovered']=len(items)
            inventory_ids = {item_id(item) for item in items}
            # Resume details left by a previous source budget, including items
            # that have since moved beyond the first discovery pages.
            item_urls = {item['url'] for item in items}
            inventory_urls = set(item_urls)
            for item in items:
                old_item = old_pending.get(item['url'], {})
                if (old_item.get('title') == item.get('title') and old_item.get('published_at') == item.get('published_at')
                        and listing_signature(old_item) == listing_signature(item)):
                    for field in ('detail_retry_after', 'detail_failures', 'detail_transport_failures', 'detail_missing'):
                        if field in old_item:
                            item[field] = old_item[field]
            for queued in queues.get(source['id'], []):
                if queued['url'] not in item_urls:
                    queued = dict(queued, detail_queued_at=queued.get('detail_queued_at') or now)
                    items.append(queued)
                    item_urls.add(queued['url'])
            cached=0
            remaining=[]
            deferred_details=[]
            for item in items:
                if item.get('calendar_only'):
                    continue  # this adapter verifies events only, not recruitment eligibility
                if source.get('channel') == 'talks':
                    event = extract_talk_event(dict(item, id=item_id(item), source_id=source['id'], source_url=item.get('url', '')))
                    if event and event['date'] < now[:10]:
                        if item.get('url') in prior_pending_urls:
                            expired_pruned_urls.add(item['url'])
                        continue  # retain calendar history; do not spend detail budget on ended talks
                    if re.search(r'已取消|已停办|取消宣讲', item.get('title', '')):
                        if item.get('url') in prior_pending_urls:
                            expired_pruned_urls.add(item['url'])
                        continue
                old = previous['jobs'].get(item_id(item))
                if source.get('channel') == 'positions':
                    end_raw = str(
                        (item.get('structured') or {}).get('endtime')
                        or (item.get('structured') or {}).get('endTime')
                        or ''
                    ).strip().replace('/', '-')[:10]
                    # Retire stale rechecks too, but never discard a later deadline
                    # found in the detail. A revised list entry can re-enter normally.
                    known_end = (old.get('deadline') or '')[:10] if old else ''
                    if (re.fullmatch(r'20\d{2}-\d{2}-\d{2}', end_raw) and end_raw < now[:10]
                            and (not old or known_end == end_raw or
                                 (not known_end and str(old.get('classification_note') or '').startswith('仅核实')))):
                        if item.get('url') in prior_pending_urls:
                            expired_pruned_urls.add(item['url'])
                        continue  # keep the historical record, retire only the request
                if args.refresh_hours and item['url'] not in confirm_missing and not retry_due(item, dt.datetime.now(TZ)):
                    deferred_details.append(item)
                    continue
                if head_only and item['url'] not in inventory_urls:
                    deferred_details.append(item)
                    continue
                if (source['id'] == 'nankai' and old and old.get('listing_status') == 'withdrawn'
                        and old.get('classification_note') == '来源已明确提示信息过期，保留历史记录。'
                        and old.get('title') == item.get('title') and old.get('published_at') == item.get('published_at')
                        and old.get('listing_checked_at', '') >= (dt.datetime.now(TZ) - dt.timedelta(days=7)).isoformat()):
                    cached += 1
                    if item.get('url') in prior_pending_urls:
                        cache_dequeued_urls.add(item['url'])
                    continue
                inline_fingerprint = inline_announcement_fingerprint(item, source)
                unchanged_inline = bool(inline_fingerprint and old and
                    old.get('inline_announcement_fingerprint') == inline_fingerprint)
                signature = listing_signature(item)
                listing_changed = bool(signature and old and old.get('listing_signature') != signature)
                if not listing_changed and ('inline_html' not in item or requires_position_detail(item) or unchanged_inline) and old and old.get('kind') != '宣讲会' and publishable_job(old) and not old.get('classification_note','').startswith('仅核实') and args.refresh_hours and (old.get('detail_verified_at') or old.get('last_verified_at') or '')>=(dt.datetime.now(TZ)-dt.timedelta(hours=args.refresh_hours)).isoformat():
                    cached+=1
                    if item.get('url') in prior_pending_urls:
                        cache_dequeued_urls.add(item['url'])
                else: remaining.append(item)
            status['cached']=cached
            # The separate head pass covers recent jobs. In queue-only mode
            # reserve the first eligible request for a long-waiting job.
            remaining = prioritize_details(remaining, previous['jobs'], oldest_first=drain_queue_only)
            queued_by_url = {item['url']: item for item in deferred_details + remaining}
            if head_only:
                limit = {'positions': 2, 'talks': 0}.get(source.get('channel'), 12)
                if source.get('adapter') == 'sdei' and source.get('channel') == 'positions':
                    # Prefer named jobs in the two-slot head pass. Backfill keeps the original queue.
                    remaining.sort(key=sdei_code_only_role)
                remaining = remaining[:limit]
                status['head_scan_at'] = now
                status['head_discovered'] = len(inventory_urls)
                status['coverage'] = f'已巡检最新 {status["pages"]} 页；历史翻页和积压详情使用剩余预算续采'
                # Never claim historical completeness from a first-page-only scan.
                for field in PAGINATION_FIELDS:
                    if field in prior_source:
                        status[field] = prior_source[field]
                status['head_scan_at'] = now
                status['head_discovered'] = len(inventory_urls)
                inventory_complete = False
            elif source.get('channel') == 'talks':
                if source.get('adapter') == 'sdei':
                    inline = [i for i in remaining if i.get('inline_talk_content')]
                    remote = [i for i in remaining if not i.get('inline_talk_content')]
                    remaining = inline + remote[:2]
                remaining = remaining[:8]  # bounded recruitment backfill; all read events are already saved
            queues[source['id']] = list(queued_by_url.values())
            atomic_json(data_dir/'checkpoint.json', {'run_at':now, 'source':status,
                        'pending':queues[source['id']], 'inventory_complete':inventory_complete,
                        'inventory_ids':sorted(inventory_ids),
                        'expired_pruned_urls':sorted(expired_pruned_urls),
                        'cache_dequeued_urls':sorted(cache_dequeued_urls)})
            # Active announcement probe: inspect historical unexpired jobs for this source that need re-verification.
            today_str=dt.datetime.now(TZ).date().isoformat()
            recent_expiry_cutoff=(dt.datetime.now(TZ).date()-dt.timedelta(days=7)).isoformat()
            probe_now = dt.datetime.now(TZ)
            recent_day = (probe_now.date() - dt.timedelta(days=7)).isoformat()
            urgent_day = (probe_now.date() + dt.timedelta(days=7)).isoformat()
            existing_urls={i.get('url') for i in items if i.get('url')}
            existing_ids={hashlib.sha256(i.get('identity',i['url']).encode()).hexdigest()[:20] for i in items if i.get('url')}

            scanned_since = min((item['published_at'][:10] for item in items
                                 if item['url'] in inventory_urls and item.get('published_at')), default='')
            probe_candidates=[]
            for j_id,old_job in previous.get('jobs',{}).items():
                if old_job.get('source_id')!=source['id']: continue
                # API inventories are their own recheck; their JS detail pages
                # must not be passed to the generic announcement HTML parser.
                if is_active_listing_source or is_offerjack or source.get('adapter') == 'bysjy_jobs': continue
                url=old_job.get('source_url')
                if not url or url in existing_urls or j_id in existing_ids: continue
                d_line=old_job.get('deadline')
                is_active=(d_line is None) or (d_line>=today_str) or (d_line>=recent_expiry_cutoff)
                if not is_active: continue
                last_ver=old_job.get('last_verified_at','')
                recheck = old_job.get('source_unavailable') and old_job.get('listing_status') == 'unconfirmed'
                recent = (old_job.get('published_at') or '')[:10] >= recent_day
                urgent = d_line and today_str <= d_line[:10] <= urgent_day
                interval = args.refresh_hours
                if recheck:
                    interval = 6
                elif recent or urgent:
                    interval = min(interval, 24)
                last_check = max(last_ver or '', old_job.get('probe_attempt_at') or '', old_job.get('listing_checked_at') or '')
                if interval and last_check >= (probe_now-dt.timedelta(hours=interval)).isoformat(): continue
                missing_recent = recent and scanned_since and old_job['published_at'][:10] > scanned_since
                priority = 0 if recheck else 1 if missing_recent else 2 if recent or urgent else 3
                probe_candidates.append((priority, last_check, old_job))

            probe_candidates.sort(key=lambda v: v[:2])
            probe_budget=0 if (head_only or drain_queue_only) else getattr(args,'probe_budget',10)
            if source.get('channel') == 'talks':
                probe_budget = 0  # refresh via calendar inventory instead of probing stale events
            selected_probes=[v[2] for v in probe_candidates[:probe_budget]]
            if probe_budget > 1 and len(probe_candidates) > probe_budget:
                oldest = min(probe_candidates, key=lambda v:v[1])[2]
                if oldest not in selected_probes:
                    selected_probes[-1] = oldest
            status['probed']=len(selected_probes)

            for p_job in selected_probes:
                structured_ctx = dict(p_job.get('structured') or {})
                if p_job.get('company') and not structured_ctx.get('dwmc'):
                    structured_ctx['dwmc'] = p_job['company']
                if p_job.get('company') and not structured_ctx.get('companyName'):
                    structured_ctx['companyName'] = p_job['company']
                remaining.append({
                    'url': p_job['source_url'],
                    'title': p_job.get('title', ''),
                    'published_at': p_job.get('published_at'),
                    'identity': p_job.get('identity') or p_job.get('source_url'),
                    'target_id': p_job['id'],
                    'kind': p_job.get('kind', '招聘公告'),
                    'company': p_job.get('company', ''),
                    'application_url': p_job.get('application_url'),
                    'structured': structured_ctx,
                    'previous_facts': p_job,
                    'is_probe': True,
                })

            # Reserve one early slot for a missing page before a long backlog.
            if selected_probes and probe_candidates[0][0] <= 1:
                remaining.insert(0, remaining.pop(-len(selected_probes)))
            detail_timeout = max(1, float(getattr(args, 'detail_timeout', 8) or 8))
            detail_retries = max(0, int(getattr(args, 'detail_retries', 1) or 0))
            detail_failure_limit = max(1, int(getattr(args, 'detail_failure_limit', 6) or 6))

            def read_detail(item):
                if source.get('adapter') == 'pku_talks':
                    return calendar_record(item, source)
                if source.get('adapter') == 'sdnu_graduate':
                    article = fetch(item['url'], timeout=detail_timeout, retries=detail_retries, **sdnu_options)
                    return calendar_record(sdnu_graduate_event(article, item), source)
                if source.get('adapter') == 'nankai_talks':
                    article = fetch(item['url'], timeout=detail_timeout, retries=detail_retries)
                    return calendar_record(nankai_event(article, item), source)
                if requires_position_detail(item):
                    html = fetch(item['url'], timeout=detail_timeout, retries=detail_retries,
                                 referer=source['url'], request_stage='position_detail')
                    res = parse_sdei_position_detail(html, item, source)
                    if item.get('target_id'):
                        res['id'] = item['target_id']
                    return res
                if source.get('adapter') in {'sdu_jobs', 'sdu_talks'}:
                    res = sdu_detail(item, source, detail_timeout, detail_retries)
                elif source.get('adapter') == 'hotjob_jobs':
                    res = hotjob_jobs_detail(item, source, detail_timeout, detail_retries)
                else:
                    html = item['inline_html'] if 'inline_html' in item else fetch(
                        item['url'], timeout=detail_timeout, retries=detail_retries,
                        legacy_tls=bool(source.get('legacy_tls')),
                    )
                    res = parse_detail(html, item, source, fetched='inline_html' not in item)
                old = previous['jobs'].get(item.get('target_id') or item_id(item))
                if old and old.get('source_unavailable'):
                    res.update(listing_status='active', listing_checked_at=now, listing_missing_count=0,
                               source_unavailable=False)
                if source['id'] == 'nankai' and old and old.get('classification_note') == '来源已明确提示信息过期，保留历史记录。':
                    # A readable page replaces the old explicit closure, but
                    # page readability alone is not evidence of being in hire.
                    res.update(listing_status='unconfirmed', listing_checked_at=now)
                if item.get('target_id'):
                    res['id'] = item['target_id']
                if item.get('identity'):
                    res['identity'] = item['identity']
                if item.get('structured'):
                    res['structured'] = item['structured']
                if item.get('detail_verification'):
                    res['detail_verification'] = item['detail_verification']
                if item.get('is_probe') and item.get('previous_facts'):
                    prev = item['previous_facts']
                    if not res.get('company') and prev.get('company'):
                        res['company'] = prev['company']
                    if not res.get('application_url') and prev.get('application_url'):
                        res['application_url'] = prev['application_url']
                    if (not res.get('education') or res.get('education') == '未明确 / 见原公告') and prev.get('education') and prev.get('education') != '未明确 / 见原公告':
                        res['education'] = prev['education']
                    if not res.get('deadline') and prev.get('deadline'):
                        res['deadline'] = prev['deadline']
                        res['deadline_evidence'] = prev.get('deadline_evidence')
                        res['deadline_precision'] = prev.get('deadline_precision')
                    if not res.get('positions') and prev.get('positions'):
                        res['positions'] = list(prev['positions'])
                        res['position_count'] = prev.get('position_count')
                    if not res.get('cities') and prev.get('cities'):
                        res['cities'] = list(prev['cities'])
                        res['location_evidence'] = list(prev.get('location_evidence', []))
                    if not res.get('graduation_years') and prev.get('graduation_years'):
                        res['graduation_years'] = list(prev['graduation_years'])
                return res
            def add_list_fallback(item, *, missing_detail=False):
                """Retain a new discovery; only publish links not confirmed missing."""
                if requires_verified_detail(item):
                    return
                identifier=item_id(item)
                if identifier in previous['jobs']:
                    return
                missing_detail = missing_detail or item.get('detail_missing') or item['url'] in confirm_missing
                if not missing_detail:
                    status['has_new_announcements'] = True
                fallback=parse_detail(
                    '<div id="zoom">详情尚未读取，请打开原公告核对岗位、工作地点与报名要求。</div>',
                    item,
                    {'id':'fallback','name':source['name']},
                )
                fallback.update(source_id=source['id'],classification_note='仅核实列表标题和发布日期；详情与资格待核对。')
                if missing_detail:
                    fallback['detail_verification'] = 'failed'
                persist_job(fallback, item, verified=False)
                incoming.append(fallback)

            def record_detail_failure(item, error):
                if (isinstance(error, TalkWithoutRecruitment) and source.get('adapter') in {'sdei', 'sdu_talks'}
                        and item['url'] in inventory_urls
                        and extract_talk_event(dict(item, id=item_id(item), source_id=source['id'], source_url=item.get('url', '')))):
                    # calendar_record already saved the official listing. A
                    # missing article cannot invalidate the event or verify a job.
                    item['detail_retry_after'] = (dt.datetime.now(TZ) + dt.timedelta(hours=24)).isoformat(timespec='seconds')
                    status['calendar_without_article'] = status.get('calendar_without_article', 0) + 1
                    return False
                if isinstance(error, SourceDetailExpired):
                    old = previous['jobs'].get(item.get('target_id') or item_id(item))
                    closed = dict(old) if old else parse_detail('<div id="zoom">来源明确提示该信息已过期。</div>', item, {'id': 'fallback', 'name': source['name']})
                    closed.update(source_id=source['id'], listing_status='withdrawn', listing_checked_at=now,
                                  listing_missing_count=0, classification_note='来源已明确提示信息过期，保留历史记录。')
                    persist_job(closed, item, verified=False, terminal=True)
                    incoming.append(closed)
                    queued_by_url.pop(item['url'], None)
                    if item.get('url') in prior_pending_urls:
                        expired_pruned_urls.add(item['url'])
                    status['detail_expired'] = status.get('detail_expired', 0) + 1
                    return False
                system_error = isinstance(error, SdeiDetailSystemError)
                code_only_500 = system_error and source.get('adapter') == 'sdei' and sdei_code_only_role(item)
                if not item.get('is_probe'):
                    defer_detail(item, dt.datetime.now(TZ), error, code_only=code_only_500)
                if code_only_500 and not item.get('is_probe'):
                    _record_sdei_code_500_id(item.get('url'))
                    if int(item.get('detail_failures') or 0) >= 2:
                        absent = item['url'] not in inventory_urls
                        if absent and status['pages'] and int(item.get('detail_failures') or 0) >= 3:
                            queued_by_url.pop(item['url'], None)
                            if item.get('url') in prior_pending_urls:
                                expired_pruned_urls.add(item['url'])
                        status['unavailable_details'] = status.get('unavailable_details', 0) + 1
                        return False
                # A missing *known* URL invalidates the link, not the recruitment itself.
                # Retain its facts and retry queue; transport failures do not hide it.
                old = previous['jobs'].get(item_id(item))
                missing = isinstance(error, urllib.error.HTTPError) and error.code in (404, 410)
                missing_known = missing and old and old.get('source_url') == item['url']
                was_missing = item.get('detail_missing') or item['url'] in confirm_missing
                if is_jinan_aggregator and (missing or was_missing):
                    item['detail_missing'] = True
                if missing and was_missing and item.get('detail_failures', 0) >= 3:
                    # Retire only this stale request. A later list discovery can recheck the URL.
                    if missing_known:
                        hidden = dict(unavailable_announcement(old, now), detail_verification='failed')
                        persist_job(hidden, item, verified=False, terminal=True)
                        incoming.append(hidden)
                    queued_by_url.pop(item['url'], None)
                    expired_pruned_urls.add(item['url'])
                    status['unavailable_details'] = status.get('unavailable_details', 0) + 1
                    return False
                strict = requires_verified_detail(item) or source.get('channel') == 'talks'
                # HTTP failures in the detail queue still need its normal retry
                # and publication guard. Historical probes have no queue entry.
                if old and not strict and (isinstance(error, EmptyAnnouncement)
                                           or (missing_known and item.get('is_probe'))):
                    marked = unavailable_announcement(old, now)
                    persist_job(marked, item, verified=False, terminal=True)
                    incoming.append(marked)
                    queued_by_url.pop(item['url'], None)
                    status['unavailable_details'] = status.get('unavailable_details', 0) + 1
                    return False
                if old and (missing_known or strict and (missing or isinstance(error, ValueError))):
                    hidden = dict(old, detail_verification='failed')
                    if item.get('is_probe'):
                        hidden['probe_attempt_at'] = now
                    if source.get('channel') == 'talks':
                        hidden.update(event_verification='official_list', title=item['title'],
                                      structured=item.get('structured', {}))
                    persist_job(hidden, item, verified=False)
                    incoming.append(hidden)
                status['detail_failed'] = status.get('detail_failed', 0) + 1
                reason = str(error)[:200]
                if item.get('is_probe'):
                    status.setdefault('probe_errors',[]).append({'url':item['url'],'reason':reason})
                    if item.get('target_id') and item['target_id'] in previous['jobs']:
                        previous['jobs'][item['target_id']]['probe_attempt_at'] = now
                else:
                    status['errors'].append({'url':item['url'],'reason':reason})
                    add_list_fallback(item, missing_detail=missing or isinstance(error, EmptyAnnouncement))
                # Some schools still list raw occupation codes (B023, 18001) whose
                # detail always returns code=500. Isolate those rows, but keep the
                # circuit breaker for failures across ordinary named positions.
                absent = item['url'] not in inventory_urls
                if system_error and absent and status['pages'] and int(item.get('detail_failures') or 0) >= 3:
                    queued_by_url.pop(item['url'], None)
                    if item.get('url') in prior_pending_urls:
                        expired_pruned_urls.add(item['url'])
                    status['unavailable_details'] = status.get('unavailable_details', 0) + 1
                    return False
                if system_error and (absent or sdei_code_only_role(item)):
                    return False
                return not (item.get('is_probe') or (missing_known and absent))

            def record_detail_success(future, item):
                status['detail_attempted'] = status.get('detail_attempted', 0) + 1
                try:
                    job = future.result()
                    if source.get('channel') == 'talks':
                        job['detail_verified_at'] = now
                        if job.get('talk_event'):
                            status['latest_calendar_date'] = max(status.get('latest_calendar_date', ''), job['talk_event']['date'])
                    signature = listing_signature(item)
                    if signature:
                        job['listing_signature'] = signature
                    inline_fingerprint = inline_announcement_fingerprint(item, source)
                    if inline_fingerprint:
                        job['inline_announcement_fingerprint'] = inline_fingerprint
                    persist_job(job, item)
                    incoming.append(job)
                    queued_by_url.pop(item['url'], None)
                    if not item.get('is_probe') and item.get('url') in prior_pending_urls:
                        fetched_urls.add(item['url'])
                    status['parsed']+=1
                    old_job = previous['jobs'].get(job['id'])
                    job_fp = compute_job_fingerprint(job)
                    job['content_fingerprint'] = job_fp
                    if not old_job:
                        status['has_new_announcements'] = True
                    else:
                        old_fp = old_job.get('content_fingerprint') if old_job.get('fingerprint_version') == 3 else None
                        old_fp = old_fp or compute_job_fingerprint(dict(old_job, cities=public_record(old_job).get('cities', old_job.get('cities', []))))
                        if job_fp != old_fp:
                            status['has_new_announcements'] = True
                    return True, False
                except Exception as error:
                    should_count = record_detail_failure(item, error)
                    return False, should_count

            def checkpoint_progress():
                completed = status.get('detail_attempted', 0) + status.get('detail_skipped', 0)
                if completed and (completed % 10 == 0 or (drain_queue_only and consecutive_failures)):
                    atomic_json(data_dir/'checkpoint.json',{'run_at':now, 'source':status,
                                'pending':list(queued_by_url.values()), 'inventory_complete':inventory_complete,
                                'inventory_ids':sorted(inventory_ids),
                                'expired_pruned_urls':sorted(expired_pruned_urls),
                                'cache_dequeued_urls':sorted(cache_dequeued_urls)})
                if completed and completed % 10 == 0:
                    print(source['id'],'progress',status['parsed'],'/',len(items),
                          'skipped',status.get('detail_skipped', 0),flush=True)

            if (
                source['id'] in SDEI_REUSE_PILOT_SOURCES
                and sdei_reuse_cache
                and getattr(args, 'refresh_hours', 0)
            ):
                reuse_cutoff = (
                    dt.datetime.now(TZ) - dt.timedelta(hours=max(1, int(args.refresh_hours)))
                ).isoformat(timespec='seconds')
                still_remaining = []
                for item in remaining:
                    reused_job = try_reuse_sdei_position(
                        item,
                        source,
                        sdei_reuse_cache,
                        now=now,
                        cutoff=reuse_cutoff,
                        listing_signature_fn=listing_signature,
                    )
                    if reused_job is None:
                        still_remaining.append(item)
                        continue
                    reused_job['content_fingerprint'] = compute_job_fingerprint(reused_job)
                    persist_job(reused_job, item, verified=True, reused=True)
                    incoming.append(reused_job)
                    queued_by_url.pop(item['url'], None)
                    if item.get('url') in prior_pending_urls:
                        reused_urls.add(item['url'])
                    status['parsed'] += 1
                    status['detail_reused'] = status.get('detail_reused', 0) + 1
                    old_job = previous['jobs'].get(reused_job['id'])
                    if not old_job:
                        status['has_new_announcements'] = True
                    else:
                        old_fp = old_job.get('content_fingerprint') if old_job.get('fingerprint_version') == 3 else None
                        old_fp = old_fp or compute_job_fingerprint(dict(old_job, cities=public_record(old_job).get('cities', old_job.get('cities', []))))
                        if reused_job['content_fingerprint'] != old_fp:
                            status['has_new_announcements'] = True
                if status.get('detail_reused'):
                    atomic_json(data_dir/'checkpoint.json',{'run_at':now, 'source':status,
                                'pending':list(queued_by_url.values()), 'inventory_complete':inventory_complete,
                                'inventory_ids':sorted(inventory_ids),
                                'expired_pruned_urls':sorted(expired_pruned_urls),
                                'cache_dequeued_urls':sorted(cache_dequeued_urls)})
                remaining = still_remaining

            if (
                source.get('adapter') == 'sdei'
                and source.get('channel') == 'positions'
                and _sdei_run_code_500_ids
                and remaining
            ):
                still_remaining = []
                deferred_now = dt.datetime.now(TZ)
                for item in remaining:
                    if (
                        not item.get('is_probe')
                        and sdei_code_only_role(item)
                        and sdei_position_edit_id(item.get('url')) in _sdei_run_code_500_ids
                    ):
                        # Cross-school skip only defers recheck; never count a
                        # skipped item as a local failure or prune it from pending.
                        item['detail_retry_after'] = (deferred_now + dt.timedelta(hours=24)).isoformat(timespec='seconds')
                        status['unavailable_details'] = status.get('unavailable_details', 0) + 1
                        status['detail_skipped'] = status.get('detail_skipped', 0) + 1
                        continue
                    still_remaining.append(item)
                remaining = still_remaining

            # Keep at most two futures in flight.  Submitting all 99 detail
            # tasks at once would make a later circuit breaker ineffective:
            # queued futures would still wait for their network timeouts.
            # SDEI positions/talks share one strict host-wide 3.0–4.5s pace
            # window, so a second worker adds zero throughput while burning its
            # own request budget waiting inside pace() during retries.
            detail_workers = 1 if (
                source['id'] == 'nankai'
                or (source.get('adapter') == 'sdei' and source.get('channel') in {'positions', 'talks'})
            ) else 2
            pool=ThreadPoolExecutor(max_workers=detail_workers)
            pending={}
            next_index=0
            consecutive_failures=0
            circuit_reason=''

            def fill_pending():
                nonlocal next_index
                while len(pending) < detail_workers and next_index < len(remaining):
                    # Leave one host pacing interval plus time to persist the queue.
                    if detail_cutoff is not None and time.monotonic() >= detail_cutoff:
                        status['detail_budget_deferred'] = len(remaining) - next_index
                        status['coverage'] = f'{status.get("coverage", "")}；本轮剩余时间不足，未开始的详情留待续采'
                        return
                    item=remaining[next_index]
                    next_index += 1
                    pending[pool.submit(read_detail,item)] = item

            fill_pending()
            try:
                while pending:
                    done,_=wait(tuple(pending),return_when=FIRST_COMPLETED)
                    for future in done:
                        item=pending.pop(future)
                        succeeded, should_count = record_detail_success(future,item)
                        if succeeded:
                            consecutive_failures=0
                        elif should_count:
                            consecutive_failures += 1
                        checkpoint_progress()
                        if consecutive_failures >= detail_failure_limit:
                            circuit_reason=f'详情连续失败 {detail_failure_limit} 次，已打开单源熔断'
                            break
                        fill_pending()
                    if circuit_reason:
                        break
            finally:
                skipped_items=[]
                running_items=[]
                if circuit_reason:
                    for future,item in list(pending.items()):
                        if future.cancel():
                            skipped_items.append(item)
                        else:
                            running_items.append((future,item))
                    skipped_items.extend(remaining[next_index:])
                pool.shutdown(wait=True,cancel_futures=True)

                # A future already running when the breaker opened is allowed
                # to finish; only queued work is skipped.
                for future,item in running_items:
                    if future.cancelled():
                        skipped_items.append(item)
                        continue
                    succeeded, should_count = record_detail_success(future,item)
                    if succeeded:
                        consecutive_failures=0
                    elif should_count:
                        consecutive_failures += 1
                    checkpoint_progress()

                if circuit_reason:
                    status['detail_skipped'] = status.get('detail_skipped', 0) + len(skipped_items)
                    skipped_probes=sum(1 for item in skipped_items if item.get('is_probe'))
                    for item in skipped_items:
                        if item.get('is_probe'):
                            if item.get('target_id') and item['target_id'] in previous['jobs']:
                                previous['jobs'][item['target_id']]['probe_attempt_at'] = now
                        else:
                            add_list_fallback(item)
                    status['errors'].append({
                        'url': source['url'],
                        'reason': f'{circuit_reason}；跳过 {len(skipped_items)} 条详情请求',
                    })
                    if skipped_probes:
                        status.setdefault('probe_errors',[]).append({
                            'url': source['url'],
                            'reason': f'{circuit_reason}；跳过 {skipped_probes} 条历史复检',
                        })
                    status['coverage'] = f'{status.get("coverage", "")}；{circuit_reason}，保留列表兜底和历史记录'
                    print(source['id'],'circuit-open',circuit_reason,'skipped',len(skipped_items),flush=True)
            if status['errors'] or status.get('detail_budget_deferred'):
                status['status']='partial'
            # A source can legitimately have no records inside the requested
            # date window even when its list reports older pages.  It was
            # read successfully; only a parser that produced no usable page
            # at all should be marked failed here.
            elif not drain_queue_only and status['pages'] == 0 and not status['parsed'] and not cached and total != 0:
                status['status']='failed'
            if status['status']=='ok': status['last_success_at']=dt.datetime.now(TZ).isoformat(timespec='seconds')
            queues[source['id']] = list(queued_by_url.values())
        except Exception as e:
            err_str = str(e)
            if isinstance(e, SourceMaintenance):
                status['status'] = 'deferred'
                status['coverage'] = f'上游平台计划维护中（{err_str[:100]}），保留历史记录待恢复'
                if 'total_items' in prior_source:
                    status['total_items'] = prior_source['total_items']
            else:
                is_blocked = (isinstance(e, collector_runtime.HostPaused) or
                              getattr(e, 'code', None) in {403, 420, 429, 483} or
                              '403' in err_str or '420' in err_str or '483' in err_str or
                              'host paused' in err_str.lower() or 'forbidden' in err_str.lower())
                if is_blocked:
                    status['status'] = 'blocked'
                    cooldown = max(4 * 3600, getattr(e, 'retry_after_seconds', 0))
                    if getattr(e, 'code', None) == 429:
                        cooldown = max(cooldown, collector_runtime.retry_delay(e, 0) or 0)
                    # Round up so persistence cannot shorten Retry-After by a fraction.
                    blocked_until = (dt.datetime.now(TZ) + dt.timedelta(seconds=cooldown + 1)).isoformat(timespec='seconds')
                    status['blocked_until'] = blocked_until
                    status['blocked_runner'] = current_runner
                    status['coverage'] = f'上游安全策略拦截(HTTP 403/420/429/483)；进入冷却至 {blocked_until[:19]}，保留历史记录'
                    if host not in host_blocked_until or blocked_until > host_blocked_until[host]:
                        host_blocked_until[host] = blocked_until
                else:
                    status['status'] = 'failed'
                    status['coverage'] = f'采集器错误：{err_str[:120]}'
                diagnostic = getattr(e, 'request_diagnostic', {})
                if diagnostic:
                    status['request_diagnostic'] = diagnostic
                status['errors'].append({'url':diagnostic.get('url', source['url']),
                                         'reason':err_str[:200], **({'request': diagnostic} if diagnostic else {})})
        sources[source['id']]=status
        if source.get('adapter') == 'sdei' and source.get('channel') == 'announcements' and status.get('has_new_announcements'):
            schools_with_new_announcements.add(source['school'])
        if status.get('total_items') is None and 'total_items' in prior_source:
            status['total_items'] = prior_source['total_items']
        if status.get('list_complete') is None and 'list_complete' in prior_source:
            status['list_complete'] = prior_source['list_complete']
        status.pop('_scu_offline_total', None)
        status.pop('_scu_online_total', None)
        status['elapsed_seconds'] = round(time.monotonic() - source_started, 2)
        _attach_queue_stats(
            status,
            prior_pending_urls,
            queues.get(source['id'], []),
            expired_pruned_urls=expired_pruned_urls,
            fetched_urls=fetched_urls,
            reused_urls=reused_urls,
            cache_dequeued_urls=cache_dequeued_urls,
        )
        status['inventory_complete'] = inventory_complete if is_active_listing_source else None
        if source['id']=='nankai' and args.nankai_area:
            status['coverage']=f'省份定向列表（原站区域 {args.nankai_area}）；'+status['coverage']
        if source['id']=='offerjack' and args.target_city:
            status['coverage']=f'{args.target_city}定向列表；'+status['coverage']
        # Save completed sources so an interruption never discards earlier source progress.
        saved,_=merge(previous['jobs'],incoming,now)
        if is_active_listing_source:
            saved = reconcile_listings(saved, source['id'], inventory_ids, inventory_complete, now)
            previous['jobs'] = saved
            incoming = []
        atomic_json(path,{'jobs':saved,'sources':sources,'last_run_at':now,'pending':queues})
        print(source['id'],status['status'],status['pages'],status['parsed'],flush=True)
    now=dt.datetime.now(TZ).isoformat(timespec='seconds')
    jobs,changes=merge(previous['jobs'],incoming,now)
    new_count = len(set(jobs) - set(initial_jobs))
    changed_count = sum(j.get('content_fingerprint') != initial_jobs[key].get('content_fingerprint') or
                        j.get('listing_status') != initial_jobs[key].get('listing_status')
                        for key,j in jobs.items() if key in initial_jobs)
    changes = {'new':new_count, 'changed':changed_count, 'unchanged':len(jobs)-new_count-changed_count}
    state={'jobs':jobs,'sources':sources,'last_run_at':now,'pending':queues}
    atomic_json(path,state)
    if not getattr(args, 'state_only', False):
        export_snapshot(state,public_dir,args.days,changes)
    print(json.dumps({'total':len(jobs),'changes':changes},ensure_ascii=False),flush=True)
    return 0 if all(s['status'] in {'ok', 'deferred', 'blocked'} for s in sources.values() if not source_filter or s['id'] in source_filter) else 2


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--pages',type=int,default=100)
    parser.add_argument('--head-only',action='store_true',help='scan a bounded newest-page window; preserve historical cursors and deferred detail queue')
    parser.add_argument('--drain-queue-only',action='store_true',help='skip list pagination and spend source budget exclusively draining the pending detail queue')
    parser.add_argument('--rate-state',default='',help='shared host scheduler SQLite path for CI source workers')
    parser.add_argument('--sdei-session-dir',default='',help='run-scoped shared SDEI cookie and warm-school directory for CI source workers')
    parser.add_argument('--sdei-reuse-cache',default='',help='run-scoped cross-school SDEI comid reuse cache JSON for pilot sources')
    parser.add_argument('--days',type=int,default=120)
    parser.add_argument('--history-days',type=int,choices=range(1,366),default=180,metavar='1..365',help='rolling historical window for resumable sources; same page budget')
    parser.add_argument('--sources',default='',help='comma-separated source ids; omitted sources retain previous state')
    parser.add_argument('--state-only',action='store_true',help='save raw source results without rebuilding public assets')
    parser.add_argument('--source-pack',choices=sorted(SOURCE_PACKS),default='',help='collect one predefined CI source pack')
    parser.add_argument('--refresh-hours',type=int,default=24,help='reuse recently verified details; 0 forces refresh')
    parser.add_argument('--nankai-area',type=int,default=0,help='optional original-site region filter; 15 is Shandong')
    parser.add_argument('--target-city',default='',help='optional city filter on public structured supplemental source')
    parser.add_argument('--offerjack-pages',type=int,default=0,help='OfferJack pages per city query; 0 keeps reading until the public endpoint stops or authentication is required')
    parser.add_argument('--data-dir',default=os.environ.get('JOB_RADAR_DATA_DIR',''),help='state/checkpoint directory; defaults to ./data')
    parser.add_argument('--public-dir',default=os.environ.get('JOB_RADAR_PUBLIC_DIR',''),help='generated snapshot directory; defaults to ./public')
    parser.add_argument('--probe-budget',type=int,default=10,help='maximum number of active historical announcements to probe/re-check per source')
    parser.add_argument('--worker-budget', type=float, default=0, help='isolated worker time limit in seconds')
    parser.add_argument('--detail-timeout',type=float,default=8,help='network timeout in seconds for individual detail pages')
    parser.add_argument('--detail-retries',type=int,default=1,help='number of retries for an individual detail page')
    parser.add_argument('--detail-failure-limit',type=int,default=6,help='open a source circuit after this many consecutive detail failures')
    parser.add_argument('--sdei-group',type=int,default=None,help='override SDEI rotation group index (0..3)')
    parser.add_argument('--deep-scan',dest='deep_scan',default=None,action='store_true',help='bypass safe early exit and scan all rotation groups and positions')
    parser.add_argument('--force-positions',action='store_true',help='compatibility flag; active schools now scan position lists independently')
    args=parser.parse_args()
    if not 1<=args.pages<=500 or not 1<=args.days<=365: parser.error('pages 1..500; days 1..365')
    if not 0<=args.offerjack_pages<=1000: parser.error('offerjack-pages 0..1000')
    if set(filter(None,args.sources.split(',')))-{s['id'] for s in SOURCES}: parser.error('unknown source id')
    data_dir=Path(args.data_dir or (ROOT/'data')).expanduser()
    data_dir.mkdir(parents=True,exist_ok=True)
    # Atomic lock creation prevents simultaneous local/CI writers.
    lock=data_dir/'collect.lock'
    try: fd=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY)
    except FileExistsError: raise SystemExit('collector already running; inspect stale lock before removing')
    try:
        os.close(fd)
        raise SystemExit(run(args))
    finally: lock.unlink(missing_ok=True)
