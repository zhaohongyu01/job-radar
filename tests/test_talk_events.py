import importlib.util
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('collect', ROOT / 'scripts/collect.py')
collect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect)


class TalkEventTests(unittest.TestCase):
    def test_structured_event_and_legacy_body_do_not_change_work_city(self):
        talk = {'id': 'talk-1', 'source_id': 'jobsdufe-talks',
                'source_url': 'https://example.org/talk/1',
                'title': '中国重型汽车集团有限公司宣讲会',
                'company': '中国重型汽车集团有限公司',
                'body': '中国重型汽车集团有限公司（以下简称“中国重汽”）2027届校园招聘。\n'
                        '工作地点：青岛\n宣讲活动信息：\n宣讲时间：2026-09-23 14:30 - 16:00\n'
                        '宣讲学校：山东财经大学\n举办地点：舜耕校区1号教学楼303教室',
                'structured': {'fairDate': '2026-09-23', 'fairStartTime': '14:30',
                               'fairEndTime': '16:00', 'schoolName': '山东财经大学',
                               'fairAddress': '舜耕校区1号教学楼303教室'},
                'graduation_years': ['2027'], 'types': ['校招'], 'kind': '招聘公告'}
        event = collect.extract_talk_event(talk)
        self.assertEqual((event['date'], event['start_time'], event['end_time'], event['city']),
                         ('2026-09-23', '14:30', '16:00', '济南'))
        legacy = dict(talk, structured={})
        self.assertEqual(collect.extract_talk_event(legacy), event)
        public = collect.public_record(talk)
        self.assertIn('青岛', public['cities'])
        self.assertNotIn('济南', public['cities'])
        online = dict(talk, structured=dict(talk['structured'], fairAddress='线上宣讲'))
        self.assertIsNone(collect.extract_talk_event(online)['city'])
        other_campus = dict(talk, structured=dict(talk['structured'], schoolName='青岛科技大学',
                                                  fairAddress='四方校区一号楼'))
        self.assertEqual(collect.extract_talk_event(other_campus)['city'], '青岛')

    def test_unique_declared_alias_and_cohort_attach_without_losing_talk(self):
        base = {'title': '中国重汽 · 秋招招聘', 'company': '中国重汽',
                'source_id': 'offerjack', 'source_url': 'https://example.org/jobs',
                'graduation_years': ['2026', '2027'], 'types': ['校招'], 'kind': '招聘公告'}
        talk = {'id': 'talk-1', 'title': '中国重型汽车集团有限公司宣讲会',
                'company': '中国重型汽车集团有限公司', 'source_id': 'jobsdufe-talks',
                'source_url': 'https://example.org/talk/1',
                'body': '中国重型汽车集团有限公司（以下简称“中国重汽”）招收2027届。',
                'graduation_years': ['2027'], 'types': ['校招'], 'kind': '招聘公告',
                'talk_event': {'id': 'talk-1', 'date': '2026-09-23', 'school': '山东财经大学',
                               'venue': '舜耕校区', 'city': '济南', 'url': 'https://example.org/talk/1'}}
        jobs = collect.deduplicate([dict(base, id='job-1'), talk])
        self.assertEqual(len(jobs), 2)
        collect.attach_talk_events(jobs)
        campaign = next(j for j in jobs if j['id'] == 'job-1')
        event = next(j for j in jobs if j['id'] == 'talk-1')
        self.assertEqual(campaign['talk_events'], [talk['talk_event']])
        self.assertEqual(event['talk_attached_to'], 'job-1')

        # A different graduation cohort, missing alias or equally strong
        # competing campaigns must leave the original talk independently visible.
        for other in [dict(base, id='job-1', graduation_years=['2028']),
                      dict(base, id='job-1', company='另一家企业')]:
            rows = [other, dict(talk)]
            collect.attach_talk_events(rows)
            self.assertNotIn('talk_attached_to', rows[1])
        rows = [dict(base, id='job-1'), dict(base, id='job-2'), dict(talk)]
        collect.attach_talk_events(rows)
        self.assertNotIn('talk_attached_to', rows[2])

    def test_sdei_talks_recover_school_name_when_list_api_omits_it(self):
        # OUC/LDU SDEI list endpoints return schoolName=None; both calendar extraction
        # and inline_talk_content detail parsing must resolve the school from the SDEI feed/URL.
        ouc = next(s for s in collect.SOURCES if s['id'] == 'ouc-talks')
        article = (
            '<div>招聘对象：2027届本科及以上毕业生。招聘岗位：算法工程师、软件开发工程师。'
            '工作地点：青岛市、济南市。简历投递方式：请登录官网网申或发送简历至 hr@example.com，'
            '欢迎参加宣讲会现场交流与面试。</div>'
        )
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/ouc/school/TblCareerFairReviewRecord/detail/20261215212625663d6ed7',
            'title': '【线下宣讲】方田教育研后专场宣讲会',
            'published_at': None,
            'kind': '招聘公告',
            'inline_html': '<article>' + article + '</article>',
            'inline_talk_content': True,
            'structured': {
                'id': '20261215212625663d6ed7',
                'fairName': '【线下宣讲】方田教育研后专场宣讲会',
                'fairDate': '2026-12-24',
                'fairStartTime': '14:00',
                'fairEndTime': '15:20',
                'fairAddress': '崂山校区教学区四区4405',
                'schoolName': None,
            },
        }
        cal = collect.calendar_record(item, ouc)
        self.assertIsNotNone(cal)
        self.assertEqual(cal['talk_event']['school'], '中国海洋大学')
        self.assertEqual(cal['talk_event']['city'], '青岛')

        parsed = collect.parse_detail(item['inline_html'], item, ouc)
        self.assertEqual(parsed['talk_event']['school'], '中国海洋大学')
        self.assertEqual(parsed['talk_event']['date'], '2026-12-24')

        # Non-SDEI records without schoolName still fail closed (return None).
        self.assertIsNone(collect.extract_talk_event({
            'id': 'generic-1',
            'source_id': 'other-source',
            'source_url': 'https://example.org/talk/1',
            'title': '某企业宣讲会',
            'structured': {'fairDate': '2026-12-24', 'schoolName': None},
        }))

    def test_sdnu_graduate_talks_owned_by_nas_and_ssl_cert_error_uses_long_backoff(self):
        import datetime as dt
        import ssl
        import urllib.error
        import collection_plan as cp

        self.assertIn('sdnu-graduate-talks', collect.SOURCE_PACKS['universities-b'])
        self.assertNotIn('sdnu-graduate-talks', collect.SOURCE_PACKS['universities-a'])

        now = dt.datetime(2026, 12, 24, 9, 0, tzinfo=collect.TZ)
        item = {'url': 'https://www.sdjnwx.com/articles/3671'}
        cert_err = urllib.error.URLError(ssl.SSLCertVerificationError(1, 'certificate has expired'))
        cp.defer_detail(item, now, cert_err)
        self.assertEqual(item.get('detail_failures'), 1)
        self.assertNotIn('detail_transport_failures', item)
        retry_at = dt.datetime.fromisoformat(item['detail_retry_after'])
        self.assertGreaterEqual((retry_at - now).total_seconds(), 24 * 3600)

    def test_online_talk_event_uses_official_fair_type_and_explicit_title_fallback(self):
        ldu = next(s for s in collect.SOURCES if s['id'] == 'ldu-talks')
        # Official fairType=线上宣讲会 with empty venue and non-online title
        item_by_type = {
            'url': 'https://school.gxjy.sdei.edu.cn/ldu/school/TblCareerFairReviewRecord/detail/online1',
            'title': '逐星而行，滤见未来-艾里奥斯生物科技（上海）有限公司27届校园宣讲会',
            'kind': '招聘公告',
            'structured': {
                'fairType': '线上宣讲会',
                'fairDate': '2026-12-24',
                'fairStartTime': '17:00',
                'fairEndTime': '18:30',
                'fairAddress': None,
                'schoolName': None,
            },
        }
        cal = collect.calendar_record(item_by_type, ldu)
        self.assertIsNotNone(cal)
        self.assertEqual(cal['talk_event']['mode'], 'online')
        self.assertIsNone(cal['talk_event']['city'])
        self.assertEqual(cal['talk_event']['school'], '鲁东大学')

        # Explicit title fallback when fairType and venue are both omitted
        ev_title = collect.extract_talk_event({
            'id': 'online-title-only',
            'source_id': 'ouc-talks',
            'source_url': 'https://school.gxjy.sdei.edu.cn/ouc/school/TblCareerFairReviewRecord/detail/online2',
            'title': '2027天津德嘉线上宣讲会',
            'structured': {'fairDate': '2026-12-24', 'fairStartTime': '17:00', 'fairAddress': None, 'schoolName': None},
        })
        self.assertIsNotNone(ev_title)
        self.assertEqual(ev_title['mode'], 'online')
        self.assertIsNone(ev_title['city'])


if __name__ == '__main__':
    unittest.main()
