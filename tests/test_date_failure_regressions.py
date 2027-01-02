import contextlib
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect as c


class DateFailureRegressions(unittest.TestCase):
    def test_old_record_deadline_is_repaired_without_deleting_it(self):
        row = c.public_record({'id': 'old', 'title': '招聘公告', 'company': '',
            'body': '长期报名，招满即止，未招满的岗位报名有效期至2025年11月30日。',
            'source_id': 'bzmc-announcements', 'published_at': '2026-10-12',
            'cities': [], 'location_evidence': [], 'deadline': None})
        self.assertEqual(row['id'], 'old')
        self.assertEqual(row['deadline'], '2025-11-30T23:59:59+08:00')
        self.assertEqual(row['published_at'], '2026-10-12')
        self.assertIsNone(c.deadline('学历证书须在2025年12月31日前取得')[0])

    def test_application_ranges_use_the_end_not_the_start_or_an_age_cutoff(self):
        for line, expected in (
            ('报名时间：2026年9月1日起至9月30日', '2026-09-30T23:59:59+08:00'),
            ('投递时间\n2026年12月20日起至1月5日17时', '2027-01-05T17:00:00+08:00'),
            ('2.报名时间：即日起—2026年10月8日24时', '2026-10-08T23:59:59+08:00'),
            ('报名时间：2026年9月1日起至招满为止', None),
            ('【投递截止时间】2026年8月14日开启网申投递通道，招满即止', None),
            ('年龄计算的截止时间为2027年6月30日', None),
            ('报名截止时间：2026年9月15日，年龄计算截止时间为2026年1月1日', '2026-09-15T23:59:59+08:00'),
        ):
            with self.subTest(line=line):
                self.assertEqual(c.deadline(line)[0], expected)

    def test_public_projection_recovers_explicit_cohort_city_and_apply_route(self):
        row = {'title': '某公司2026年校园招聘', 'company': '某公司', 'source_id': 'sdu',
               'source_url': 'https://school.example/notice/1',
               'body': '面向2027年海内外应届毕业生\n总部位于北京\n上班地址：济南市历下区\n'
                       '网申链接：\nhttps://join.example/#/job?id=135'}
        public = c.public_record(row)
        self.assertEqual(public['graduation_years'], ['2027'])
        self.assertEqual(public['cities'], ['济南'])
        self.assertEqual(public['application_url'], 'https://join.example/#/job?id=135')
        self.assertEqual(c.public_record(public)['application_url'], public['application_url'])
        known = 'https://join.example/#/preferred'
        self.assertEqual(c.public_record(dict(row, application_url=known))['application_url'], known)

    def test_apply_route_survives_anchor_and_ambiguous_or_attachment_links_stay_unpromoted(self):
        source = {'id': 'fallback', 'name': '示例学校'}
        item = {'title': '技术岗招聘', 'url': 'https://school.example/notice/1'}
        direct = 'https://join.example/#/job?id=135'
        for body, expected in (
            (f'<a href="{direct}">网申入口</a>', direct),
            ('报名网址：https://jobs.example/form.pdf?version=2', None),
            ('投递链接：https://jobs.example/a，投递链接：https://jobs.example/b', None),
            ('报名网址：https://school.example/notice/1', None),
        ):
            with self.subTest(body=body):
                parsed = c.parse_detail(f'<div id="zoom">{body}</div>', item, source)
                self.assertEqual(parsed['application_url'], expected)

    def test_school_position_does_not_pick_the_first_of_two_application_routes(self):
        source = next(s for s in c.SOURCES if s['id'] == 'lcu-positions')
        item = {'url': 'https://school.gxjy.sdei.edu.cn/lcu/school/companyissueinfo/edit1/21597',
                'title': '示例企业 · 技术岗'}
        html = ('<div class="info-item"><strong>单位名称：</strong>示例企业</div>'
                '<div class="info-item"><strong>职位描述：</strong>'
                '<a href="https://join.example/#/job?id=1">报名</a>'
                '<a href="https://join.example/#/job?id=2">网申入口</a></div>')
        job = c.parse_sdei_position_detail(html, item, source)
        self.assertIsNone(job['application_url'])
        self.assertEqual(len(job['links']), 2)

    def test_transport_failures_preserve_verified_job_but_invalid_detail_hides_it(self):
        url = 'https://school.gxjy.sdei.edu.cn/lcu/school/companyissueinfo/edit1/21597'
        recent_day = (c.dt.datetime.now(c.TZ).date() - c.dt.timedelta(days=2)).isoformat()
        item = {'url': url, 'title': '测试公司 · 财务', 'kind': '具体岗位',
                'published_at': recent_day, 'structured': {}}
        html = '<h1>职位详情</h1>' + ''.join(
            f'<div class="info-item"><strong>{k}：</strong><span>{v}</span></div>'
            for k, v in [('单位名称', '测试公司'), ('工作地点', '济南市'),
                         ('职位描述', '招聘财务人员，请投递至hr@example.com')])
        cases = [TimeoutError('simulated'), HTTPError(url, 403, 'simulated', {}, None),
                 HTTPError(url, 500, 'simulated', {}, None),
                 HTTPError(url, 404, 'simulated', {}, None),
                 HTTPError(url, 410, 'simulated', {}, None), '{"msg":null,"code":500}']
        for index, response in enumerate(cases):
            with self.subTest(index=index), TemporaryDirectory() as tmp, \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                    patch.dict(c.os.environ, {'GITHUB_STEP_SUMMARY': ''}), \
                    patch.object(c, 'sdei_list', return_value=([item], 1)), \
                    patch.object(c, 'fetch_bytes', side_effect=AssertionError('unexpected network')):
                args = SimpleNamespace(data_dir=tmp, public_dir=tmp, sources='lcu-positions',
                    pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='',
                    offerjack_pages=1, detail_timeout=1, detail_retries=0,
                    detail_failure_limit=3, deep_scan=False, force_positions=True, sdei_group=None)
                with patch.object(c, 'fetch', return_value=html):
                    c.run(args)
                before = json.loads((Path(tmp)/'state.json').read_text(encoding='utf-8'))
                with patch.object(c, 'fetch', **({'side_effect': response} if isinstance(response, Exception)
                                                else {'return_value': response})):
                    c.run(args)
                state = json.loads((Path(tmp)/'state.json').read_text(encoding='utf-8'))
                snapshot = json.loads((Path(tmp)/'jobs.json').read_text(encoding='utf-8'))
                self.assertEqual(len(state['jobs']), 1)
                self.assertEqual(len(snapshot['jobs']), 1 if index < 3 else 0)
                if index < 3:
                    identifier = next(iter(state['jobs']))
                    self.assertEqual(state['jobs'][identifier]['last_verified_at'],
                                     before['jobs'][identifier]['last_verified_at'])
