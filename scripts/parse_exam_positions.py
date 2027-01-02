"""Structured parser for Civil Service & Public Institution (考公考编) announcements and position tables."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Dict, List, Optional, Tuple

try:
    import openpyxl
except ImportError:
    openpyxl = None

try:
    import xlrd
except ImportError:
    xlrd = None

try:
    import fitz
except ImportError:
    fitz = None

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None

try:
    from city_registry import PROVINCE_CITIES, cities_in_text
except ImportError:
    from scripts.city_registry import PROVINCE_CITIES, cities_in_text

try:
    from parse_positions import (
        FITZ_LOCK,
        clean_cell,
        split_majors,
        _table_to_grid,
        parse_excel_bytes,
        parse_pdf_bytes,
        extract_positions_from_text,
    )
except ImportError:
    from scripts.parse_positions import (
        FITZ_LOCK,
        clean_cell,
        split_majors,
        _table_to_grid,
        parse_excel_bytes,
        parse_pdf_bytes,
        extract_positions_from_text,
    )

SHANDONG_CITIES = list(PROVINCE_CITIES.get('山东', []))
TZ = dt.timezone(dt.timedelta(hours=8))

RANGE_SEP = r'(?:至|到|－|—|–|-|~|～|〜|起至)'
ROLLING_RE = re.compile(r'长期招聘|招满即止|招满为止|长期有效|常年招聘|常年有效|随到随审')
UNTIL_RE = re.compile(r'(?:有效期(?:至|截至|到)|自发布公告(?:之)?日起至)\s*(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日')

# Exam-specific composite column header patterns
COL_DEPARTMENT = re.compile(r'(?:主管部门|主管机关|主办单位|所属部门|上级主管部门|招录机关)', re.I)
COL_EMPLOYER = re.compile(r'(?:招聘单位|用人单位|单位名称|招考单位|聘用单位|工作单位|所属单位|服务单位|招募单位|基层服务单位|招录单位|学校名称|医院名称|卫生院名称|^单位$)', re.I)
COL_POS_NAME = re.compile(r'(?:岗位名称|职位名称|招聘岗位|招聘职位|需求岗位|招考职位|具体岗位|拟聘岗位|村?卫生室名称|^岗位$|^职位$)', re.I)
COL_POS_CODE = re.compile(r'(?:岗位代码|职位代码|岗位编号|职位编号|岗位编码|职位编码|岗位代号|代码|编码)', re.I)
COL_POS_CAT = re.compile(r'(?:岗位类别|职位类别|岗位类型|职位类型|服务类型|服务类别|岗位性质|岗位等级|专业技术岗位|考试类别|试卷类别|笔试类别)', re.I)
COL_POS_SUBCAT = re.compile(r'^(?:分项|岗位分项|子项|细分方向)$', re.I)
COL_BIANZHI = re.compile(r'(?:编制性质|职位性质|经费形式|编制类型|经费来源|管理方式|总量控制)', re.I)
COL_COUNT = re.compile(r'(?:招聘人数|招录人数|招募人数|计划人数|拟聘人数|需求人数|招聘计划|招录计划|招募计划|录用计划|招考人数|计划数|人数|名额)', re.I)
COL_EDUCATION = re.compile(r'(?:^学历$|学历要求|文化程度|最低学历|学历层次)', re.I)
COL_DEGREE = re.compile(r'(?:^学位$|学位要求|最低学位)', re.I)
COL_EDU_DEGREE = re.compile(r'(?:学历学位|学历/学位|学历及学位)', re.I)
COL_MAJORS = re.compile(r'(?:专业要求|专业名称|所学专业|需求专业|招聘专业|专业范围|学科专业|专业目录|^专业$)', re.I)
COL_POLITICAL = re.compile(r'(?:政治面貌|党派|党员)', re.I)
COL_FRESH_GRAD = re.compile(r'(?:招聘对象|招录对象|招聘范围|应届要求|生源范围|毕业生范围|基层工作经历|基层工作最低年限|工作经历|人员范围)', re.I)
COL_AGE = re.compile(r'(?:年龄|年龄要求|年龄限制|出生日期)', re.I)
COL_HUKOU = re.compile(r'(?:户籍|生源地|户籍要求|生源要求)', re.I)
COL_CITY = re.compile(r'(?:工作地点|工作地|所在地区|考区|城市|地点|^市$|^地市$|^所属市$|^设区市$|^服务地市$)', re.I)
COL_COUNTY = re.compile(r'^(?:县|区|县[（(]区[）)]|区[（(]县[）)]|县[（(]市[、,]?区[）)]|区县|所在县区|服务县区)$', re.I)
COL_SUBJECTS = re.compile(r'(?:笔试科目|公共科目笔试类别|考试科目|考试内容|专业科目)', re.I)
COL_RATIO = re.compile(r'(?:开考比例|面试人员比例|比例)', re.I)
COL_PHONE = re.compile(r'(?:咨询电话|联系电话|单位电话)', re.I)
COL_NOTES = re.compile(r'(?:其他条件|其他要求|备注|其他资格条件|职位简介|说明|附加条件)', re.I)

EXAM_HEADER_KEYWORD = re.compile(
    r'^(?:序号|编号|代码|编码|市|地市|所属市|设区市|县|区|县[（(]区[）)]|区[（(]县[）)]|县[（(]市[、,]?区[）)]|区县|'
    r'主管部门|主管机关|招聘单位|用人单位|单位名称|所属单位|服务单位|招募单位|招录机关|单位|'
    r'岗位名称|职位名称|招聘岗位|招聘职位|岗位代码|职位代码|岗位编号|岗位编码|职位编码|岗位类别|职位类别|岗位类型|职位类型|分项|职位属性|岗位等级|岗位性质|职位性质|'
    r'经费形式|编制性质|招聘人数|招录人数|招募人数|计划人数|需求人数|招聘计划|招录计划|招募计划|录用计划|人数|名额|'
    r'学历|学历要求|学位|学位要求|学历学位|专业|专业要求|大学专科专业要求|大学本科专业要求|研究生专业要求|所学专业|需求专业|学科|'
    r'政治面貌|年龄|年龄要求|招聘对象|招录对象|招聘范围|应届|基层工作经历|基层工作最低年限|服务基层项目工作经历|工作经历|户籍|生源|'
    r'开考比例|面试人员比例|笔试科目|公共科目笔试类别|考试科目|工作地点|地点|职位简介|其他条件|其他条件要求|其他要求|资格条件|备注|咨询电话\d*|联系电话)'
    r'(?:[（(【\[][^】\)】\]]{0,30}[）)】\]]|[/:：、及&+].*)?$',
    re.I,
)


def clean_exam_cell(val: Any) -> str:
    """Normalize a table cell while preserving string leading zeros and joining CJK line wraps."""
    if val is None:
        return ''
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    s = str(val).replace('\r\n', '\n').replace('\r', '\n').strip()
    if not s:
        return ''
    # Merge line wraps inside narrow PDF/Excel cells for CJK words and fullwidth punctuation
    s = re.sub(r'(?<=[\u4e00-\u9fff0-9）)》、，；：。！？])\s*\n\s*(?=[\u4e00-\u9fff（(《])', '', s)
    s = re.sub(r'(?<=[\u4e00-\u9fff（(《])\s*\n\s*(?=[\u4e00-\u9fff0-9）)》、，；：。！？])', '', s)
    return clean_cell(s)

CAMPUS_PORTAL_HOSTS = {
    '山东省大学生就业服务平台',
    '山东大学就业信息网',
    '南开大学就业网',
    '学生就业指导中心 代发',
    '学生就业创业指导中心',
    '招聘单位待核实',
    '未知',
    '济南市政府',
    '济南人社',
    '军队人才网',
    '官方招考主管部门',
}


def clean_exam_title(raw_title: str) -> str:
    """Normalize announcement title by stripping portal prefixes, trailing dates, and salary tags."""
    if not raw_title:
        return ''
    title = re.sub(r'\s+', ' ', str(raw_title)).strip()
    title = re.sub(r'^(?:主题[：:]\s*|招聘\s*[|｜]\s*|事业单位\s*[|｜]\s*)', '', title)
    title = re.sub(r'\s*日期[：:]?\s*$', '', title)
    title = re.sub(r'\s+\d{3,6}\s*[-~—至]\s*\d{3,6}\s*元(?:/月|·\d+薪)?\s*$', '', title)
    title = re.sub(r'\*+$', '', title).strip()
    return title


def extract_exam_organizer(title: str, raw_company: str = '', body: str = '', source_name: str = '') -> str:
    """Extract the true recruiting authority or institution from announcement title and body."""
    cleaned_title = clean_exam_title(title)
    comp = re.sub(r'\s+', ' ', (raw_company or '')).strip()

    # 1. National / Provincial / Military canonical authorities
    if re.search(r'中央机关及其直属机构.*考试录用公务员', cleaned_title):
        return '国家公务员局'
    if re.search(r'山东省.*选拔录用选调生|山东省.*第二批选调|山东省.*公开遴选.*公务员', cleaned_title):
        return '中共山东省委组织部'
    if re.search(r'山东省法院系统.*考试录用公务员', cleaned_title):
        return '山东省高级人民法院'
    if re.search(r'山东省检察机关.*考试录用公务员', cleaned_title):
        return '山东省人民检察院'
    if re.search(r'山东省公安机关.*考试录用公务员', cleaned_title):
        return '山东省公安厅'
    if re.search(r'山东省司法行政机关.*考试录用公务员', cleaned_title):
        return '山东省司法厅'
    if re.search(r'山东省省级机关.*考试录用公务员', cleaned_title):
        return '山东省公务员局'
    if re.search(r'山东省.*三支一扶', cleaned_title):
        return '山东省人力资源和社会保障厅'
    if '北部战区陆军' in cleaned_title:
        return '北部战区陆军'
    for theater in ('北部战区', '南部战区', '东部战区', '西部战区', '中部战区'):
        if theater in cleaned_title:
            return theater
    if '火箭军' in cleaned_title:
        return '中国人民解放军火箭军'
    if '武警部队' in cleaned_title:
        return '中国人民武装警察部队'
    if '联勤保障部队' in cleaned_title:
        return '联勤保障部队'
    if '军事科学院' in cleaned_title:
        return '中国人民解放军军事科学院'
    m_nudt = re.search(r'(国防科技大学[\u4e00-\u9fa5]{0,12}?(?:学院)?)', cleaned_title)
    if m_nudt:
        return m_nudt.group(1)
    if re.search(r'(?:^|共\d+人[！!]?)陆军.*文职', cleaned_title):
        return '中国人民解放军陆军'
    if re.search(r'(?:^|共\d+人[！!]?)空军.*(?:文职|人才)', cleaned_title):
        return '中国人民解放军空军'
    if re.search(r'(?:^|共\d+人[！!]?)海军.*文职', cleaned_title):
        return '中国人民解放军海军'
    if re.search(r'军队文职人员公开招考', cleaned_title):
        return '中央军委政治工作部'

    # 2. Extract explicit organization from title
    stripped = re.sub(
        r'^(?:【[^】]+】\s*)?(?:重磅[！!]?\s*|正在报名中[！!]?\s*)?(?:共?\d+人[！!]*\s*|快来报名[！!]?\s*|不要错过[！!]?\s*)?(?:20\d{2}年(?:度|下半年|上半年)?\s*)?',
        '',
        cleaned_title,
    ).strip()

    org_m = re.match(
        r'^([\u4e00-\u9fa5（）()]{2,30}?(?:'
        r'人力资源和社会保障厅|人力资源和社会保障局|人社厅|人社局|委员会组织部|市委组织部|县委组织部|区委组织部|'
        r'教育厅|教育和体育局|教育体育局|教育局|卫生健康委员会|卫生健康局|卫健委|卫健局|'
        r'自然资源和规划局|应急管理局|国资委|文化和旅游厅|文化和旅游局|体育局|司法局|退役军人事务局|税务局|'
        r'出入境边防检查总站|水利委员会[\u4e00-\u9fa5]{2,12}(?:院|所|局)|'
        r'科学研究院[\u4e00-\u9fa5]{2,14}(?:院|所)|研究院[\u4e00-\u9fa5]{0,8}(?:分院|院|所)?|科学院[\u4e00-\u9fa5]{0,14}(?:所|院)?|'
        r'党校（[\u4e00-\u9fa5]+）|党校|大学城管委会|'
        r'大学(?:[\u4e00-\u9fa5]{0,8}?(?:附属)?[\u4e00-\u9fa5]{2,12}?(?:医院|学院|研究院|学校|中学|小学))?|'
        r'学院附属[\u4e00-\u9fa5]{2,10}|学院|技师学院|高等专科学校|专科学校|学校|中学|小学|幼儿园|'
        r'医院(?:[\u4e00-\u9fa5]{2,8}?医院)?|妇幼保健院|医疗中心|临床中心|精神卫生中心|保健院|广播电视台|实验室|交流服务中心|服务中心|管委会'
        r'))',
        stripped,
    )
    if org_m:
        cand = org_m.group(1)
        if not any(w in cand for w in ('这家', '这些', '这个', '这两家', '公开招聘', '招聘', '招考', '选聘', '遴选', '引进')):
            return cand

    # County/Municipal system patterns in title (e.g. 2026年阳谷县事业单位..., 2026年邹平市教育系统..., 2026年寿光市卫健系统...)
    sys_edu = re.search(
        r'(?:20\d{2}年[度]?)?(?:山东省)?([\u4e00-\u9fa5]{2,14}?(?:市|县|区|高新区|起步区|开发区))(?:市属|市直|区属|县属)?(?:教育系统|教育体育系统|教育类|公开招聘教师)',
        cleaned_title,
    )
    if sys_edu:
        return f'{sys_edu.group(1)}教育和体育局'

    sys_med = re.search(
        r'(?:20\d{2}年[度]?)?(?:山东省)?([\u4e00-\u9fa5]{2,14}?(?:市|县|区|高新区|起步区|开发区))(?:市属|市直|区属|县属)?(?:卫生健康系统|卫健系统|医疗卫生|卫生类|卫生事业单位)',
        cleaned_title,
    )
    if sys_med:
        return f'{sys_med.group(1)}卫生健康局'

    sys_sydw = re.search(
        r'(?:20\d{2}年[度]?)?(?:山东省)?([\u4e00-\u9fa5]{2,14}?(?:市|县|区|高新区|起步区|开发区))(?:市属|市直|区属|县属|部分)?事业单位',
        cleaned_title,
    )
    if sys_sydw and not any(w in sys_sydw.group(1) for w in ('这家', '这些', '这个', '省属')):
        place = sys_sydw.group(1)
        if place in ('山东省', '山东'):
            return '山东省人力资源和社会保障厅'
        return f'{place}人力资源和社会保障局'

    # 3. Extract from body intro for clickbait titles ("14人！这家驻济省属事业单位公开招聘了")
    if body:
        head_text = re.sub(r'\s+', ' ', body[:600]).strip()
        intro_patterns = [
            r'(?:招聘单位简介|单位简介|学校简介|学院简介|医院简介|简介)\s*([\u4e00-\u9fa5（）()]{2,28}?(?:(?:大学|学院)(?:[\u4e00-\u9fa5]{0,4}?附属[\u4e00-\u9fa5]{2,12}?(?:医院|小学|中学|学校))?|技师学院|医院|研究院|研究所|科学院|精神卫生中心|公共卫生临床中心|开发局|广播电视台|学校|小学|中学|保健院))',
            r'一、([\u4e00-\u9fa5]{2,20}?(?:大学|学院|医院|研究院|科学院|广播电视台|中心|局))简介',
            r'(?:现将|根据)\s*([\u4e00-\u9fa5（）()]{2,24}?(?:大学|学院|医院|研究院|研究所|科学院|交流服务中心|公共卫生临床中心|保健院|卫生健康委员会|卫生健康局|教育和体育局|教育局|管委会))(?:所属[\u4e00-\u9fa5（）()]{1,10})?\s*(?:公开招聘|人员空缺|20\d{2})',
            r'^\s*(?:20\d{2}年[度]?)?\s*([\u4e00-\u9fa5（）()]{2,24}?(?:(?:大学|学院)(?:[\u4e00-\u9fa5]{0,4}?附属[\u4e00-\u9fa5]{2,12}?(?:医院|小学|中学|学校))?|技师学院|医院|妇幼保健院|公共卫生临床中心|精神卫生中心|广播电视台|教育和体育局|教育局|卫生健康委员会|卫生健康局|管委会|教育系统|卫健系统|学校|中心))\s*(?:是|为|坐落|位于|创建于|始建于|成立于|20\d{2}年|所属|第二次|教育系统|卫健系统|公开招聘|本次计划|拟公开)',
        ]
        for pat in intro_patterns:
            m = re.search(pat, head_text)
            if m:
                cand = m.group(1).strip()
                cand = re.sub(r'^(?:根据|现将|20\d{2}年[度]?)', '', cand).strip()
                if cand.endswith('教育系统'):
                    cand = cand[:-4] + '教育和体育局'
                elif cand.endswith('卫健系统'):
                    cand = cand[:-4] + '卫生健康局'
                if 4 <= len(cand) <= 30 and not any(w in cand for w in ('这家', '这些', '这个')):
                    return cand

    # 4. Validate raw_company (reject campus forwarding portals when title doesn't match them)
    if (
        comp
        and comp not in CAMPUS_PORTAL_HOSTS
        and comp != cleaned_title
        and not comp.endswith('公')
        and len(comp) <= 32
    ):
        # If raw_company is a university name, only trust it if the title actually refers to that university
        if re.search(r'大学|学院', comp) and comp[:4] not in cleaned_title and '附属' not in cleaned_title:
            pass
        else:
            return comp

    src_prefix = (source_name or '').split(' · ')[0].strip()
    if src_prefix and src_prefix not in CAMPUS_PORTAL_HOSTS:
        return src_prefix
    return '山东省人力资源和社会保障厅' if '山东' in cleaned_title or '省属' in cleaned_title else '官方招考主管部门'


def infer_bianzhi_types(title: str, text: str = '') -> List[str]:
    combined = f'{title}\n{text[:3000]}'
    types: List[str] = []
    if re.search(r'选调生|选调应届|优选选调|常规选调', combined):
        types.append('选调生')
    if re.search(r'考试录用公务员|公务员招录|公务员考试|中央机关及其直属机构|公开遴选公务员|选调公务员|行政编', combined):
        types.append('公务员（行政编）')
    if re.search(r'参照公务员法|参公管理|参公单位', combined):
        types.append('参公管理')
    if re.search(r'军队文职|文职人员|部队文职|战区.*文职', combined):
        types.append('军队文职')
    if re.search(r'三支一扶|西部计划|社区工作者|城乡社区|网格员|特岗教师|基层服务', combined):
        types.append('三支一扶 / 基层项目')
    if re.search(r'控制总量|人员控制总量|备案制|员额制', combined):
        types.append('控制总量 / 备案制')
    if re.search(r'中小学.*教师|幼儿园.*教师|教育系统.*公开招聘|教体局.*招聘|公开招聘.*教师|教师公开招聘|公费师范', combined):
        types.append('教师编')
    if re.search(r'卫生健康|卫健|医院.*公开招聘|医疗卫生|妇幼保健|疾控中心|医共体', combined):
        types.append('医疗卫生编')
    if re.search(r'引进.*人才|青年人才|急需紧缺人才|高层次人才|优才计划|硕博优选|人才直通车', combined):
        types.append('高层次 / 紧缺人才')
    if re.search(r'事业单位|事业编|全额拨款|差额补贴|财政拨款|省属事业|市属事业', combined) or not types:
        if '事业编' not in types:
            types.append('事业编')
    return types


def infer_exam_category(title: str, text: str = '') -> str:
    combined = f'{title}\n{text[:1500]}'
    if re.search(r'中央机关及其直属机构|国家公务员|国考', combined):
        return '公务员国考'
    if re.search(r'选调生|选调应届优秀|鲁选|青年人才选调', title):
        return '选调生招录'
    if re.search(r'考试录用公务员|省级机关及其直属机构|省考|公务员招考|公开遴选公务员|选调公务员', combined):
        return '公务员省考'
    if re.search(r'军队文职|公开招考.*文职人员|战区.*文职|文职方阵|直接引进文职人员', combined):
        return '军队文职招考'
    if re.search(r'三支一扶|西部计划|社区工作者|网格员|特岗教师', combined):
        return '三支一扶 / 基层'
    if re.search(r'初级综合类|统一公开招聘|事业单位统考|省属事业单位公开招聘', title):
        return '事业单位统考'
    if re.search(r'教育系统|教体局|教育和体育局|中小学教师|幼儿教师|公开招聘.*教师|教师招考|公费师范|附属小学|附属学校', title):
        return '教师公开招聘'
    if re.search(r'卫健|卫生健康|医院|医疗卫生|妇幼保健|疾控|中医药|公共卫生|精神卫生|荣军优抚', title):
        return '医疗卫生招聘'
    if re.search(r'大学|学院|研究院|科学院|科研院所|技师学院|党校', title) and not re.search(r'毕业生|直通名校', title):
        return '高校 / 科研院所'
    if re.search(r'引进.*人才|青年人才|急需紧缺|优才|高层次人才|人才引进|硕博', title):
        return '人才引进 / 优才'
    return '事业单位单招'


def infer_notice_role(title: str) -> str:
    if re.search(r'报名人数|报名情况|核减|取消.*计划|改报', title):
        return '报名统计'
    if re.search(r'准考证|笔试通知|笔试安排|笔试时间|笔试考点|笔试温馨', title) and '报名时间' not in title:
        return '准考证/笔试'
    if re.search(r'成绩查询|笔试成绩|综合成绩|面试成绩|合格分数线|进入面试范围|入围人员名单|(?:进入|入围)?面试(?:人员)?名单|进面(?:人员)?名单', title):
        return '成绩/进面'
    if re.search(r'资格审查|资格复审|面试公告|面试通知|面试安排|面试时间|面试有关事宜|面谈', title):
        return '资格复审/面试'
    if re.search(r'体检|考察|政审|递补|拟聘用|拟录用|拟录取|公示', title):
        return '体检/递补/公示'
    if re.search(r'补充公告|更正公告|延期|延长报名', title):
        return '补充公告'
    return '招考简章'


def _exam_max_year() -> int:
    return max(2030, dt.datetime.now(TZ).year + 5)


def _normalize_cn_date(year_str: str, month_str: str, day_str: str) -> Optional[str]:
    try:
        y = int(year_str)
        m = int(month_str)
        d = int(day_str)
        max_year = _exam_max_year()
        if 2024 <= y <= max_year and 1 <= m <= 12 and 1 <= d <= 31:
            return dt.date(y, m, d).isoformat()
    except Exception:
        pass
    return None


def extract_exam_schedule(text: str, published_at: Optional[str] = None) -> Dict[str, Any]:
    """Extract the registration window and dated exam milestones."""
    max_year = _exam_max_year()
    raw_pub = (published_at or '').strip()
    pub_year = raw_pub[:4]
    valid_pub_year = pub_year if (re.fullmatch(r'20\d{2}', pub_year) and 2024 <= int(pub_year) <= max_year) else ''
    valid_published = raw_pub if (valid_pub_year and re.match(r'^20\d{2}-\d\d-', raw_pub)) else ''
    default_year = valid_pub_year or str(dt.datetime.now(TZ).year)

    schedule: Dict[str, Any] = {
        'reg_start': None,
        'reg_end': None,
        'audit_end': None,
        'payment_end': None,
        'admit_card_start': None,
        'written_exam_date': None,
        'interview_date': None,
        'reg_mode': 'window',
        'rolling_until': None,
        'raw_evidence': [],
    }
    explicit_reg_range = False

    def milestone(year, month, day):
        # A January milestone in a year-end notice often omits the new year.
        anchor = schedule['reg_start'] or schedule['reg_end'] or valid_published
        if not year and re.match(r'^20\d{2}-\d\d-', anchor):
            year = anchor[:4]
            if int(anchor[5:7]) >= 10 and int(month) <= 3:
                year = str(int(year) + 1)
        return _normalize_cn_date(year or default_year, month, day)

    # Split on both line breaks and Chinese sentence punctuation so space-collapsed bodies still parse cleanly
    segments = [
        re.sub(r'\s+', ' ', seg).strip()
        for seg in re.split(r'[\r\n。；;！!]+', text or '')
        if seg and seg.strip()
    ]
    for line in segments:
        if any(k in line for k in ('报名时间', '网上报名', '提交报名', '报名起止', '查询时间', '初审时间', '资格初审', '资格审核', '缴费时间', '网上缴费', '报名确认', '准考证', '笔试时间')):
            if 8 <= len(line) <= 160 and len(schedule['raw_evidence']) < 6 and line not in schedule['raw_evidence']:
                schedule['raw_evidence'].append(line)

        # 1. Registration window: e.g. 报名时间：2026年3月18日9:00—3月22日16:00 or 提交报名申请...2026年11月6日9︰00至11月9日16︰00
        if not schedule['reg_end'] and re.search(r'报名(?:时间|截止|起止|期限|方式及时间)|网上报名|提交报名(?:申请|信息)', line):
            range_m = re.search(
                rf'(?:(20\d{{2}})\s*年\s*)?(\d{{1,2}})\s*月\s*(\d{{1,2}})\s*日(?:\s*\d{{1,2}}[：:︰时]\d{{0,2}}分?)?\s*{RANGE_SEP}\s*(?:(20\d{{2}})\s*年\s*)?(?:(\d{{1,2}})\s*月\s*)?(\d{{1,2}})\s*日',
                line,
            )
            if range_m:
                y1_explicit = range_m.group(1)
                m1 = range_m.group(2)
                d1 = range_m.group(3)
                y2_explicit = range_m.group(4)
                m2 = range_m.group(5) or m1
                d2 = range_m.group(6)
                start_date = milestone(y1_explicit, m1, d1)
                if y1_explicit:
                    y1_int = int(y1_explicit)
                    if not (2024 <= y1_int <= max_year):
                        # Out-of-range explicit start year (e.g. historical 2008 or sentinel 2099):
                        # never fall back to default_year and fabricate a current-year deadline.
                        end_date = _normalize_cn_date(y2_explicit, m2, d2) if y2_explicit else None
                    else:
                        y2 = y2_explicit or str(y1_int + (int(m2) < int(m1)))
                        end_date = _normalize_cn_date(y2, m2, d2)
                else:
                    y1 = (start_date or default_year)[:4]
                    y2 = y2_explicit or str(int(y1) + (int(m2) < int(m1)))
                    end_date = _normalize_cn_date(y2, m2, d2)
                if start_date:
                    schedule['reg_start'] = start_date
                if end_date:
                    schedule['reg_end'] = end_date
                    explicit_reg_range = True
            else:
                iso_m = re.findall(r'(20\d{2})[-.](\d{1,2})[-.](\d{1,2})', line)
                if len(iso_m) >= 2:
                    schedule['reg_start'] = _normalize_cn_date(*iso_m[0])
                    schedule['reg_end'] = _normalize_cn_date(*iso_m[1])
                    explicit_reg_range = True
                elif len(iso_m) == 1 and re.search(r'截止|截至|前|起?\s*(?:至|到)', line):
                    schedule['reg_end'] = _normalize_cn_date(*iso_m[0])
                else:
                    single_cn = re.search(
                        r'(?:截止|截至|(?:自(?:本)?(?:公告|简章)?发布之日|即日起|发布之日|简章发布之日)起?\s*(?:至|到|—|-|~|–))\s*[^0-9]{0,8}?(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日',
                        line,
                    )
                    if single_cn:
                        schedule['reg_end'] = milestone(*single_cn.groups())

        if not schedule['reg_start'] and not schedule['reg_end']:
            start_only = re.search(
                r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日(?:\s*\d{1,2}[：:︰时]\d{0,2}分?)?\s*(?:起(?:开始)?|开始)(?:网上)?报名',
                line,
            )
            if start_only:
                start_date = milestone(*start_only.groups())
                if start_date:
                    schedule['reg_start'] = start_date
                    if 8 <= len(line) <= 160 and len(schedule['raw_evidence']) < 6 and line not in schedule['raw_evidence']:
                        schedule['raw_evidence'].append(line)

        # 2. Audit window
        if not schedule['audit_end'] and re.search(r'查询时间|资格初审|初审时间', line):
            dates = re.findall(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日', line)
            if dates:
                last = dates[-1]
                schedule['audit_end'] = milestone(*last)

        # 3. Payment window
        if not schedule['payment_end'] and re.search(r'缴费时间|网上缴费|报名确认|缴费确认|缴纳.*费|缴费截止', line):
            dates = re.findall(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日', line)
            if dates:
                last = dates[-1]
                schedule['payment_end'] = milestone(*last)

        # 4. Admit card printing
        if not schedule['admit_card_start'] and re.search(r'准考证.*打印|打印准考证|领取准考证', line):
            dates = re.findall(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日', line)
            if dates:
                first = dates[0]
                schedule['admit_card_start'] = milestone(*first)

        # 5. Written exam date
        if not schedule['written_exam_date'] and re.search(r'笔试时间|笔试定于|统一笔试', line):
            dates = re.findall(r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日', line)
            if dates:
                first = dates[0]
                schedule['written_exam_date'] = milestone(*first)

        if not schedule['interview_date']:
            day = r'(?:(20\d{2})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日'
            planned = re.search(rf'定于\s*{day}[^，,]{{0,24}}(?:进行|组织|举行|开展)面试', line)
            labelled = re.search(rf'面试(?:时间|日期|定于)[：:\s为]*{day}', line)
            match = planned or labelled
            if match:
                year, month, date = match.groups()
                schedule['interview_date'] = milestone(year, month, date)

    if ROLLING_RE.search(text or ''):
        schedule['reg_mode'] = 'rolling'
        until_m = UNTIL_RE.search(text or '')
        if until_m:
            schedule['rolling_until'] = milestone(*until_m.groups()[:3])
        if not explicit_reg_range:
            schedule['reg_end'] = None
    else:
        schedule['reg_mode'] = 'window'

    return schedule


def extract_exam_subjects(title: str, text: str) -> List[str]:
    combined = f'{title}\n{text[:5000]}'
    subjects: List[str] = []
    rules = [
        ('行测', r'行政职业能力测验|行测'),
        ('申论', r'申论'),
        ('公基', r'公共基础知识|公基'),
        ('职测', r'职业能力倾向测验|职测'),
        ('综应', r'综合应用能力|综应'),
        ('综合写作', r'综合写作|公文写作|材料写作'),
        ('教基/教学', r'教育基础知识|教育理论|教材教法|试讲|说课'),
        ('医基/临床', r'医药卫生|医学基础知识|卫生专业知识|临床医学|护理学专业知识'),
        ('专业科目', r'专业知识|专业科目考试|专业能力测试'),
        ('直接面试/面谈', r'免笔试|直接面试|直接考核|面谈方式'),
    ]
    for label, pat in rules:
        if re.search(pat, combined):
            subjects.append(label)
    if not subjects:
        if '公务员' in combined or '选调' in combined:
            subjects = ['行测', '申论']
        elif '教师' in title or '教育' in title:
            subjects = ['公基', '教基/教学']
        elif '医院' in title or '卫健' in title or '医疗' in title or '卫生' in title:
            subjects = ['公基', '医基/临床']
        else:
            subjects = ['公基', '综合写作']
    return subjects[:4]


def _detect_exam_table_header(
    grid: List[List[str]],
) -> Optional[Tuple[int, int, int, Dict[str, int], List[Tuple[str, int]]]]:
    """Detect the best header row span and column mapping for an exam position table."""
    if not grid:
        return None

    def header_token(val: Any) -> str:
        return re.sub(r'\s+', '', clean_exam_cell(val))

    def is_header_row(cells: List[str]) -> bool:
        non_empty = [header_token(c) for c in cells if header_token(c)]
        if len(non_empty) < 2:
            return False
        hits = sum(
            1
            for c in non_empty
            if EXAM_HEADER_KEYWORD.fullmatch(c)
            or COL_POS_NAME.search(c)
            or COL_MAJORS.search(c)
            or COL_EMPLOYER.search(c)
            or COL_COUNT.search(c)
            or COL_EDUCATION.search(c)
        )
        return hits >= 2 and (hits >= len(non_empty) // 2 or hits >= 5) and all(len(c) <= 45 for c in non_empty)

    best_header: Optional[Tuple[int, int, int, Dict[str, int], List[Tuple[str, int]]]] = None
    for start_r in range(min(10, len(grid))):
        for depth in (1, 2, 3):
            if start_r + depth > len(grid):
                continue
            if not all(is_header_row(grid[r]) for r in range(start_r, start_r + depth)):
                continue
            max_cols = max(len(grid[r]) for r in range(start_r, start_r + depth))
            composite: List[str] = []
            for c_idx in range(max_cols):
                parts = []
                for r_idx in range(start_r, start_r + depth):
                    if c_idx < len(grid[r_idx]):
                        val = header_token(grid[r_idx][c_idx])
                        if val and val not in parts:
                            parts.append(val)
                composite.append(''.join(parts))

            mapping: Dict[str, int] = {}
            major_cols: List[Tuple[str, int]] = []
            for c_idx, cell in enumerate(composite):
                if not cell:
                    continue
                if 'department' not in mapping and COL_DEPARTMENT.search(cell):
                    mapping['department'] = c_idx
                elif 'employer' not in mapping and COL_EMPLOYER.search(cell):
                    mapping['employer'] = c_idx
                elif 'position_name' not in mapping and COL_POS_NAME.search(cell):
                    mapping['position_name'] = c_idx
                elif 'position_code' not in mapping and COL_POS_CODE.search(cell):
                    mapping['position_code'] = c_idx
                elif 'position_category' not in mapping and COL_POS_CAT.search(cell):
                    mapping['position_category'] = c_idx
                elif 'sub_category' not in mapping and COL_POS_SUBCAT.search(cell):
                    mapping['sub_category'] = c_idx
                elif 'bianzhi' not in mapping and COL_BIANZHI.search(cell):
                    mapping['bianzhi'] = c_idx
                elif 'recruit_count' not in mapping and COL_COUNT.search(cell):
                    mapping['recruit_count'] = c_idx
                elif 'edu_degree' not in mapping and COL_EDU_DEGREE.search(cell):
                    mapping['edu_degree'] = c_idx
                elif 'education' not in mapping and COL_EDUCATION.search(cell):
                    mapping['education'] = c_idx
                elif 'degree' not in mapping and COL_DEGREE.search(cell):
                    mapping['degree'] = c_idx
                elif COL_MAJORS.search(cell):
                    if 'majors' not in mapping:
                        mapping['majors'] = c_idx
                    tier = '研究生' if '研究生' in cell else ('本科' if '本科' in cell else ('专科' if '专科' in cell else ''))
                    major_cols.append((tier, c_idx))
                elif 'political' not in mapping and COL_POLITICAL.search(cell):
                    mapping['political'] = c_idx
                elif 'fresh_grad' not in mapping and COL_FRESH_GRAD.search(cell):
                    mapping['fresh_grad'] = c_idx
                elif 'age' not in mapping and COL_AGE.search(cell):
                    mapping['age'] = c_idx
                elif 'hukou' not in mapping and COL_HUKOU.search(cell):
                    mapping['hukou'] = c_idx
                elif 'city' not in mapping and COL_CITY.search(cell):
                    mapping['city'] = c_idx
                elif 'county' not in mapping and COL_COUNTY.search(cell):
                    mapping['county'] = c_idx
                elif 'subjects' not in mapping and COL_SUBJECTS.search(cell):
                    mapping['subjects'] = c_idx
                elif 'ratio' not in mapping and COL_RATIO.search(cell):
                    mapping['ratio'] = c_idx
                elif 'phone' not in mapping and COL_PHONE.search(cell):
                    mapping['phone'] = c_idx
                elif 'notes' not in mapping and COL_NOTES.search(cell):
                    mapping['notes'] = c_idx

            if ('position_name' in mapping or 'majors' in mapping or 'employer' in mapping) and len(mapping) >= 2:
                score = len(mapping) * 10 + depth
                if best_header is None or score > best_header[0]:
                    best_header = (score, start_r, depth, mapping, major_cols)

    return best_header


def parse_exam_table_grid(
    grid: List[List[str]],
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
) -> List[Dict[str, Any]]:
    """Parse a 2D table grid from an exam announcement or XLSX/PDF attachment into ExamPositionRow items."""
    if not grid or len(grid) < 2:
        return []

    best_header = _detect_exam_table_header(grid)
    if not best_header:
        return []

    _, start_r, depth, col, major_cols_best = best_header
    data_start = start_r + depth
    rows_out: List[Dict[str, Any]] = []

    def get_col(row: List[str], key: str) -> str:
        idx = col.get(key)
        if idx is None or idx >= len(row):
            return ''
        return clean_exam_cell(row[idx])

    for r_idx in range(data_start, len(grid)):
        row = grid[r_idx]
        if not row or all(not clean_exam_cell(c) for c in row):
            continue
        pos_name = get_col(row, 'position_name')
        employer = get_col(row, 'employer') or default_employer
        department = get_col(row, 'department') or employer
        if len(major_cols_best) > 1:
            major_parts: List[str] = []
            for tier, m_idx in major_cols_best:
                val = clean_exam_cell(row[m_idx]) if m_idx < len(row) else ''
                if val and val not in ('/', '-', '—', '--', '无'):
                    major_parts.append(f'{tier}：{val}' if tier else val)
            major_raw = major_parts[0].split('：', 1)[-1] if len(major_parts) == 1 else '；'.join(major_parts)
        else:
            major_raw = get_col(row, 'majors')

        # Skip summary/total/note rows
        first_non_empty = next((clean_exam_cell(c) for c in row if clean_exam_cell(c)), '')
        if re.search(r'^(?:合计|总计|小计|汇总|注[：:]|说明[：:]|填表说明)', first_non_empty) or re.search(
            r'^(?:合计|总计|小计|汇总|注[：:])', pos_name or employer or department
        ):
            continue
        if not pos_name and not major_raw and not get_col(row, 'employer') and not get_col(row, 'position_category'):
            continue

        edu = get_col(row, 'education') or get_col(row, 'edu_degree') or ''
        if edu and INVALID_EXAM_EDU_RE.match(re.sub(r'\s+', '', edu)):
            edu = ''
        deg = get_col(row, 'degree')
        if not deg and '学位' in edu:
            deg = edu

        raw_count = get_col(row, 'recruit_count')
        count_m = re.search(r'(\d+)', raw_count)
        recruit_count: Optional[int] = int(count_m.group(1)) if count_m else None
        if recruit_count is not None and (recruit_count <= 0 or recruit_count > 5000):
            recruit_count = None

        raw_city = get_col(row, 'city')
        raw_county = get_col(row, 'county')
        if raw_city and raw_county:
            if raw_county in raw_city:
                city_val = raw_city
            elif raw_city in raw_county:
                city_val = raw_county
            else:
                city_val = f'{raw_city}{raw_county}'
        else:
            city_val = raw_city or raw_county or default_city
        if not city_val:
            detected_cities = cities_in_text(f'{department} {employer} {pos_name}', infer_counties=True)
            if detected_cities:
                city_val = detected_cities[0]

        raw_bz = get_col(row, 'bianzhi')
        bz = default_bianzhi
        if raw_bz:
            if '控制总量' in raw_bz or '备案' in raw_bz:
                bz = '控制总量 / 备案制'
            elif '参公' in raw_bz:
                bz = '参公管理'
            elif '行政' in raw_bz or '公务员' in raw_bz:
                bz = '公务员（行政编）'

        employer_val = employer or department or '用人单位见简章'
        pos_cat_val = get_col(row, 'position_category')
        sub_cat_val = get_col(row, 'sub_category')
        fallback_name = ''
        if sub_cat_val and sub_cat_val not in ('/', '-', '—', '--', '无') and is_valid_exam_position_name(sub_cat_val):
            fallback_name = sub_cat_val
        elif pos_cat_val:
            fallback_name = pos_cat_val
        pos_name_val = pos_name or fallback_name or '公开招聘岗位'
        if not is_valid_exam_position_name(pos_name_val):
            continue
        pos_code_val = get_col(row, 'position_code')
        row_id = compute_position_row_id(exam_id, pos_code_val, employer_val, pos_name_val)

        rows_out.append({
            'row_id': row_id,
            'exam_id': exam_id,
            'department': department or employer or '招考主管部门',
            'employer': employer_val,
            'position_name': pos_name_val,
            'position_code': pos_code_val,
            'position_category': pos_cat_val,
            'bianzhi': bz,
            'recruit_count': recruit_count,
            'city': city_val or '',
            'education': edu,
            'degree': deg or '',
            'majors': split_majors(major_raw) if major_raw else [],
            'major_raw': major_raw or '',
            'political_status': get_col(row, 'political') or '',
            'fresh_grad_rule': get_col(row, 'fresh_grad') or '',
            'age_limit': get_col(row, 'age') or '',
            'hukou_rule': get_col(row, 'hukou') or '',
            'exam_ratio': get_col(row, 'ratio') or '',
            'exam_subjects': get_col(row, 'subjects'),
            'other_conditions': get_col(row, 'notes')[:160],
            'contact_phone': get_col(row, 'phone'),
            'source': 'table',
        })

    assign_stable_row_ids(exam_id, rows_out)
    return rows_out


def compute_position_row_id(
    exam_id: str,
    position_code: str,
    employer: str,
    position_name: str,
) -> str:
    raw = f"{exam_id}|{position_code or ''}|{employer or ''}|{position_name or ''}"
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def assign_stable_row_ids(exam_id: str, rows: List[Dict[str, Any]]) -> None:
    seen: Dict[str, int] = {}
    for row in rows:
        row['exam_id'] = exam_id
        base_id = compute_position_row_id(
            exam_id=exam_id,
            position_code=str(row.get('position_code') or ''),
            employer=str(row.get('employer') or ''),
            position_name=str(row.get('position_name') or ''),
        )
        count = seen.get(base_id, 0) + 1
        seen[base_id] = count
        row['row_id'] = base_id if count == 1 else f'{base_id}-{count}'


def parse_exam_excel_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
) -> List[Dict[str, Any]]:
    """Parse an XLSX attachment into ExamPositionRow items."""
    if not file_bytes:
        return []
    rows: List[Dict[str, Any]] = []
    if openpyxl is not None:
        wb = None
        try:
            wb = openpyxl.load_workbook(io.BytesIO(file_bytes), read_only=True, data_only=True)
            for sheet_name in wb.sheetnames:
                sheet = wb[sheet_name]
                grid = [[clean_exam_cell(c) for c in r] for r in sheet.iter_rows(values_only=True)]
                parsed = parse_exam_table_grid(
                    grid,
                    exam_id=exam_id,
                    default_bianzhi=default_bianzhi,
                    default_city=default_city,
                    default_employer=default_employer,
                )
                for p in parsed:
                    p['source_file'] = filename or sheet_name
                    p['source'] = 'attachment'
                rows.extend(parsed)
        except Exception:
            pass
        finally:
            try:
                if wb is not None:
                    wb.close()
            except Exception:
                pass
    if rows:
        assign_stable_row_ids(exam_id, rows)
    else:
        # Fallback to generic parse_excel_bytes
        generic = parse_excel_bytes(file_bytes, filename=filename)
        for p in generic:
            rows.append(p)
    return rows


def parse_exam_pdf_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
) -> List[Dict[str, Any]]:
    """Parse a PDF attachment into ExamPositionRow items, supporting wrapped headers and multi-page continuations."""
    if not file_bytes:
        return []
    rows: List[Dict[str, Any]] = []
    if fitz is not None:
        doc = None
        last_header_rows: List[List[str]] = []
        try:
            with FITZ_LOCK:
                doc = fitz.open(stream=file_bytes, filetype='pdf')
                for page_idx in range(min(len(doc), 15)):
                    page = doc[page_idx]
                    try:
                        tables = page.find_tables()
                        if tables and tables.tables:
                            for t in tables.tables:
                                grid = [[clean_exam_cell(c) for c in r] for r in t.extract()]
                                if not grid:
                                    continue
                                detected = _detect_exam_table_header(grid)
                                effective_grid = grid
                                if detected is not None:
                                    _, start_r, depth, _, _ = detected
                                    last_header_rows = grid[start_r:start_r + depth]
                                elif last_header_rows and len(grid[0]) == len(last_header_rows[-1]):
                                    effective_grid = last_header_rows + grid
                                parsed = parse_exam_table_grid(
                                    effective_grid,
                                    exam_id=exam_id,
                                    default_bianzhi=default_bianzhi,
                                    default_city=default_city,
                                    default_employer=default_employer,
                                )
                                for p in parsed:
                                    p['source_file'] = filename or f'第{page_idx + 1}页'
                                    p['source'] = 'attachment'
                                rows.extend(parsed)
                    except Exception:
                        pass
        except Exception:
            pass
        finally:
            try:
                if doc is not None:
                    with FITZ_LOCK:
                        doc.close()
            except Exception:
                pass
    if rows:
        assign_stable_row_ids(exam_id, rows)
    else:
        generic = parse_pdf_bytes(file_bytes, filename=filename, max_pages=15)
        for p in generic:
            cand_name = clean_cell(p.get('position_name') or p.get('name') or '')
            cand_edu = clean_cell(p.get('education') or '')
            if not is_valid_exam_position_name(cand_name):
                continue
            if cand_edu and INVALID_EXAM_EDU_RE.match(re.sub(r'\s+', '', cand_edu)):
                continue
            p['exam_id'] = exam_id
            p['position_name'] = cand_name
            p.setdefault('bianzhi', default_bianzhi)
            p.setdefault('city', default_city)
            p.setdefault('employer', default_employer)
            p.setdefault('department', '')
            p.setdefault('political_status', '')
            p.setdefault('fresh_grad_rule', '')
            p.setdefault('major_raw', '、'.join(p.get('majors') or []))
            p['source_file'] = filename or p.get('source_file') or 'PDF附件'
            p['source'] = 'attachment'
            rows.append(p)
        if rows:
            assign_stable_row_ids(exam_id, rows)
    return rows


def parse_exam_docx_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
) -> List[Dict[str, Any]]:
    """Parse a DOCX attachment's WordprocessingML tables into ExamPositionRow items."""
    if not file_bytes:
        return []
    rows: List[Dict[str, Any]] = []
    w_ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
            if 'word/document.xml' not in zf.namelist():
                return []
            xml_bytes = zf.read('word/document.xml')
            if len(xml_bytes) > 15_000_000:
                return []
            root = ET.fromstring(xml_bytes)
    except Exception:
        return []

    for tbl in root.iter(f'{w_ns}tbl'):
        grid: List[List[str]] = []
        prev_row: List[str] = []
        for tr in tbl.findall(f'{w_ns}tr'):
            row_cells: List[str] = []
            col_idx = 0
            for tc in tr.findall(f'{w_ns}tc'):
                para_texts = []
                for p_el in tc.findall(f'{w_ns}p'):
                    p_txt = ''.join(t.text or '' for t in p_el.iter(f'{w_ns}t')).strip()
                    if p_txt:
                        para_texts.append(p_txt)
                cell_text = clean_cell(' '.join(para_texts))
                span = 1
                is_vmerge_cont = False
                tc_pr = tc.find(f'{w_ns}tcPr')
                if tc_pr is not None:
                    gs = tc_pr.find(f'{w_ns}gridSpan')
                    if gs is not None:
                        val = gs.attrib.get(f'{w_ns}val') or gs.attrib.get('val') or '1'
                        if str(val).isdigit():
                            span = max(1, min(20, int(val)))
                    vm = tc_pr.find(f'{w_ns}vMerge')
                    if vm is not None:
                        vm_val = vm.attrib.get(f'{w_ns}val') or vm.attrib.get('val') or ''
                        if vm_val != 'restart':
                            is_vmerge_cont = True
                if is_vmerge_cont and not cell_text and col_idx < len(prev_row):
                    cell_text = prev_row[col_idx]
                row_cells.extend([cell_text] * span)
                col_idx += span
            if row_cells:
                prev_row = row_cells
                grid.append(row_cells)
        parsed = parse_exam_table_grid(
            grid,
            exam_id=exam_id,
            default_bianzhi=default_bianzhi,
            default_city=default_city,
            default_employer=default_employer,
        )
        for p in parsed:
            p['source_file'] = filename or 'Word岗位表'
            p['source'] = 'attachment'
        rows.extend(parsed)
    return rows


def _format_xls_cell(cell_type: int, value: Any) -> str:
    if value is None:
        return ''
    # XL_CELL_NUMBER == 2 in xlrd: avoid turning integer codes/counts like 202601 into "202601.0"
    if cell_type == 2 and isinstance(value, float):
        if value.is_integer():
            return str(int(value))
    return clean_exam_cell(value)


def parse_exam_xls_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
) -> List[Dict[str, Any]]:
    """Parse a legacy BIFF8 .xls (or HTML-table-disguised .xls) attachment into ExamPositionRow items."""
    if not file_bytes:
        return []
    rows: List[Dict[str, Any]] = []

    # 1. Try binary BIFF8 via xlrd when OLE2 signature or xlrd available
    if xlrd is not None and file_bytes[:4] == b'\xd0\xcf\x11\xe0':
        try:
            book = xlrd.open_workbook(file_contents=file_bytes)
            for sheet in book.sheets():
                grid: List[List[str]] = []
                for r_idx in range(min(sheet.nrows, 5000)):
                    row_vals = [
                        _format_xls_cell(sheet.cell_type(r_idx, c_idx), sheet.cell_value(r_idx, c_idx))
                        for c_idx in range(min(sheet.ncols, 60))
                    ]
                    grid.append(row_vals)
                parsed = parse_exam_table_grid(
                    grid,
                    exam_id=exam_id,
                    default_bianzhi=default_bianzhi,
                    default_city=default_city,
                    default_employer=default_employer,
                )
                for p in parsed:
                    p['source_file'] = filename or sheet.name
                    p['source'] = 'attachment'
                rows.extend(parsed)
            if rows:
                return rows
        except Exception:
            pass

    # 2. Fallback: government CMS portals often export HTML <table> files with .xls extension
    head = file_bytes[:512].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if BeautifulSoup is not None and (b'<table' in head or b'<html' in head or b'<tr' in head):
        try:
            text = ''
            for enc in ('utf-8', 'gb18030'):
                try:
                    text = file_bytes.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text:
                soup = BeautifulSoup(text, 'html.parser')
                for tbl in soup.find_all('table'):
                    grid = _table_to_grid(tbl)
                    parsed = parse_exam_table_grid(
                        grid,
                        exam_id=exam_id,
                        default_bianzhi=default_bianzhi,
                        default_city=default_city,
                        default_employer=default_employer,
                    )
                    for p in parsed:
                        p['source_file'] = filename or '表格附件'
                        p['source'] = 'attachment'
                    rows.extend(parsed)
        except Exception:
            pass
    return rows


INVALID_EXAM_POS_NAME_RE = re.compile(
    r'^(?:[\d.\-—/序号]+|序号|类别|岗位|岗位名称|职位名称|招聘岗位|招聘职位|拟聘岗位|岗位性质|岗位类别|岗位等级|岗位分项|'
    r'职位属性|岗位代码|职位代码|岗位编号|职位编号|岗位简介|职位简介|'
    r'招聘单位|用人单位|单位名称|工作单位|聘用单位|主管部门|所属部门|招录机关|'
    r'招聘人|招聘人数|招录人数|招募人数|计划人数|拟聘人数|需求人数|招聘计划|招录计划|录用计划|'
    r'要求|学历|学历要求|学位|学位要求|学历学位|专业|专业要求|专业范围|专业目录|'
    r'政治面貌|年龄|年龄要求|户籍|户籍要求|招聘对象|招录对象|招聘范围|生源范围|基层工作经历|服务年限|'
    r'经费形式|编制性质|编制类型|工作地点|报考条件|资格条件|咨询电话|联系电话|开考比例|笔试科目|'
    r'其他条件|备注|等级|成绩|笔试成绩|面试成绩|'
    r'面试分数|综合成绩|总成绩|姓名|准考证号|排名|名次|合计|总计|小计)$'
)
ANNOUNCEMENT_TITLE_POS_RE = re.compile(
    r'(?:(?:20\d{2}年|公开招聘|公开招考|公开选聘|公开遴选|考试录用|人才引进|选调生|事业单位).*'
    r'(?:公告|简章|通知|启事|汇总表|一览表|计划表|岗位表|职位表)$|'
    r'^(?:附件\d*[：:、.\s]*)?.*(?:岗位汇总表|职位汇总表|岗位一览表|职位一览表|岗位计划表|职位计划表|'
    r'招聘岗位表|招录职位表|岗位统计表|职位统计表)$)'
)
INVALID_EXAM_EDU_RE = re.compile(
    r'^(?:[\d.\-—/]+|序号|类别|等级|要求|学历|学历要求|学位|学位要求|学历学位|'
    r'招聘单位|用人单位|主管部门|岗位名称|职位名称|岗位代码|职位代码|备注)$'
)


def is_valid_exam_position_name(name: str) -> bool:
    cleaned = clean_cell(name)
    if not cleaned or len(cleaned) > 60:
        return False
    compact = re.sub(r'\s+', '', cleaned)
    if not compact:
        return False
    if INVALID_EXAM_POS_NAME_RE.match(compact):
        return False
    if ANNOUNCEMENT_TITLE_POS_RE.search(compact):
        return False
    if re.search(r'^20\d{2}年.*(?:公开招聘|公开招考|公开选聘|公开遴选|考试录用|人才引进)', compact):
        return False
    if re.fullmatch(r'[\d\W_]+', compact):
        return False
    return True


MAX_ZIP_MEMBERS = 30
MAX_ZIP_TOTAL_UNCOMPRESSED = 25 * 1024 * 1024
NON_POS_ZIP_MEMBER_RE = re.compile(
    r'报名登记表|报名表|推荐表|诚信承诺书|同意.*报考|网站网址一览表|报考指南|操作说明|考试大纲',
    re.I,
)
HTML_PAGE_ATTACHMENT_URL_RE = re.compile(r'\.(?:s?html?)(?:[?#]|$)', re.I)
JUNK_ATTACHMENT_URL_RE = re.compile(
    r'bszs\.conac\.cn|zfwzgl\.www\.gov\.cn/exposure/jiucuo|rsks\.class\.com\.cn|'
    r'(?:huatu|offcn|fenbi)\.com|'
    r'AdminLogin\.aspx|BlankPage\.aspx|PharmacyWindow\.aspx|/Index\.aspx$|'
    r'cpta\.com\.cn/(?:promise|testPlan|certQuery|syllabus)\.html|'
    r'fileTypeImages/icon_|/module/jslib/icons/|/channels/ch\d+/?$|'
    r'/cms_files/filemanager/\d+/picture/|'
    r'gov\.cn/zhuanti/|(?:/statics/images/|/img/|/picture/)(?:[^?#]*?)(?:\.png|\.jpg|\.jpeg|\.gif)(?:[?#]|$)|'
    r'(?:^|[/_-])(?:search|dayin[-_]?icon|share[-_]?icon|print[-_]?icon|close[-_]?icon|'
    r'icon[-_]?(?:print|share|search|dayin|weixin|weibo|qq)|'
    r'wechat|wx|qrcode|flogo|logo|foot-tel|foot-address|foot-car|inside-location|inside-icon|nav(?:-img)?)'
    r'\.(?:png|jpg|jpeg|gif|svg|ico)(?:[?#]|$)',
    re.I,
)
POSITION_ATT_TITLE_RE = re.compile(r'岗位|职位|计划|汇总|需求|一览|简章附表|招聘名额', re.I)
NON_POSITION_ATT_TITLE_RE = re.compile(
    r'报名登记表|报名表|推荐表|政审表|考察表|体检表|审批表|身份认定表|诚信承诺书|同意报考|'
    r'专业目录|报考指南|操作说明|笔试大纲|考试大纲|网站网址一览表|网址一览表|技能测试要求|测试要求|应聘须知|证明模板',
    re.I,
)


def is_position_table_attachment(att: Dict[str, Any]) -> bool:
    title = str(att.get('title') or '').strip()
    url = str(att.get('url') or '').strip()
    if not url or not title:
        return False
    if JUNK_ATTACHMENT_URL_RE.search(url) or HTML_PAGE_ATTACHMENT_URL_RE.search(url):
        return False
    if NON_POSITION_ATT_TITLE_RE.search(title) and not re.search(
        r'(?:岗位|职位|计划|需求)(?:汇总|一览|统计|信息|目录)?表',
        title,
    ):
        return False
    if POSITION_ATT_TITLE_RE.search(title):
        return True
    if title in ('官方附件', '附件', '附件1', '附件2') and re.search(
        r'\.(?:xlsx?|pdf|docx?|zip)(?:[?#]|$)', url, re.I
    ):
        return True
    return False


def normalize_exam_attachment_url(url: str, fallback_origin: str = '') -> str:
    """Unwrap SDEI externalLink JWT wrappers and repair root-relative government download paths."""
    raw = (url or '').strip()
    if not raw:
        return ''
    try:
        parts = urllib.parse.urlsplit(raw)
    except Exception:
        return raw

    host = (parts.hostname or '').lower()
    # 1. Unwrap school.gxjy.sdei.edu.cn/externalLink?target=<JWT>
    if host.endswith('sdei.edu.cn') and parts.path.endswith('/externalLink'):
        qs = urllib.parse.parse_qs(parts.query)
        token = (qs.get('target') or [''])[0].strip()
        seg_parts = token.split('.')
        if len(seg_parts) >= 2:
            payload_b64 = seg_parts[1]
            payload_b64 += '=' * (-len(payload_b64) % 4)
            try:
                decoded = base64.urlsafe_b64decode(payload_b64.encode('ascii')).decode('utf-8', errors='ignore').strip()
                target_val = ''
                if decoded.startswith(('{', '"')):
                    parsed_json = json.loads(decoded)
                    if isinstance(parsed_json, str):
                        target_val = parsed_json
                    elif isinstance(parsed_json, dict):
                        target_val = str(parsed_json.get('url') or parsed_json.get('target') or '')
                else:
                    target_val = decoded
                if re.match(r'^https?%3A%2F%2F', target_val, re.I):
                    target_val = urllib.parse.unquote(target_val)
                t_split = urllib.parse.urlsplit(target_val)
                if t_split.scheme.lower() in ('http', 'https') and t_split.netloc:
                    return urllib.parse.urlunsplit(t_split)
            except Exception:
                pass

    # 2. Repair root-relative government CMS paths erroneously resolved onto *.sdei.edu.cn
    if host.endswith('sdei.edu.cn'):
        path = parts.path or ''
        if path.startswith('/resource/srst/att/'):
            return urllib.parse.urlunsplit(('http', 'hrss.shandong.gov.cn', path, parts.query, ''))
        # Strip school prefix before EasySite /n.../n.../c.../part/ path when present
        easysite_m = re.match(r'^/[a-z]{2,12}(/n\d+/n\d+/c\d+/part/.+)$', path)
        norm_path = easysite_m.group(1) if easysite_m else path
        if fallback_origin and (
            norm_path.startswith(('/api-gateway/jpaas-', '/module/download/downfile.jsp'))
            or re.match(r'^/n\d+/n\d+/c\d+/part/', norm_path)
        ):
            fb = urllib.parse.urlsplit(fallback_origin)
            if fb.scheme in ('http', 'https') and fb.netloc:
                return urllib.parse.urlunsplit((fb.scheme, fb.netloc, norm_path, parts.query, ''))
        if norm_path.startswith('/api-gateway/jpaas-') and not fallback_origin:
            return urllib.parse.urlunsplit(('http', 'hrss.shandong.gov.cn', norm_path, parts.query, ''))

    return raw


def clean_exam_attachments(attachments: List[Dict[str, Any]], fallback_origin: str = '') -> List[Dict[str, Any]]:
    """Remove website chrome icons, commercial ad links, and duplicate URLs from exam attachments."""
    cleaned: List[Dict[str, Any]] = []
    seen_urls: set[str] = set()
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        url = normalize_exam_attachment_url(str(att.get('url') or '').strip(), fallback_origin=fallback_origin)
        title = str(att.get('title') or '').strip()
        if not url or url in seen_urls:
            continue
        if JUNK_ATTACHMENT_URL_RE.search(url) or HTML_PAGE_ATTACHMENT_URL_RE.search(url):
            continue
        if title in ('官方附件', '') and re.match(r'^https?://(?:(?:www|mohrss|scs)\.)?gov\.cn/?$', url, re.I):
            continue
        if title in ('招聘图片（文字未自动识别）', '查看链接', '官方附件', '') and re.search(
            r'\.(?:gif|svg|ico)(?:\?|$)', url, re.I
        ):
            continue
        seen_urls.add(url)
        cleaned.append({**att, 'url': url})
    return cleaned


def _decode_zip_member_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            name = info.filename.encode('cp437').decode('gbk')
        except Exception:
            pass
    return name


def parse_exam_zip_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
) -> List[Dict[str, Any]]:
    """Safely extract and parse tabular position files (.xlsx/.xls/.docx/.pdf) inside a .zip archive."""
    rows: List[Dict[str, Any]] = []
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
            members = [m for m in zf.infolist() if not m.is_dir()]
            total_uncompressed = 0
            inspected = 0
            for info in members:
                if inspected >= MAX_ZIP_MEMBERS:
                    break
                member_name = _decode_zip_member_name(info)
                base_name = member_name.rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
                if (
                    not base_name
                    or '__MACOSX' in member_name
                    or base_name.startswith(('~$', '.'))
                    or NON_POS_ZIP_MEMBER_RE.search(base_name)
                ):
                    continue
                if not base_name.lower().endswith(('.xlsx', '.xls', '.docx', '.pdf', '.htm', '.html')):
                    continue
                if info.file_size <= 0 or total_uncompressed + info.file_size > MAX_ZIP_TOTAL_UNCOMPRESSED:
                    continue
                inspected += 1
                total_uncompressed += info.file_size
                inner_bytes = zf.read(info)
                if inner_bytes.startswith(b'PK\x03\x04'):
                    # Prevent nested zip archive recursion; allow only OOXML (.xlsx / .docx)
                    try:
                        with zipfile.ZipFile(io.BytesIO(inner_bytes)) as inner_zf:
                            inner_names = set(inner_zf.namelist())
                    except Exception:
                        continue
                    if 'xl/workbook.xml' not in inner_names and 'word/document.xml' not in inner_names and not any(
                        n.startswith('xl/worksheets/') for n in inner_names
                    ):
                        continue
                # Infer unit employer from member filename if present (e.g. "济南市中心医院岗位汇总表.xls")
                member_emp = default_employer
                emp_m = re.search(
                    r'([\u4e00-\u9fa5（）()]{3,24}?(?:医院|中心|学校|学院|研究院|研究所|保健院|疾控中心|卫生院|局|委))',
                    base_name,
                )
                if emp_m and not any(w in emp_m.group(1) for w in ('公开招聘', '事业单位', '招聘单位')):
                    member_emp = emp_m.group(1)
                sub_rows = parse_exam_attachment_bytes(
                    inner_bytes,
                    exam_id=exam_id,
                    default_bianzhi=default_bianzhi,
                    default_city=default_city,
                    default_employer=member_emp,
                    filename=base_name,
                )
                rows.extend(sub_rows)
    except Exception:
        return rows
    return rows


def parse_exam_attachment_bytes(
    file_bytes: bytes,
    exam_id: str,
    default_bianzhi: str = '事业编',
    default_city: str = '',
    default_employer: str = '',
    filename: str = '',
    url: str = '',
) -> List[Dict[str, Any]]:
    """Auto-detect attachment format by magic bytes (with filename/URL fallback) and parse positions."""
    if not file_bytes or len(file_bytes) < 16:
        return []

    # 1. PDF (%PDF-)
    if file_bytes.startswith(b'%PDF-') or b'%PDF-' in file_bytes[:64]:
        return parse_exam_pdf_bytes(
            file_bytes,
            exam_id=exam_id,
            default_bianzhi=default_bianzhi,
            default_city=default_city,
            default_employer=default_employer,
            filename=filename,
        )

    # 2. OOXML ZIP container (PK\x03\x04): distinguish .xlsx vs .docx by internal zip members
    if file_bytes.startswith(b'PK\x03\x04'):
        names: set[str] = set()
        try:
            with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
                names = set(zf.namelist())
        except Exception:
            return []
        if 'xl/workbook.xml' in names or any(n.startswith('xl/worksheets/') for n in names):
            return parse_exam_excel_bytes(
                file_bytes,
                exam_id=exam_id,
                default_bianzhi=default_bianzhi,
                default_city=default_city,
                default_employer=default_employer,
                filename=filename,
            )
        if 'word/document.xml' in names:
            return parse_exam_docx_bytes(
                file_bytes,
                exam_id=exam_id,
                default_bianzhi=default_bianzhi,
                default_city=default_city,
                default_employer=default_employer,
                filename=filename,
            )
        return parse_exam_zip_bytes(
            file_bytes,
            exam_id=exam_id,
            default_bianzhi=default_bianzhi,
            default_city=default_city,
            default_employer=default_employer,
            filename=filename,
        )

    # 3. OLE2 Compound Document (.xls / .doc) or HTML-table-disguised .xls
    if file_bytes.startswith(b'\xd0\xcf\x11\xe0'):
        xls_rows = parse_exam_xls_bytes(
            file_bytes,
            exam_id=exam_id,
            default_bianzhi=default_bianzhi,
            default_city=default_city,
            default_employer=default_employer,
            filename=filename,
        )
        if xls_rows:
            return xls_rows
        # Fallback for legacy binary Word 97-2003 .doc: extract UTF-16LE text runs
        try:
            utf16_chunks = re.findall(
                r'[\u4e00-\u9fa5A-Za-z0-9，。、；：（）()/\-\t\r\n ]{8,}',
                file_bytes.decode('utf-16le', errors='ignore'),
            )
            doc_text = '\n'.join(c.strip() for c in utf16_chunks if re.search(r'[\u4e00-\u9fa5]{2,}', c))
            if len(doc_text) >= 20:
                doc_generic = extract_positions_from_text(doc_text, max_rows=50)
                doc_rows: List[Dict[str, Any]] = []
                for p in doc_generic:
                    pos_name = clean_cell(p.get('position_name') or p.get('name') or '')
                    if not is_valid_exam_position_name(pos_name):
                        continue
                    majors_list = p.get('majors') or []
                    cnt_m = re.search(r'(\d+)', str(p.get('count') or ''))
                    cnt = int(cnt_m.group(1)) if cnt_m else None
                    doc_rows.append({
                        'row_id': compute_position_row_id(exam_id, '', default_employer, pos_name),
                        'exam_id': exam_id,
                        'department': default_employer or '招考主管部门',
                        'employer': default_employer or '用人单位见简章',
                        'position_name': pos_name,
                        'position_code': '',
                        'position_category': '',
                        'bianzhi': default_bianzhi,
                        'recruit_count': cnt if cnt and 0 < cnt <= 5000 else None,
                        'city': p.get('city') or default_city,
                        'education': p.get('education') or '',
                        'degree': '',
                        'majors': majors_list,
                        'major_raw': '、'.join(majors_list),
                        'political_status': '',
                        'fresh_grad_rule': p.get('cohort') or '',
                        'age_limit': '',
                        'hukou_rule': '',
                        'exam_ratio': '',
                        'other_conditions': str(p.get('notes') or '')[:120],
                        'source_file': filename or 'Word附件',
                        'source': 'attachment',
                    })
                if doc_rows:
                    assign_stable_row_ids(exam_id, doc_rows)
                    return doc_rows
        except Exception:
            pass
        return []

    head = file_bytes[:512].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if b'<table' in head or (
        (filename.lower().endswith(('.xls', '.xlsx', '.htm', '.html')) or url.lower().endswith('.xls'))
        and b'<html' in head
    ):
        return parse_exam_xls_bytes(
            file_bytes,
            exam_id=exam_id,
            default_bianzhi=default_bianzhi,
            default_city=default_city,
            default_employer=default_employer,
            filename=filename,
        )

    return []


def compute_exam_stage(
    schedule: Dict[str, Any],
    notice_role: str,
    published_at: Optional[str],
    today_str: str,
) -> str:
    if notice_role != '招考简章':
        if published_at:
            try:
                d_pub = dt.date.fromisoformat(published_at[:10])
                d_today = dt.date.fromisoformat(today_str)
                if (d_today - d_pub).days > 45:
                    return 'ended'
            except Exception:
                pass
        if notice_role == '体检/递补/公示':
            return 'publicity'
        if notice_role in ('成绩/进面', '资格复审/面试'):
            return 'interview_review'
        if notice_role == '准考证/笔试':
            return 'admit_exam'

    reg_mode = schedule.get('reg_mode')
    rolling_until = schedule.get('rolling_until')
    if reg_mode == 'rolling':
        return 'ended' if (rolling_until and today_str > rolling_until) else 'rolling'

    reg_start = schedule.get('reg_start')
    reg_end = schedule.get('reg_end')
    audit_end = schedule.get('audit_end')
    pay_end = schedule.get('payment_end')
    admit_start = schedule.get('admit_card_start')
    exam_date = schedule.get('written_exam_date')
    interview_date = schedule.get('interview_date')

    if reg_start and reg_start > today_str:
        return 'upcoming'
    if reg_end:
        if reg_end >= today_str:
            try:
                d_today = dt.date.fromisoformat(today_str)
                d_end = dt.date.fromisoformat(reg_end[:10])
                if 0 <= (d_end - d_today).days <= 3:
                    return 'closing_soon'
            except Exception:
                pass
            return 'registering'
        # Registration has ended; check subsequent milestones
        if (pay_end and pay_end >= today_str) or (audit_end and audit_end >= today_str):
            return 'payment_confirm'
        if (exam_date and exam_date >= today_str) or (admit_start and admit_start >= today_str):
            return 'admit_exam'
        if interview_date and interview_date >= today_str:
            return 'interview_review'
        return 'ended'

    # No explicit reg_end extracted: mark ended if published > 60 days ago, else unknown
    if published_at:
        try:
            d_pub = dt.date.fromisoformat(published_at[:10])
            d_today = dt.date.fromisoformat(today_str)
            if (d_today - d_pub).days > 60:
                return 'ended'
        except Exception:
            pass
    return 'unknown'


PROSE_NAME_BLACKLIST = {
    '以上', '以下', '硕士及', '博士及', '本科及', '初级', '中级', '高级',
    '岗位', '职位', '人员', '人才', '工作人员', '专业技术人员',
}


def valid_prose_position_name(name: str) -> bool:
    n = name.strip()
    return (
        2 <= len(n) <= 20
        and n not in PROSE_NAME_BLACKLIST
        and re.search(r'[\u4e00-\u9fa5]{2,}', n) is not None
        and not re.fullmatch(r'[\d\W_]+', n)
        and not re.match(r'^(?:以上|及|或|和|等|其中|包括|包含|此次|本次)', n)
    )


def enrich_exam_record(
    raw_item: Dict[str, Any],
    today_str: Optional[str] = None,
) -> Dict[str, Any]:
    """Convert a raw announcement or job record into a comprehensive ExamAnnouncement object."""
    today = today_str or dt.datetime.now(TZ).strftime('%Y-%m-%d')
    title = clean_exam_title(raw_item.get('title') or '')
    body = (raw_item.get('body') or raw_item.get('excerpt') or '').strip()
    published_at = raw_item.get('published_at')
    exam_id = raw_item.get('id') or hashlib.sha256((raw_item.get('source_url') or title).encode('utf-8')).hexdigest()[:20]

    # Organizer extraction before title enrichment
    organizer = extract_exam_organizer(
        title=title,
        raw_company=raw_item.get('company') or raw_item.get('organizer') or '',
        body=body,
        source_name=raw_item.get('source_name') or '',
    )

    # Disambiguate clickbait titles like "14人！这家驻济省属事业单位公开招聘了" using the extracted organizer
    if (
        any(w in title for w in ('这家', '这些', '这个', '这两家'))
        and organizer
        and organizer not in CAMPUS_PORTAL_HOSTS
        and organizer[:4] not in title
        and not organizer.endswith(('人社局', '人力资源和社会保障局', '人社厅', '人力资源和社会保障厅'))
    ):
        title = f'{organizer} · {title}'

    combined = f'{title}\n{body}'
    bianzhi_types = infer_bianzhi_types(title, body)
    exam_category = infer_exam_category(title, body)
    notice_role = infer_notice_role(title)
    schedule = extract_exam_schedule(combined, published_at)
    if schedule.get('reg_mode') != 'rolling' and not schedule.get('reg_end') and raw_item.get('deadline'):
        dl = str(raw_item['deadline'])[:10]
        if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', dl):
            m_int = int(dl[5:7])
            d_int = int(dl[8:10])
            date_tokens = (dl, f'{m_int}月{d_int}日', f'{m_int:02d}月{d_int:02d}日')
            for sent in re.split(r'[\r\n。；;]+', combined):
                if re.search(r'报名|截止|投递|报送|提交', sent) and any(tok in sent for tok in date_tokens):
                    schedule['reg_end'] = dl
                    break

    exam_subjects = extract_exam_subjects(title, body)
    stage = compute_exam_stage(schedule, notice_role, published_at, today)

    # Cities & Region Level
    title_org = f'{title} {organizer}'
    title_org_cities = list(cities_in_text(title_org, infer_counties=True))
    inst_city_rules = [
        (r'驻济|莱芜|山东大学|山东师范大学|山东财经大学|山东建筑大学|齐鲁工业大学|山东第一医科大学|山东中医药大学|山东交通学院|山东女子学院|山东管理学院|山东青年政治学院|山东艺术学院|山东工艺美术学院|山东体育学院|山东警察学院|山东政法学院|山东农业工程学院|山东协和学院|山东英才学院|山东现代学院|山东圣翰财贸职业学院|山东职业学院|山东商业职业技术学院|山东劳动职业技术学院|山东特殊教育职业学院|山东旅游职业学院|山东医学高等专科学校|山东城市建设职业学院|山东司法警官职业学院|山东技师学院|中共山东省委党校|山东行政学院|中国工业互联网研究院山东分院|山东省食品药品检验研究院|山东省药学科学院|山东省地质矿产勘查开发局|山东省公共卫生临床中心|山东省妇幼保健院|山东广播电视台|山东省教育厅|山东省体育局|山东省文化和旅游厅', '济南'),
        (r'康复大学|中国海洋大学|中国石油大学|山东科技大学|青岛大学|青岛理工大学|青岛科技大学|青岛农业大学|黄海水产研究所', '青岛'),
        (r'山东第二医科大学', '潍坊'),
        (r'山东理工大学', '淄博'),
        (r'山东农业大学|泰山学院', '泰安'),
        (r'鲁东大学|滨州医学院|山东工商学院|山东城市服务职业学院', '烟台'),
        (r'曲阜师范大学|济宁医学院', '济宁'),
        (r'山东外国语职业技术大学', '日照'),
        (r'山东航空学院', '滨州'),
        (r'鲁南', '临沂'),
    ]
    for pat, inst_city in inst_city_rules:
        if re.search(pat, title_org) and inst_city not in title_org_cities:
            title_org_cities.append(inst_city)

    sd_title_cities = [c for c in title_org_cities if c in SHANDONG_CITIES]
    source_city = (raw_item.get('source_city') or '').strip()

    if sd_title_cities:
        cities = sd_title_cities
    elif source_city and source_city in SHANDONG_CITIES:
        cities = [source_city]
    else:
        raw_cities = list(raw_item.get('cities') or []) or list(cities_in_text(body[:1200], infer_counties=True))
        sd_raw_cities = [c for c in raw_cities if c in SHANDONG_CITIES]
        if sd_raw_cities and ('山东' in combined or '省属' in combined or '驻济' in combined):
            cities = sd_raw_cities[:6]
        else:
            cities = []

    region_level = '市级'
    if re.search(r'中央机关|国家公务员|全军|北部战区|南部战区|西部战区|东部战区|中部战区|陆军|海军|空军|火箭军|武警|联勤保障|军事科学院|国防科技大学|出入境边防检查|水利部|中国科学院|中国水产科学研究院', f'{title} {organizer}'):
        region_level = '国家级'
    elif re.search(r'山东省属|山东省省属|省级机关|山东省20\d{2}|省直|驻济省属|省属驻济|山东省高校毕业生', title):
        region_level = '省级'
    elif re.search(r'大学|学院|医院|研究院|中心|学校|保健院', f'{title} {organizer}') and not re.search(r'市属|区属|县属', title):
        region_level = '高校/医院单招'
    elif re.search(r'区|县|街道|镇', title) and not re.search(r'市直|市属', title):
        region_level = '区县级'

    # Convert or extract positions (only for genuine recruitment / supplemental notices, never plan-reduction or publicity rosters)
    default_city = cities[0] if cities else ''
    default_bz = bianzhi_types[0] if bianzhi_types else '事业编'
    exam_positions: List[Dict[str, Any]] = []

    allow_positions = (
        notice_role in ('招考简章', '补充公告')
        and not re.search(
            r'核减|取消.*计划|改报|拟聘用|拟录用|拟录取|进入面试|入围.*名单|成绩查询|面试成绩|笔试成绩|综合成绩',
            title,
        )
    )
    raw_positions = (
        list(raw_item.get('exam_positions') or raw_item.get('positions') or [])
        if allow_positions
        else []
    )
    if allow_positions and not raw_positions and body:
        # Attempt text-table extraction from body
        raw_positions = extract_positions_from_text(body, max_rows=50)

    compact_title = re.sub(r'\s+', '', title)
    for idx, p in enumerate(raw_positions):
        if not isinstance(p, dict):
            continue
        if 'position_name' in p and 'employer' in p:
            p_copy = dict(p)
            cand_pos_name = str(p_copy.get('position_name') or '')
            if not is_valid_exam_position_name(cand_pos_name):
                continue
            if len(compact_title) >= 6 and re.sub(r'\s+', '', cand_pos_name) == compact_title:
                continue
            p_copy['exam_id'] = exam_id
            if p_copy.get('education') and INVALID_EXAM_EDU_RE.match(re.sub(r'\s+', '', str(p_copy['education']))):
                p_copy['education'] = ''
            if (
                p_copy.get('department') in CAMPUS_PORTAL_HOSTS
                or not p_copy.get('department')
                or p_copy.get('department') == '招考主管部门'
            ):
                p_copy['department'] = organizer
            if (
                p_copy.get('employer') in CAMPUS_PORTAL_HOSTS
                or not p_copy.get('employer')
                or p_copy.get('employer') == '用人单位见简章'
            ):
                p_copy['employer'] = organizer
            if not p_copy.get('source'):
                p_copy['source'] = 'attachment' if (p_copy.get('source_file') or p_copy.get('source_url')) else 'table'
            exam_positions.append(p_copy)
            continue
        # Convert from generic PositionRequirement
        pos_name = (p.get('name') or '').strip()
        if (
            not pos_name
            or pos_name in ('其它相关职位', '其他相关职位')
            or not is_valid_exam_position_name(pos_name)
            or (len(compact_title) >= 6 and re.sub(r'\s+', '', pos_name) == compact_title)
        ):
            continue
        cnt_m = re.search(r'(\d+)', str(p.get('count') or ''))
        cnt = int(cnt_m.group(1)) if cnt_m else None
        if cnt is not None and (cnt <= 0 or cnt > 5000):
            cnt = None
        majors_list = p.get('majors') or []
        notes_text = str(p.get('notes') or '')
        pol = '中共党员' if '党员' in notes_text else ''
        fresh = p.get('cohort') or ('应届毕业生' if '应届' in notes_text else '')
        pos_code = str(p.get('position_code') or '')
        exam_positions.append({
            'row_id': compute_position_row_id(exam_id, pos_code, organizer, pos_name),
            'exam_id': exam_id,
            'department': organizer,
            'employer': organizer,
            'position_name': pos_name,
            'position_code': pos_code,
            'position_category': p.get('category') or exam_category,
            'bianzhi': default_bz,
            'recruit_count': cnt,
            'city': p.get('city') or default_city,
            'education': p.get('education') or raw_item.get('education') or '',
            'degree': '',
            'majors': majors_list if majors_list else [],
            'major_raw': '、'.join(majors_list) if majors_list else '',
            'political_status': pol,
            'fresh_grad_rule': fresh,
            'age_limit': '',
            'hukou_rule': '',
            'exam_ratio': '',
            'other_conditions': notes_text[:120],
            'source_file': p.get('source_file'),
            'source_url': p.get('source_url'),
            'source': 'attachment' if (p.get('source_file') or p.get('source_url')) else 'table',
        })

    # Extract key condition summaries from body without fabricating defaults
    ratio_m = re.search(r'开考比例[^。\n]{0,15}?(1\s*[：:]\s*\d+)', combined)
    exam_ratio = ratio_m.group(1).replace('：', ':').replace(' ', '') if ratio_m else None

    age_m = re.search(r'年龄(?:在|一般为|不超过)?\s*(\d{2})\s*周岁(?:及)?以下', combined)
    age_limit = f"{age_m.group(1)}周岁及以下" if age_m else None

    srv_m = re.search(r'最低服务年限(?:为)?\s*(\d+|一|二|三|五)\s*年', combined)
    service_years = f"最低服务年限{srv_m.group(1)}年" if srv_m else None

    hukou_summary = ''
    if re.search(r'限.*户籍|具有.*常住户口|生源地.*限', combined):
        hukou_summary = '部分岗位限本地户籍/生源'
    elif re.search(r'不限户籍|户籍不限', combined):
        hukou_summary = '不限户籍'

    fresh_grad_summary = ''
    if re.search(r'专项招聘.*高校毕业生|仅限.*应届|面向20\d{2}届|20\d{2}届.*公费师范', combined):
        fresh_grad_summary = '主要面向应届高校毕业生（含择业期）'
    elif re.search(r'选调', title):
        fresh_grad_summary = '限应届优秀高校毕业生'

    political_summary = ''
    if re.search(r'选调', title) or re.search(r'均须为中共党员|必须为中共党员', combined):
        political_summary = '要求中共党员（含预备党员）或主要学生干部'

    edu_min = ''
    if re.search(r'博士|高层次|高级人才', title):
        edu_min = '博士研究生'
    elif re.search(r'博士研究生|博士学位|招聘博士', combined) and not re.search(r'本科|硕士', combined):
        edu_min = '博士研究生'
    elif re.search(r'硕士研究生及以上|硕士及以上|硕士学位', combined) and not re.search(r'本科及以上|大学本科', combined):
        edu_min = '硕士研究生及以上'
    elif re.search(r'本科及以上|大学本科及以上|全日制本科|本科以上学历', combined):
        edu_min = '本科及以上'
    elif re.search(r'专科及以上|大专及以上|高中|中专', combined):
        edu_min = '专科及以上'

    degree_summary = ''

    all_majors = list(dict.fromkeys(
        list(raw_item.get('majors') or []) +
        [m for p in exam_positions for m in (p.get('majors') or []) if m]
    ))[:20]

    has_unlimited_major = bool(
        re.search(r'专业不限|不限专业', combined) or
        any('不限' in str(p.get('major_raw') or '') for p in exam_positions)
    )

    # If no tabular positions were extracted yet for a 招考简章, extract prose positions from body
    if allow_positions and not exam_positions and notice_role == '招考简章':
        prose_matches = re.findall(
            r'([\u4e00-\u9fa5A-Za-z]{2,16}?(?:专业技术岗位|专业技术人员|管理岗位|教师岗位|骨干教师|专任教师|教师|医师|护士|护理|医生|干事|科员|专员|工作人员|岗位|职位|人才|管理岗|技术岗|财务岗|会计|审计|文秘|法务|辅导员))'
            r'[：:\s（(]*?(?:招聘|招录|计划|拟聘|共)?\s*(\d{1,3})\s*[名人人]',
            combined,
        )
        seen_prose = set()
        for idx, (p_name, p_cnt) in enumerate(prose_matches[:12]):
            p_name = re.sub(
                r'^(?:其中|共计|合计|本次|此次|学校|单位|医院|包含|包括|拟|现|计划|公开招聘|招聘|招录|招考|引进|面向社会|公开)+',
                '',
                p_name,
            ).strip()
            if not valid_prose_position_name(p_name) or p_name in seen_prose:
                continue
            seen_prose.add(p_name)
            exam_positions.append({
                'row_id': compute_position_row_id(exam_id, '', organizer, p_name),
                'exam_id': exam_id,
                'department': organizer,
                'employer': organizer,
                'position_name': p_name,
                'position_code': '',
                'position_category': exam_category,
                'bianzhi': default_bz,
                'recruit_count': int(p_cnt),
                'city': default_city,
                'education': '',
                'degree': '',
                'majors': [],
                'major_raw': '',
                'political_status': '',
                'fresh_grad_rule': '',
                'age_limit': '',
                'hukou_rule': '',
                'exam_ratio': '',
                'exam_subjects': '',
                'other_conditions': '',
                'source': 'prose',
            })

    assign_stable_row_ids(exam_id, exam_positions)

    # Headcount & position count extraction from title + body without fabricating defaults
    pos_count_val = len(exam_positions)
    hc_count_val = sum(int(p['recruit_count']) for p in exam_positions if p.get('recruit_count') is not None)

    title_hc_m = re.search(r'(?:^|[·\s（(【]|共)\s*(\d{1,4})\s*[名人人](?:[！!）)】\s]|$)', title)
    if title_hc_m:
        thc = int(title_hc_m.group(1))
        if thc > hc_count_val and thc <= 50000:
            hc_count_val = thc

    title_pos_m = re.search(r'(\d{1,4})\s*个(?:招聘)?(?:岗位|职位)', title)
    if title_pos_m:
        tpos = int(title_pos_m.group(1))
        if tpos > pos_count_val and tpos <= 20000:
            pos_count_val = tpos

    hc_matches = re.findall(
        r'(?:公开招聘|计划招聘|拟招聘|拟公开招聘|共招聘|招录|招考|招募|引进)[^。\n；;]{0,28}?(\d{1,4})\s*[名人人]',
        combined,
    )
    for m_str in hc_matches:
        text_hc = int(m_str)
        if text_hc > hc_count_val and text_hc <= 50000:
            hc_count_val = text_hc

    pos_matches = re.findall(r'(\d{1,4})\s*个(?:招聘)?(?:岗位|职位)', combined)
    for p_str in pos_matches:
        text_pos = int(p_str)
        if text_pos > pos_count_val and text_pos <= 20000:
            pos_count_val = text_pos

    total_positions: Optional[int] = pos_count_val if pos_count_val > 0 else None
    total_headcount: Optional[int] = hc_count_val if hc_count_val > 0 else None

    gov_origin = ''
    gov_m = re.search(r'https?://[a-z0-9.-]+\.gov\.cn(?::\d+)?', combined, re.I)
    if gov_m:
        gov_origin = gov_m.group(0)
    elif region_level == '省级':
        gov_origin = 'http://hrss.shandong.gov.cn'

    attachments = clean_exam_attachments(raw_item.get('attachments') or [], fallback_origin=gov_origin)
    if any(p.get('source') in ('table', 'attachment') for p in exam_positions):
        positions_status = 'parsed'
    elif exam_positions:
        positions_status = 'prose'
    elif notice_role in ('招考简章', '补充公告') and any(is_position_table_attachment(a) for a in attachments):
        positions_status = 'attachment_only'
    else:
        positions_status = 'none'

    phones = list(dict.fromkeys(re.findall(r'0\d{2,3}-\d{7,8}', combined)))[:5]
    reg_url = raw_item.get('application_url')
    reg_method = '网上报名系统'
    if raw_item.get('emails') and not reg_url:
        reg_method = '电子邮箱投递报名表'
    elif re.search(r'现场报名|现场资格', combined) and not reg_url:
        reg_method = '现场报名 / 见原公告'

    is_sd = (
        any(c in SHANDONG_CITIES for c in cities)
        or '山东' in combined
        or '省属' in combined
        or '驻济' in combined
    )

    return {
        'id': exam_id,
        'title': title,
        'organizer': organizer,
        'region_level': region_level,
        'province': '山东' if is_sd else '全国',
        'cities': cities,
        'bianzhi_types': bianzhi_types,
        'exam_category': exam_category,
        'stage': stage,
        'notice_role': notice_role,
        'total_positions': total_positions,
        'total_headcount': total_headcount,
        'positions_status': positions_status,
        **(
            {'positions_pending_recheck': True}
            if raw_item.get('positions_pending_recheck')
            else {}
        ),
        'schedule': schedule,
        'exam_subjects': exam_subjects,
        'exam_ratio': exam_ratio,
        'age_limit': age_limit,
        'service_years': service_years,
        'hukou_summary': hukou_summary,
        'fresh_grad_summary': fresh_grad_summary,
        'political_summary': political_summary,
        'education_min': edu_min,
        'degree_summary': degree_summary,
        'has_unlimited_major': has_unlimited_major,
        'majors': all_majors,
        'registration_url': reg_url,
        'registration_method': reg_method,
        'contact_phones': phones,
        'emails': raw_item.get('emails') or [],
        'source_id': raw_item.get('source_id', ''),
        'source_name': raw_item.get('source_name', ''),
        'source_url': raw_item.get('source_url', ''),
        'published_at': published_at,
        'last_verified_at': raw_item.get('last_verified_at') or today,
        'excerpt': (raw_item.get('excerpt') or body[:260]).strip(),
        'body': body[:18000],
        'positions': exam_positions,
        'attachments': attachments,
        'links': raw_item.get('links') or [],
        'related_notices': raw_item.get('related_notices') or [],
    }
