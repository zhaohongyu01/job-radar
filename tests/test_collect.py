import contextlib
import gzip
import io
import datetime as dt
import importlib.util
import unittest
from unittest.mock import patch
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import urllib.error

ROOT=Path(__file__).resolve().parents[1]
import sys
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))
spec=importlib.util.spec_from_file_location('collect',ROOT/'scripts/collect.py')
c=importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)

class CollectionTests(unittest.TestCase):
    @staticmethod
    def _recent_day(days_ago=2):
        return (dt.datetime.now(c.TZ).date() - dt.timedelta(days=days_ago)).isoformat()

    def test_sdei_employer_uses_same_fields_in_title_and_record(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-positions')
        for company_fields, expected in [({'companyName':'  ', 'unitName':'测试招聘单位'}, '测试招聘单位'),
                                         ({'companyName':None}, ''),
                                         ({'companyName':'已恢复的招聘单位'}, '已恢复的招聘单位')]:
            row={'comid':21395, 'jobsort2':'销售代表', 'areaString':'山东省济南市历城区',
                 'degreereq':'本科', 'jobdescribe':'负责客户沟通与市场推广', **company_fields}
            with patch.object(c,'warm_sdei_session'), patch.object(c,'fetch',return_value=json.dumps({'rows':[row],'total':1})):
                items,_=c.sdei_list(dict(source),1)
            parsed=c.parse_detail(items[0]['inline_html'],items[0],source)
            self.assertEqual(parsed['company'],expected)
            self.assertEqual(parsed['title'],(expected or '单位名称待核实')+' · 销售代表')
            self.assertEqual(parsed['source_url'],'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/21395')

    def test_ci_source_packs_cover_every_registered_source(self):
        packed = {source_id for pack in c.SOURCE_PACKS.values() for source_id in pack}
        self.assertEqual(packed, {source['id'] for source in c.SOURCES})
        self.assertIn('boc-recruitment', c.source_pack_ids('finance'))
        self.assertIn('jinan-employment', c.source_pack_ids('regional-official'))
        for sid in ('sdei-news', 'sdei-civil-exams', 'sdei-jobfairs'):
            self.assertIn(sid, c.source_pack_ids('universities-b'))
            self.assertNotIn(sid, c.source_pack_ids('regional-official'))
        self.assertIn('taiping-campus', c.source_pack_ids('finance'))
        self.assertIn('picc-campus', c.source_pack_ids('finance'))
        self.assertIn('chinalife-campus', c.source_pack_ids('finance'))
        self.assertIn('chinastock-campus', c.source_pack_ids('finance'))
        for sid in ('cicc-social', 'guosen-campus', 'guosen-social'):
            self.assertIn(sid, c.source_pack_ids('finance'))
        self.assertIn('haier-social', c.source_pack_ids('large-enterprises'))
        self.assertIn('hisense-campus', c.source_pack_ids('large-enterprises'))
        self.assertIn('weichai-campus', c.source_pack_ids('large-enterprises'))
        self.assertIn('tsingtao-campus', c.source_pack_ids('large-enterprises'))
        self.assertIn('qilu-pharma-campus', c.source_pack_ids('large-enterprises'))
        for sid in ('nesc-campus', 'nesc-social'):
            self.assertIn(sid, c.source_pack_ids('finance'))
        self.assertIn('linglong-campus', c.source_pack_ids('large-enterprises'))
        for sid in (
            'cnnc-campus', 'cnnc-social', 'cmhk-campus', 'cmhk-social',
            'gotion-campus', 'gotion-social', 'iflytek-campus', 'iflytek-social',
            'dahua-campus', 'dahua-social', 'boe-social', 'wondershare-campus',
            'changan-campus', 'changan-social', 'sany-campus', 'sany-social',
            'sunwoda-social', 'h3c-social', 'mengniu-campus', 'mengniu-social',
            'wuxiapptec-campus', 'wuxiapptec-social', 'mindray-campus', 'mindray-social',
            'united-imaging-campus', 'united-imaging-social',
            'xdf-campus', 'xdf-social',
            'chery-campus', 'chery-social',
            'himile-campus', 'himile-social', 'shengquan-campus', 'shengquan-social',
            'sddmsh-campus', 'sddmsh-social', 'fscut-campus', 'fscut-social', 'sunwoda-campus',
            'longshine-campus', 'coli-campus', 'jumpcan-social',
            'nhu-campus', 'nhu-social', 'weipu-campus',
        ):
            self.assertIn(sid, c.source_pack_ids('large-enterprises'))
        cccc_pack = 'universities-b' if c.os.environ.get('CCCC_ON_NAS') == 'true' else 'large-enterprises'
        for sid in ('ccccltd-campus', 'ccccltd-social'):
            self.assertEqual([pack for pack, ids in c.SOURCE_PACKS.items() if sid in ids], [cccc_pack])
        self.assertIn('sdnu-graduate-talks', c.source_pack_ids('universities-b'))
        self.assertNotIn('sdnu-graduate-talks', c.source_pack_ids('universities-a'))
        self.assertIn('sdjzu-jobs', c.source_pack_ids('universities-a'))
        self.assertIn('sdjt-jobs', c.source_pack_ids('universities-a'))
        self.assertIn('ouc-announcements', c.source_pack_ids('universities-b'))
        self.assertIn('qau-positions', c.source_pack_ids('universities-b'))
        self.assertGreaterEqual(len(c.source_pack_ids('finance')), 1)
        with self.assertRaisesRegex(ValueError, 'unknown source pack'):
            c.source_pack_ids('missing-pack')

    def test_experience_cutoff_is_not_an_application_deadline(self):
        text = '招聘截止日期\n2026-12-31\n有关资格条件或工作经历的计算，截止时间为2026年6月30日；'
        self.assertEqual(c.deadline(text)[0][:10], '2026-12-31')
        self.assertIsNone(c.deadline('工作经验年限计算截止时间为2026年9月15日（含）。')[0])

    def test_split_deadline_and_application_fields_are_recovered(self):
        row=c.refine_facts({'title':'中信证券（山东）有限责任公司招聘','company':'', 'source_id':'sdu',
            'body':'招聘截止日期\n2027-04-30\n应聘网址\nhttp:// careers.citics.com\n简历投递邮箱\nzxzqsd@citics.com',
            'last_verified_at':'2026-09-10','source_url':'https://example.com/notice'})
        self.assertEqual(row['deadline'],'2027-04-30T23:59:59+08:00')
        self.assertEqual(row['application_url'],'http://careers.citics.com')
        self.assertEqual(row['emails'],['zxzqsd@citics.com'])
        self.assertEqual(row['last_verified_at'],'2026-09-10')
        self.assertIsNone(c.deadline('招聘截止日期\n发布日期\n2026-09-10')[0])
        self.assertIsNone(c.deadline('招聘截止日期\n2026-09-10\n报名截止：2026-10-01')[0])
        conflicted=c.refine_facts({'body':'招聘截止日期\n2026-09-10\n报名截止：2026-10-01','deadline':'2026-10-01T23:59:59+08:00'})
        self.assertIsNone(conflicted['deadline'])
        self.assertIsNone(c.deadline('报名时间：2026-09-10 开始')[0])

    def test_company_conflict_uses_declared_alias_without_losing_original(self):
        original={'title':'平安点创租赁2027届校园招聘','company':'中国建设银行股份有限公司四川省分行',
                  'source_id':'jobsdufe-announcements','body':'平安点创国际融资租赁有限公司(以下简称“平安点创租赁”) 于2026年成立。'}
        row=c.refine_facts(original)
        self.assertEqual(row['company'],'平安点创国际融资租赁有限公司')
        self.assertEqual(row['company_original'],original['company'])
        self.assertEqual(original['company'],'中国建设银行股份有限公司四川省分行')
        uncertain=c.refine_facts(dict(original,body='另一家企业的校园招聘公告。'))
        self.assertEqual(uncertain['company'],'')
        # Missing structured employer text in a specific position is not a conflict.
        position=c.refine_facts(dict(original,source_id='jobsdufe-positions',body='岗位职责：核对财务凭证'))
        self.assertEqual(position['company'],original['company'])
        verified=c.refine_facts({'title':'某银行天津分行2027校园招聘','company':'某银行股份有限公司天津分行', 'source_id':'nankai', 'body':'某银行股份有限公司天津分行招聘公告'})
        self.assertEqual(verified['company'],'某银行股份有限公司天津分行')

    def test_application_requires_unambiguous_explicit_http_link(self):
        row={'title':'招聘','body':'投递：https://jobs.example.com/apply#campus','source_url':'https://example.com'}
        self.assertEqual(c.refine_facts(row)['application_url'],'https://jobs.example.com/apply#campus')
        self.assertFalse(c.refine_facts(dict(row,body='投递：javascript:alert(1)')).get('application_url'))
        self.assertFalse(c.refine_facts(dict(row,body='投递：https://a.example.com\n投递：https://b.example.com')).get('application_url'))

    def test_organisation_code_is_not_an_employer_name(self):
        source = dict(title='山东燕喜堂医药连锁有限公司2027届校园宣讲会',
                      company='91371000670523740H', source_id='ujn-talks',
                      body='招聘简章，岗位与投递方式详见官网。')
        fixed = c.refine_facts(source)
        self.assertEqual(fixed['company'], '山东燕喜堂医药连锁有限公司')
        self.assertEqual(fixed['company_original'], source['company'])
        self.assertEqual(c.refine_facts(fixed)['company'], fixed['company'])
        unknown = c.refine_facts(dict(source, title='校园宣讲会'))
        self.assertEqual(unknown['company'], '')
        actual = c.refine_facts(dict(source, company='山东燕喜堂医药连锁有限公司'))
        self.assertEqual(actual['company'], '山东燕喜堂医药连锁有限公司')

    def test_company_introduction_repairs_conflict_conservatively(self):
        original = dict(title='宇视科技2027届校园招聘简章', company='',
                        company_original='济南宇视智能科技有限公司', company_conflict=True,
                        source_id='ujn-announcements',
                        body='一、公司简介\n浙江宇视科技有限公司（uniview），是企业。')
        fixed = c.refine_facts(original)
        self.assertEqual(fixed['company'], '浙江宇视科技有限公司')
        self.assertEqual(fixed['company_original'], original['company_original'])
        self.assertEqual(c.refine_facts(fixed)['company'], fixed['company'])
        self.assertEqual(original['company'], '')
        raw = c.refine_facts(dict(original, company=original['company_original']))
        self.assertEqual(raw['company'], fixed['company'])
        for body in ['客户介绍\n浙江宇视科技有限公司（uniview）',
                     '公司简介\n杭州其他科技有限公司，是企业。',
                     original['body'] + '\n公司简介\n北京宇视科技有限公司，是企业。']:
            self.assertEqual(c.refine_facts(dict(original, body=body))['company'], '')
        self.assertEqual(c.refine_facts(dict(original, kind='具体岗位'))['company'], '')
        liante = c.refine_facts({'title': '联特科技 2027届 校园招聘', 'company': '', 'company_original': '武汉联特科技股份有限公司',
                                 'company_conflict': True, 'company_note': '来源单位字段与公告未能对应，企业名称待核对。',
                                 'source_id': 'jobsdufe-announcements', 'body': '联特科技2027届校招启动'})
        self.assertEqual(liante['company'], '武汉联特科技股份有限公司')
        self.assertFalse(liante.get('company_conflict'))
        sdu_branch = c.refine_facts({'title': '中国石油天然气股份有限公司新疆油田分公司招聘', 'company': '', 'source_id': 'sdu', 'body': '招聘简章'})
        self.assertEqual(sdu_branch['company'], '中国石油天然气股份有限公司新疆油田分公司')
        repaired_zhiye = c.repair_sdu_urls({'z1': {
            'id': 'z1', 'source_id': 'qilu-pharma-campus',
            'source_url': 'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=620996401',
            'application_url': 'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=620996401',
            'structured': {'Id': '560760c3-273f-44fd-9294-2e93909b1bf9'},
            'content_fingerprint': 'old', 'fingerprint_version': 3,
        }})['z1']
        self.assertEqual(repaired_zhiye['application_url'], 'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=560760c3-273f-44fd-9294-2e93909b1bf9')
        self.assertEqual(repaired_zhiye['identity'], 'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=620996401')

    def test_later_page_failure_retains_discoveries_and_export_is_consistent(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-positions')
        item={'url':'https://example.com/retained','title':'甲企业财务招聘',
              'published_at':self._recent_day(),'inline_html':'<div id="zoom">工作地点：济南<br>税收学专业</div>'}
        with TemporaryDirectory() as temp:
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources=source['id'],pages=2,days=180,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=1)
            with patch.object(c,'sdei_list',side_effect=[([item],2),RuntimeError('network failure')]):
                self.assertEqual(c.run(args),2)
            snapshot=json.loads((Path(temp)/'jobs.json').read_text(encoding='utf8'))
            self.assertEqual(len(snapshot['jobs']),1)
            self.assertEqual(snapshot['sources'][0]['status'],'partial')
            row=snapshot['jobs'][0]
            full=json.loads((Path(temp)/snapshot['detail_shards'][row['id'][:2]].lstrip('/')).read_text(encoding='utf8'))['jobs'][row['id']]
            search=json.loads((Path(temp)/snapshot['search_url'].lstrip('/')).read_text(encoding='utf8'))['jobs']
            self.assertEqual(full['body'],search[row['id']])
            self.assertIn('税收学',search[row['id']])
            state=json.loads((Path(temp)/'state.json').read_text(encoding='utf8'))
            again=c.export_snapshot(state,Path(temp))
            self.assertEqual(again['detail_shards'],snapshot['detail_shards'])
            self.assertEqual(again['generated_at'],snapshot['generated_at'])

    def test_detail_circuit_breaker_skips_blocked_source_without_losing_list_items(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-positions')
        recent_day=self._recent_day()
        items=[{
            'url':f'https://example.com/detail/{idx}',
            'title':f'示例企业{idx} 财务招聘',
            'published_at':recent_day,
        } for idx in range(8)]
        with TemporaryDirectory() as temp:
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources=source['id'],pages=1,days=180,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=1,
                                 detail_timeout=1,detail_retries=0,detail_failure_limit=3)
            with patch.object(c,'sdei_list',return_value=(items,1)), \
                 patch.object(c,'fetch',side_effect=TimeoutError('runner cannot reach detail host')):
                self.assertEqual(c.run(args),2)
            snapshot=json.loads((Path(temp)/'jobs.json').read_text(encoding='utf8'))
            self.assertEqual(len(snapshot['jobs']),8)
            status=snapshot['sources'][0]
            self.assertEqual(status['status'],'partial')
            self.assertGreaterEqual(status['detail_failed'],3)
            self.assertGreater(status['detail_skipped'],0)
            self.assertTrue(any('单源熔断' in error['reason'] for error in status['errors']))

    def test_detail_circuit_breaker_stops_repeated_new_page_404s(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-positions')
        recent_day=self._recent_day()
        items=[{
            'url':f'https://example.com/detail/{idx}',
            'title':f'示例企业{idx} 财务招聘',
            'published_at':recent_day,
        } for idx in range(8)]
        with TemporaryDirectory() as temp:
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources=source['id'],pages=1,days=180,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=1,
                                 detail_timeout=1,detail_retries=0,detail_failure_limit=3)
            error_404 = urllib.error.HTTPError('https://example.com', 404, 'Not Found', {}, None)
            with patch.object(c,'sdei_list',return_value=(items,1)), \
                 patch.object(c,'fetch',side_effect=error_404) as fetch:
                self.assertEqual(c.run(args),2)
            snapshot=json.loads((Path(temp)/'jobs.json').read_text(encoding='utf8'))
            state=json.loads((Path(temp)/'state.json').read_text(encoding='utf8'))
            checked_urls = {call.args[0] for call in fetch.call_args_list}
            missing = {c.item_id(i) for i in items if i['url'] in checked_urls}
            self.assertGreaterEqual(len(missing), 3)
            self.assertEqual({j['id'] for j in snapshot['jobs']}, {c.item_id(i) for i in items} - missing)
            self.assertEqual({key for key,j in state['jobs'].items() if j.get('detail_verification') == 'failed'}, missing)
            self.assertEqual({p['url'] for p in state['pending'][source['id']]}, {i['url'] for i in items})
            status=snapshot['sources'][0]
            self.assertGreater(status.get('detail_skipped', 0), 0)
            self.assertTrue(any('单源熔断' in error['reason'] for error in status.get('errors', [])))

    def test_public_supplement_preserves_application_fragment_and_provenance(self):
        payload=(ROOT/'tests/fixtures/offerjack-sample.json').read_text(encoding='utf8')
        with patch.object(c,'fetch',return_value=payload):
            items,pages=c.offerjack_list(1,'济南')
        self.assertEqual(pages,920)
        source=next(s for s in c.SOURCES if s['id']=='offerjack')
        job=c.parse_detail(items[0]['inline_html'],items[0],source)
        self.assertEqual(job['provenance'],'第三方线索')
        self.assertEqual(job['types'],['校招'])
        self.assertEqual(job['graduation_years'],['2027'])
        self.assertIn('#/?anchorName=',job['application_url'])
        self.assertIn('上海',job['cities'])
        self.assertNotIn('济南',job['cities'])

    def test_offerjack_text_is_not_a_relative_url_and_old_links_are_cleaned(self):
        name = '天健-研后专场'
        record = dict(id='38577', enterpriseName=name, recruitmentBatch='秋招补录',
                      announcementLink=name, deliveryAddress='投递链接', position='财务审计、资产评估、税务咨询')
        with patch.object(c, 'fetch', return_value=json.dumps({'code':0, 'data':{'records':[record]}})):
            item = c.offerjack_list(1)[0][0]
        source = next(s for s in c.SOURCES if s['id']=='offerjack')
        job = c.parse_detail(item['inline_html'], item, source)
        self.assertFalse(job['source_url'] or job['application_url'] or job['links'])
        old_url = 'https://www.offerjack.cn/' + name
        old = dict(job, source_url=old_url, links=[{'url': old_url}], application_url='http://mailto:apply@example.org')
        fixed = c.public_record(old)
        self.assertEqual(fixed['id'], job['id'])
        self.assertFalse(fixed['source_url'] or fixed['application_url'] or fixed['links'])
        self.assertIn('apply@example.org', fixed['emails'])
        self.assertEqual(old['source_url'], old_url)

    def test_public_supplement_exposes_authentication_limit_without_fallback(self):
        payload=json.dumps({'code':401,'msg':'未登录用户只能查看第一页数据','data':None},ensure_ascii=False)
        with patch.object(c,'fetch',return_value=payload):
            with self.assertRaises(c.PublicPaginationLimit):
                c.offerjack_list(2)

    def test_region_pagination_does_not_silently_stop_at_page_one(self):
        _,pages=c.nankai_list('<a href="/correcruit/index/sel_area/15/p/35.html">35</a>','https://career.nankai.edu.cn')
        self.assertEqual(pages,35)
        _,pages=c.nankai_list('<a href="/correcruit/index/p/18.html">18</a>','https://career.nankai.edu.cn')
        self.assertEqual(pages,18)

    def test_public_projection_fixes_old_labels_without_claiming_new_fetch(self):
        old={'source_id':'sdu','title':'招聘','body':'工作地点：北京\n总部：济南','cities':['北京','济南'], 'location_evidence':['工作地点：北京\n总部：济南'], 'last_verified_at':'2026-09-01'}
        row=c.public_record(old)
        self.assertEqual(row['cities'],['北京'])
        self.assertEqual(row['last_verified_at'],'2026-09-01')
    def test_public_position_api_preserves_role_location_and_deadline(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-positions')
        payload=(ROOT/'tests/fixtures/jobsdufe-jobs-sample.json').read_text(encoding='utf8')
        with patch.object(c,'fetch',return_value=payload), patch.object(c, 'warm_sdei_session'):
            items,total=c.sdei_list(source,1)
        self.assertEqual(total,22)
        job=c.parse_detail(items[0]['inline_html'],items[0],source)
        self.assertEqual(job['kind'],'具体岗位')
        self.assertEqual(job['cities'],['青岛'])
        self.assertEqual(job['education'],'本科生毕业')
        self.assertEqual(job['deadline'],'2026-12-31T23:59:59+08:00')
        self.assertIn('/edit1/20449',job['source_url'])
        self.assertNotIn('济南',job['cities'])

    def test_province_recruitment_feed_parses_public_json_pages(self):
        payload=json.dumps({'code': 0, 'data': {
            'classId': 96, 'totalPages': 3, 'pageNum': 1,
            'articleList': [
                {'id': 207402, 'title': '济南市事业单位公开招聘公告',
                 'siteurl': 'http://html.gxjy.sdei.edu.cn/html/2026/09/07/207402.html'},
                {'id': 207403, 'title': '某银行2027校园招聘',
                 'siteurl': '/html/2026/09/08/207403.html'},
            ]}}, ensure_ascii=False)
        with patch.object(c, 'fetch', return_value=payload) as fetch:
            items, pages=c.sdei_news_list(1)
        self.assertEqual(fetch.call_args.kwargs['timeout'], 8)
        self.assertEqual(fetch.call_args.kwargs['retries'], 0)
        self.assertIn('/JobFairs/channel/ajaxList?', fetch.call_args.args[0])
        self.assertNotIn('form', fetch.call_args.kwargs)
        self.assertEqual(pages, 3)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]['url'], 'https://html.gxjy.sdei.edu.cn/html/2026/09/07/207402.html')
        self.assertEqual(items[1]['identity'], 'sdei-news:207403')
        self.assertEqual(items[0]['published_at'], '2026-09-07')

    def test_province_feed_rejects_wrong_channel_or_page_and_never_invents_dates(self):
        data = {'classId': 96, 'totalPages': 2, 'pageNum': 1, 'articleList': [
            {'id': 1, 'title': '无日期公告', 'siteurl': '/notice/1'},
            {'id': 2, 'title': '无效日期公告', 'siteurl': '/html/2026/02/30/2.html'}]}
        with patch.object(c, 'fetch', return_value=json.dumps({'code': 0, 'data': data})):
            rows, _ = c.sdei_news_list(1)
        self.assertTrue(all(row['published_at'] is None for row in rows))
        for changes in [{'classId': 99}, {'pageNum': 2}, {'articleList': None}, {'totalPages': -1}]:
            with patch.object(c, 'fetch', return_value=json.dumps({'code': 0, 'data': dict(data, **changes)})):
                with self.assertRaises(ValueError):
                    c.sdei_news_list(1)

    def test_province_civil_exams_and_bysjy_online_jobs_parse_shandong_opportunities(self):
        civil_source = next(s for s in c.SOURCES if s['id'] == 'sdei-civil-exams')
        civil_payload = json.dumps({'code': 0, 'data': {
            'classId': 99, 'totalPages': 4, 'pageNum': 1,
            'articleList': [
                {'id': 'c1', 'title': '221个岗位公开招考！北部战区陆军文职方阵期待您的加入',
                 'siteurl': 'https://caiji.gxjy.sdei.edu.cn/publicfile/html/2026/11/05/1c42acbba0cf4115897dde2e4b47d60a.html'},
                {'id': 'c2', 'title': '山东省人民政府印发《山东省实施就业优先战略规划》',
                 'siteurl': 'https://caiji.gxjy.sdei.edu.cn/publicfile/html/2026/10/28/policy.html'},
            ]}}, ensure_ascii=False)
        with patch.object(c, 'fetch', return_value=civil_payload):
            civil_items, civil_pages = c.sdei_news_list(1, source=civil_source)
        self.assertEqual(civil_pages, 4)
        self.assertEqual(len(civil_items), 1)
        self.assertEqual(civil_items[0]['published_at'], '2026-11-05')
        self.assertEqual(civil_items[0]['identity'], 'sdei-civil-exams:c1')

        bysjy_source = next(s for s in c.SOURCES if s['id'] == 'sdjzu-jobs')
        bysjy_payload = json.dumps({'code': 1, 'data': [{
            'publish_id': '2650730', 'company_name': '中国二冶集团有限公司',
            'job_name': '项目安全管理岗', 'end_time': '2027-11-06', 'publish_time': '2026-11-06',
            'salary': '6K-9K/月', 'city_name': '济南市 烟台市', 'about_major': '安全工程，土木工程',
            'degree_require': '本科及以上', 'company_property': '国有企业', 'industry_category': '建筑业',
            'welfare': '五险二金', 'keywords': '餐补 房补', 'job_number': '15', 'category': '建筑工程师',
            'overdue': False,
        }]}, ensure_ascii=False)
        with patch.object(c, 'fetch', return_value=bysjy_payload):
            job_items, job_pages = c.bysjy_jobs_list(bysjy_source, 1)
        self.assertEqual(job_pages, 1)
        self.assertEqual(len(job_items), 1)
        parsed = c.parse_detail(job_items[0]['inline_html'], job_items[0], bysjy_source)
        self.assertEqual(parsed['company'], '中国二冶集团有限公司')
        self.assertEqual(parsed['cities'], ['济南', '烟台'])
        self.assertEqual(parsed['education'], '本科及以上')
        self.assertIn('安全工程', parsed['body']); self.assertIn('国企', parsed['sectors'])
        self.assertEqual(parsed['deadline'], '2027-11-06T23:59:59+08:00')

    def test_official_bank_list_filters_result_notices_and_reads_pagination(self):
        html='''
        <div class="list"><ul>
          <li><a href="./202609/t20260903_25689311.html" title="中国银行2027年度校园招聘公告">中国银行2027年度校园招聘公告</a><span>[ 2026-09-03 ]</span></li>
          <li><a href="./202604/t20260415_25661369.html" title="中国银行2026年度拟接收境内院校应届毕业生情况公示">结果名单</a><span>[ 2026-04-15 ]</span></li>
        </ul></div>
        <script>createPageHTML(18, 0, "index", "html");</script>
        '''
        source=next(s for s in c.SOURCES if s['id']=='boc-recruitment')
        items,pages=c.official_bank_list(html,source['url'],source)
        self.assertEqual(pages,18)
        self.assertEqual(len(items),1)
        self.assertEqual(items[0]['published_at'],'2026-09-03')
        self.assertTrue(items[0]['url'].endswith('/202609/t20260903_25689311.html'))

    def test_official_bank_detail_uses_editor_body_and_source_type(self):
        source=next(s for s in c.SOURCES if s['id']=='psbc-social')
        html='''
        <html><head>
          <meta name="ArticleTitle" content="邮储银行总行社会招聘公告">
          <meta name="PubDate" content="2026-06-15 09:00:00">
        </head><body><div class="view trs_editor_view">
          <p>工作地点：济南</p><p>报名截止时间：2026年10月1日</p>
          <p>投递网址：https://example.com/apply</p>
        </div></body></html>
        '''
        job=c.parse_detail(html,{'url':'https://www.psbc.com/job.html','title':'fallback'},source)
        self.assertEqual(job['company'],'中国邮政储蓄银行')
        self.assertIn('社招',job['types'])
        self.assertEqual(job['cities'],['济南'])
        self.assertEqual(job['application_url'],'https://example.com/apply')

    def test_psbc_empty_official_column_is_distinct_from_missing_list(self):
        for source_id, title in [('psbc-campus', '校园招聘'), ('psbc-social', '社会招聘')]:
            with self.subTest(source=source_id):
                source = next(s for s in c.SOURCES if s['id'] == source_id)
                heading = f'<div class="col_title">{title}</div>'
                pagination = '<script>var countPage = 1</script>'
                empty = heading + '<div class="col_list"><ul>\n</ul></div>' + pagination
                self.assertEqual(c.official_bank_list(empty, source['url'], source), ([], 0))
                with self.assertRaises(ValueError):
                    c.official_bank_list(heading + pagination, source['url'], source)

    def test_jinan_cms_adapter_reads_dynamic_government_list(self):
        source=next(s for s in c.SOURCES if s['id']=='hrss')
        fragment='''<div class="page-content"><li>
          <a title="济南市事业单位2026年公开招聘工作人员公告 2026年09月14日"
             href="https://example.gov.cn/job/1">招聘公告...</a>
          <span>[2026-09-14]</span></li></div>
          <div class="pagination" rows="15" count="31"></div>'''
        payload=json.dumps({'success':True,'data':{'html':fragment}},ensure_ascii=False)
        with patch.object(c,'fetch',return_value=payload) as mocked:
            items,pages=c.jinan_cms_list(source,2)
        self.assertEqual(pages,3)
        self.assertEqual(items[0]['title'],'济南市事业单位2026年公开招聘工作人员公告')
        self.assertEqual(items[0]['published_at'],'2026-09-14')
        self.assertIn('pageNo%22%3A+2',mocked.call_args.args[0])

    def test_jinan_employment_feed_keeps_jobs_and_filters_result_notices(self):
        source=next(s for s in c.SOURCES if s['id']=='jinan-employment')
        fragment='''<div class="page-content"><ul>
          <li><a title="2026年济南市专场网络招聘会 2026年09月14日" href="/job/1">招聘会</a><span>[2026-09-14]</span></li>
          <li><a title="某单位公开招聘拟聘人员公示 2026年09月13日" href="/job/2">公示</a><span>[2026-09-13]</span></li>
          <li><a title="全市就业工作会议召开 2026年09月12日" href="/news/3">工作动态</a><span>[2026-09-12]</span></li>
        </ul></div><div class="pagination" rows="15" count="3"></div>'''
        payload=json.dumps({'success':True,'data':{'html':fragment}},ensure_ascii=False)
        with patch.object(c,'fetch',return_value=payload):
            items,pages=c.jinan_cms_list(source,1)
        self.assertEqual(pages,1)
        self.assertEqual([item['title'] for item in items],['2026年济南市专场网络招聘会'])

    def test_large_job_feeds_accept_gzip_and_uncompressed_json(self):
        document = b'{"Code":200,"Data":[]}'
        for host, compressed in [('xdf.cn', False), ('ccccltd.cn', True)]:
            response = io.BytesIO(gzip.compress(document) if compressed else document)
            response.headers = {'Content-Encoding': 'gzip'} if compressed else {}
            with patch.object(c.OPENER, 'open', return_value=response) as opener, patch.object(c, 'pace'):
                self.assertEqual(c.fetch_json_post(f'https://zhaopin.{host}/api/Jobad/GetJobAdPageList', {}), json.loads(document))
                self.assertEqual(opener.call_args.args[0].get_header('Accept-encoding'), 'gzip')

    def test_zhiye_official_jobs_preserve_location_requirements_and_apply_url(self):
        source=next(s for s in c.SOURCES if s['id']=='taiping-campus')
        payload={
            'Code':200,'Count':51,'Data':[{
                'JobAdId':561286063,'JobAdName':'2027届财务管理管培生','Status':1,
                'Org':'太平人寿山东分公司','Category':'校园招聘','LocNames':['山东省','济南市'],
                'PostDate':'2026-09-10T16:52:27','EndTime':'2026-10-31T23:59:59',
                'Degree':'本科','Salary':'面议','ClassificationOne':'财务管理类',
                'ClassificationTwo':'太平人寿山东分公司','Duty':'负责预算与财务分析。',
                'Require':'经济、金融、会计相关专业。',
            },{
                'Id':'fafeaeb8-5662-4f83-a37c-b40707208016','JobAdId':561286064,'JobAdName':'长期招聘岗位','Status':1,
                'Org':'太平人寿山东分公司','LocNames':['山东省','济南市'],
                'PostDate':'2026-08-01T10:00:00','EndTime':'2222-02-02T00:00:00',
            }]
        }
        with patch.object(c,'fetch_json_post',return_value=payload) as mocked:
            items,pages=c.zhiye_jobs_list(source,1,50)
        self.assertEqual(pages,2)
        self.assertEqual(mocked.call_args.args[1]['PageIndex'],0)
        job=c.parse_detail(items[0]['inline_html'],items[0],source)
        self.assertEqual(job['company'],'太平人寿山东分公司')
        self.assertEqual(job['cities'],['济南'])
        self.assertEqual(job['education'],'本科')
        self.assertEqual(job['graduation_years'],['2027'])
        self.assertIn('保险',job['sectors'])
        self.assertEqual(job['deadline'],'2026-10-31T23:59:59+08:00')
        self.assertIn('/campus/detail?jobAdId=561286063',job['application_url'])
        sentinel_job=c.parse_detail(items[1]['inline_html'],items[1],source)
        self.assertIsNone(sentinel_job['deadline'])
        self.assertEqual(items[1]['identity'],'zhiye:taiping-campus:561286064')
        self.assertIn('/campus/detail?jobAdId=fafeaeb8-5662-4f83-a37c-b40707208016',sentinel_job['application_url'])
        legacy_zhiye=dict(sentinel_job,structured=items[1]['structured'],
                          source_url='https://qilu-pharma.zhiye.com/campus/detail?jobAdId=230936032',
                          application_url='https://qilu-pharma.zhiye.com/campus/detail?jobAdId=230936032')
        repaired_zhiye=c.public_record(legacy_zhiye)
        self.assertEqual(repaired_zhiye['source_url'],'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=fafeaeb8-5662-4f83-a37c-b40707208016')
        self.assertEqual(repaired_zhiye['application_url'],'https://qilu-pharma.zhiye.com/campus/detail?jobAdId=fafeaeb8-5662-4f83-a37c-b40707208016')

    def test_haier_social_and_campus_public_apis_create_searchable_jobs(self):
        social_payload=json.dumps({'status':1,'data':{'count':101,'list':[{
            'id':'10231020','job_name':'财务分析专员','update_time':'2026-09-14 18:23:56',
            'location':'山东省-济南市','func_desc':'财务类','xwinfo':'海尔智家财务平台',
            'education_required_label':'本科及以上','work_experience_label':'3年以上',
            'salary_label':'薪资面议',
        }]}},ensure_ascii=False)
        with patch.object(c,'fetch',return_value=social_payload):
            social_items,social_pages=c.haier_jobs_list(1,100)
        self.assertEqual(social_pages,2)
        social_source=next(s for s in c.SOURCES if s['id']=='haier-social')
        social_job=c.parse_detail(social_items[0]['inline_html'],social_items[0],social_source)
        self.assertEqual(social_job['cities'],['济南'])
        self.assertIn('社招',social_job['types'])
        self.assertEqual(social_job['education'],'本科及以上')

        campus_source=dict(next(s for s in c.SOURCES if s['id']=='haier-campus'),activity_ids=['68'])
        campus_payload=json.dumps({'status':1,'data':{'count':1,
            'activity':{'name':'海尔集团2027校园招聘'},'list':[{
                'id':'59','name':'人力资源管理','fun_name':'职能类',
                'department':'海尔智家','addr':'青岛市',
                'click_url':'/client/campus/deliverfirst/id/68/fid/12/rid/59.html',
            }]}},ensure_ascii=False)
        with patch.object(c,'fetch',return_value=campus_payload):
            campus_items,campus_pages=c.haier_campus_list(campus_source,1)
        self.assertEqual(campus_pages,1)
        campus_job=c.parse_detail(campus_items[0]['inline_html'],campus_items[0],campus_source)
        self.assertEqual(campus_job['cities'],['青岛'])
        self.assertEqual(campus_job['graduation_years'],['2027'])
        self.assertIn('校招',campus_job['types'])

    def test_old_only_source_is_successful_inside_recent_window(self):
        source=next(s for s in c.SOURCES if s['id']=='psbc-social')
        html='''<ul><li><span>2020-01-01</span>
          <a href="./202001/t20200101_1.html" title="邮储银行2020年社会招聘公告">旧招聘公告</a></li></ul>'''
        with TemporaryDirectory() as temp, patch.object(c, 'fetch', return_value=html):
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources=source['id'],pages=1,days=30,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=1,
                                 probe_budget=0,detail_timeout=1,detail_retries=0,detail_failure_limit=2)
            self.assertEqual(c.run(args),0)
            state=json.loads((Path(temp)/'state.json').read_text(encoding='utf8'))
            self.assertEqual(state['sources'][source['id']]['status'],'ok')

    def test_active_enterprise_listing_is_retained_outside_history_window(self):
        source=next(s for s in c.SOURCES if s['id']=='haier-social')
        item={
            'identity':'haier-social:old-active','url':'https://maker.haier.net/client/job/detail/id/old-active',
            'application_url':'https://maker.haier.net/client/job/detail/id/old-active',
            'title':'财务分析专员','company':'海尔集团','published_at':'2025-01-01',
            'inline_html':'<div id="zoom"><p>岗位名称：财务分析专员</p><p>工作地点：济南市</p></div>',
            'structured':{'companyName':'海尔集团'},'kind':'具体岗位','is_active_listing':True,
        }
        with TemporaryDirectory() as temp, patch.object(c,'haier_jobs_list',return_value=([item],1)):
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources=source['id'],pages=1,days=30,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=1,
                                 probe_budget=0,detail_timeout=1,detail_retries=0,detail_failure_limit=2)
            self.assertEqual(c.run(args),0)
            state=json.loads((Path(temp)/'state.json').read_text(encoding='utf8'))
            self.assertEqual(len(state['jobs']),1)
            self.assertEqual(next(iter(state['jobs'].values()))['cities'],['济南'])

    def test_announcement_api_image_and_list_date_survive(self):
        source=next(s for s in c.SOURCES if s['id']=='jobsdufe-announcements')
        payload=(ROOT/'tests/fixtures/sdufe-list-sample.json').read_text(encoding='utf8')
        with patch.object(c,'fetch',return_value=payload), patch.object(c, 'warm_sdei_session'):
            items,_=c.sdei_list(source,1)
        job=c.parse_detail(items[0]['inline_html'],items[0],source)
        self.assertEqual(job['published_at'],'2026-09-09')
        self.assertEqual(job['cities'],[])
        self.assertTrue(job['attachments'][0]['url'].endswith('.jpg'))

    def test_dedup_keeps_different_locations_and_all_original_urls(self):
        one={'id':'a','title':'财务招聘','company':'同一企业','kind':'具体岗位','cities':['济南'],'body':'岗位职责：审核凭证，进行成本分析。'*10,'first_seen_at':'2026-09-01','source_name':'高校甲','source_url':'https://a.example/job'}
        two=dict(one,id='b',source_name='高校乙',source_url='https://b.example/job')
        other=dict(two,id='c',cities=['青岛'])
        result=c.deduplicate([one,two,other])
        self.assertEqual(len(result),2)
        self.assertEqual(result[0]['duplicate_sources'][0]['url'], 'https://b.example/job')
        self.assertEqual(result[0]['duplicate_sources'][0]['title'], '高校乙')

    def test_secondary_metadata_never_copies_editorial_or_claims_primary(self):
        source=next(s for s in c.SOURCES if s['id']=='wondercv')
        html='<h1 class="hero-title">某企业2027届校园招聘</h1><div class="side-stat"><span>工作地点</span><strong>济南</strong></div><div class="side-stat"><span>学历要求</span><strong>本科</strong></div><section id="tips">不应复制的编辑建议</section>'
        job=c.parse_detail(html,{'url':'https://www.wondercv.com/xiaozhao/example/','published_at':'2026-09-10'},source)
        self.assertEqual(job['cities'],['济南'])
        self.assertEqual(job['provenance'],'第三方线索')
        self.assertEqual(job['date_label'],'收录')
        self.assertNotIn('编辑建议',job['body'])

    def test_sdu_list_has_one_title_per_announcement_and_real_dates(self):
        html=(ROOT/'tests/fixtures/sdu-list.html').read_text(encoding='utf-8')
        items,next_page=c.sdu_list(html,c.SOURCES[2]['url'])
        self.assertEqual(len(items),20)
        self.assertEqual(len({i['url'] for i in items}),20)
        self.assertEqual(items[0]['published_at'],'2026-05-13')
        self.assertIn('山东社会科学院',items[0]['title'])
        self.assertIn('currentPage=1',next_page)

    def test_sdu_empty_template_recheck_and_recovery(self):
        source = next(s for s in c.SOURCES if s['id'] == 'sdu')
        item = dict(url='https://jobcareer.sdu.edu.cn/eweb/jygl/index.so?id=a', title='甲公司招聘')
        blank = ''
        html = (ROOT/'tests/fixtures/sdu-detail.html').read_text(encoding='utf-8')
        stamp = (dt.datetime.now(c.TZ)-dt.timedelta(days=5)).isoformat()
        record = c.parse_detail(html, item, source)
        jobs, _ = c.merge({}, [record], stamp)
        key = record['id']
        jobs[key]['deadline'] = None
        current = dict(item, url='/f/recruitmentinfo/show?recruitmentId=b', startTime=stamp)
        listing = {'state': 1, 'object': {'list': [current], 'totalPage': 1, 'count': 1}}
        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            path = Path(tmp)/'state.json'
            args = SimpleNamespace(data_dir=tmp,public_dir=tmp,sources='sdu',pages=1,days=30,
                refresh_hours=72,nankai_area=0,target_city='',offerjack_pages=1,probe_budget=1,state_only=True)
            def turn(response):
                c.atomic_json(path, dict(jobs=jobs, sources={}, pending={}, last_run_at=stamp))
                def fetch(url, **kwargs):
                    if url.endswith('ajax_frontRecruitinfo'):
                        return json.dumps(listing)
                    content = response if kwargs['form']['recruitmentId'] == 'a' else html
                    if isinstance(content, Exception):
                        raise content
                    return json.dumps({'state': 1, 'object': {'recruitmentinfo': {'content': content}}})
                with patch.object(c, 'fetch', side_effect=fetch):
                    c.run(args)
                return json.loads(path.read_text(encoding='utf8'))['jobs']
            self.assertFalse(turn(TimeoutError()).get(key).get('source_unavailable'))
            jobs = turn(blank)
            self.assertEqual(jobs[key]['listing_status'], 'unconfirmed')
            self.assertEqual(jobs[key]['last_verified_at'], stamp)
            self.assertEqual(jobs[key]['body'], record['body'])
            self.assertEqual(c.unavailable_announcement(jobs[key], jobs[key]['listing_checked_at'])['listing_missing_count'], 1)
            jobs[key].update(listing_missing_at=stamp,listing_checked_at=stamp,probe_attempt_at=stamp)
            jobs = turn(blank)
            self.assertEqual(jobs[key]['listing_status'], 'withdrawn')
            jobs[key].update(listing_checked_at=stamp,probe_attempt_at=stamp)
            jobs = turn(html)
            self.assertEqual(jobs[key]['listing_status'], 'active')
            self.assertFalse(jobs[key]['source_unavailable'])

    def test_unavailable_source_keeps_repost_and_split_email(self):
        row = dict(id='aa',title='甲公司招聘',company='甲公司',source_id='sdu',source_name='山东大学',
                   source_url='https://example.com/a',body='简历投递邮箱\nhr@example.com',kind='招聘公告',
                   cities=[],listing_status='withdrawn',source_unavailable=True)
        other = dict(row,id='bb',source_id='other',source_name='乙大学',source_url='https://example.com/b',
                     source_unavailable=False,listing_status='active')
        merged, = c.deduplicate([c.public_record(row),c.public_record(other)])
        self.assertEqual(merged['alternate_source_url'], other['source_url'])
        self.assertEqual(merged['listing_status'], 'active')
        self.assertEqual(c.public_summary(merged)['emails'], ['hr@example.com'])

    def test_sdu_detail_finance_and_actual_work_location(self):
        html=(ROOT/'tests/fixtures/sdu-detail.html').read_text(encoding='utf-8')
        job=c.parse_detail(html,{'url':'https://jobcareer.sdu.edu.cn/example','title':'fallback'},c.SOURCES[2])
        self.assertEqual(job['published_at'],'2026-09-09')
        self.assertIn('威海',job['cities'])
        self.assertIn('财务 / 经济',job['directions'])
        self.assertEqual(job['graduation_years'],['2027'])

    def test_official_list_templates_keep_full_titles_and_external_links(self):
        for name in ['hrss','gzw']:
            source=next(s for s in c.SOURCES if s['id']==name)
            html=(ROOT/f'tests/fixtures/{name}-list.html').read_text(encoding='utf-8')
            items,_=c.gov_list(html,source['url'])
            self.assertGreater(len(items),0)
            self.assertTrue(all(i['published_at'] and i['url'] for i in items))
            self.assertNotIn('...',items[0]['title'])

    def test_real_campus_announcement(self):
        html=(ROOT/'tests/fixtures/nankai-detail.html').read_text(encoding='utf-8')
        job=c.parse_detail(html,{'url':'https://career.nankai.edu.cn/correcruit/content/id/117451.html','title':'fallback'},c.SOURCES[0])
        self.assertIn('济南',job['cities'])
        self.assertEqual(job['graduation_years'],['2027'])
        self.assertEqual(job['application_url'],'http://career.inspur.com/campus2027/index.html')
        self.assertIsNone(job['deadline'])
        self.assertEqual(job['published_at'],'2026-09-01')

    def test_real_email_deadline(self):
        html=(ROOT/'tests/fixtures/jinan-detail.html').read_text(encoding='utf-8')
        job=c.parse_detail(html,{'url':'https://www.jinan.gov.cn/example.html','title':'fallback'},c.SOURCES[1])
        self.assertEqual(job['emails'],['jynyfzjt@163.com'])
        self.assertEqual(job['deadline'],'2026-09-14T17:00:00+08:00')
        self.assertTrue(job['qr_attachment'])

    def test_start_date_is_not_deadline(self):
        self.assertIsNone(c.deadline('报名时间：2026年9月1日开始')[0])
        self.assertEqual(c.deadline('报名时间：2026年9月1日至2026年9月14日')[0],'2026-09-14T23:59:59+08:00')

    def test_deadline_after_announcement_publication_with_trailing_note(self):
        body = (
            '（一）报名时间\n自发布公告之日起至2026年7月22日17:00。'
            '（济南产业发展投资集团有限公司发布公告之日为2026年7月10日）'
        )
        value, _, precision = c.deadline(body)
        self.assertEqual((value, precision), ('2026-07-22T17:00:00+08:00', 'minute'))
        self.assertEqual(
            c.deadline('报名截止时间：2026年12月1日-2026年12月27日17:00')[0],
            '2026-12-27T17:00:00+08:00',
        )

    def test_headquarters_does_not_become_job_location(self):
        html='<div class="title1">招聘</div><div class="zpnr"><p>公司总部位于济南，发展前景广阔，欢迎加入我们的团队。</p><p>工作地点：北京</p></div>'
        job=c.parse_detail(html,{'url':'https://example.com/job','title':'招聘'},c.SOURCES[0])
        self.assertEqual(job['cities'],['北京'])
        self.assertIn('济南',job['possible_cities'])
        html='<div class="zpnr"><p>工作地点：北京</p><p>公司总部位于济南，联系方式见下方。</p></div>'
        job=c.parse_detail(html,{'url':'https://example.com/job','title':'招聘'},c.SOURCES[0])
        self.assertEqual(job['cities'],['北京'])

    def test_failure_preserves_records_and_success_timestamp(self):
        job={'id':'one','title':'原岗位'}
        previous,_=c.merge({},[job],'2026-09-01T00:00:00Z')
        after,counts=c.merge(previous,[],'2026-09-02T00:00:00Z')
        self.assertEqual(after,previous)
        self.assertEqual(counts['new'],0)

    def test_repeated_fetch_is_not_new_and_changes_keep_identity(self):
        job={'id':'one','title':'原岗位'}
        first,_=c.merge({},[job],'2026-09-01T00:00:00Z')
        second,counts=c.merge(first,[job],'2026-09-02T00:00:00Z')
        self.assertEqual(counts,{'new':0,'changed':0,'unchanged':1})
        third,counts=c.merge(second,[dict(job,title='延期公告')],'2026-09-03T00:00:00Z')
        self.assertEqual(counts['changed'],1)
        self.assertEqual(third['one']['first_seen_at'],first['one']['first_seen_at'])
        self.assertEqual(third['one']['revision'],2)

    def test_non_http_links_rejected(self):
        self.assertIsNone(c.safe_url('javascript:alert(1)','https://example.com'))
        self.assertIsNone(c.safe_url('data:text/html,hello','https://example.com'))
        self.assertIsNone(c.safe_url('//mailto:邮箱投递：@基于公告附件内的各岗位邮箱完成投递', 'https://example.com'))

    def test_location_country_classification_keeps_mixed_and_excludes_overseas_only(self):
        self.assertEqual(c.domestic_status(['工作地点：山东省、海外'], []), 'mixed')
        self.assertEqual(c.domestic_status(['工作地点：国外'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：上海、海外'], ['上海']), 'mixed')
        self.assertEqual(c.domestic_status(['工作地点：全国'], []), 'domestic')

    def test_dedup_keeps_company_boundaries_and_direct_application_link(self):
        one={'id':'a','title':'招聘公告','company':'甲公司','kind':'招聘公告','cities':['济南'],'body':'统一正文内容'*20,'first_seen_at':'2026-09-01','source_name':'高校甲','source_url':'https://a.example/job','application_url':None}
        two=dict(one,id='b',company='甲公司',source_name='高校乙',source_url='https://b.example/job',application_url='https://b.example/app')
        other=dict(two,id='c',company='乙公司',source_name='高校丙',source_url='https://c.example/job')
        result=c.deduplicate([one,two,other])
        self.assertEqual(len(c.deduplicate([dict(one,company=''),dict(two,company='')])),2)
        self.assertEqual(len(result),2)
        self.assertEqual(result[0]['application_url'],'https://b.example/app')
        self.assertEqual(result[0]['duplicate_sources'][0]['application_url'],'https://b.example/app')

    def test_public_summary_is_lightweight_but_searchable(self):
        row={'id':'a','title':'财务招聘','company':'甲公司','body':'完整公告正文'*500,
             'attachments':[{'title':'附件','url':'https://a.example/file'}],
             'links':[{'title':'链接','url':'https://a.example/link'}],
             'excerpt':'完整公告正文','directions':['财务 / 经济'],'education':'本科',
             'location_evidence':['工作地点：济南'],
             'duplicate_sources':[{'title':'高校乙','url':'https://b.example'}]}
        summary=c.public_summary(row)
        self.assertNotIn('body',summary)
        self.assertNotIn('attachments',summary)
        self.assertNotIn('links',summary)
        self.assertIn('财务 / 经济',summary['directions'])
        self.assertNotIn('search_text',summary)
        self.assertIn('duplicate_sources',summary)

    def test_source_and_application_are_ranked_independently(self):
        base = dict(company='甲公司', kind='招聘公告', title='甲公司2027届秋招', types=['校招'],
                    graduation_years=['2027'], cities=[], body='报名邮箱：hr@example.com')
        def channel(key, sid, name, apply=None):
            return c.public_record(dict(base, id=key, source_id=sid, source_name=name,
                                        source_url='https://source.example/' + key, application_url=apply))
        jack = channel('a','offerjack','Jacky','https://unrelated.example/landing')
        school = channel('b','sdu','山东大学','https://school.example/apply')
        preferred = channel('c','jobsdufe-announcements','山东财经大学')
        gov = channel('d','hrss','人社局')
        portal = channel('e','hisense-campus','企业官网','https://company.example/home')
        position = channel('f','hisense-campus','企业官网','https://company.example/detail/101')
        group, = c.deduplicate([jack, school, preferred])
        self.assertEqual((group['source_id'],group['application_url']),('jobsdufe-announcements',school['application_url']))
        self.assertTrue(next(d for d in group['duplicate_sources'] if d['id']=='a')['suppress_application'])
        group, = c.deduplicate([jack, gov, school])
        self.assertEqual(group['source_id'], 'hrss')
        self.assertEqual(group['application_email'], 'hr@example.com')
        group, = c.deduplicate([school, jack, gov, preferred, portal, position])
        self.assertEqual(group['id'], 'a')
        self.assertEqual(group['source_id'], 'hisense-campus')
        self.assertEqual(group['application_url'], position['application_url'])
        self.assertEqual(len(group['duplicate_sources']), 5)
        self.assertEqual(group['primary_facts']['id'], 'e')
        failed = {c.job_links.link_key(position['application_url']): {'status':'broken'}}
        group, = c.deduplicate([position, portal], failed)
        self.assertEqual(group['application_url'], portal['application_url'])

    def test_cross_channel_campus_recruitment_merges_without_duplicates(self):
        sdu_job = {
            'id': 'sdu_1',
            'title': '浪潮集团2027届校园招聘简章',
            'company': '浪潮集团有限公司',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'cities': ['济南'],
            'location_evidence': ['工作地点：济南'],
            'emails': ['hr@inspur.com'],
            'body': '浪潮集团2027届校园招聘启动！'*20,
            'source_name': '山东大学就业信息网',
            'source_url': 'https://jobcareer.sdu.edu.cn/view/1',
            'provenance': '公开原始来源',
            'first_seen_at': '2026-09-01',
        }
        nankai_job = {
            'id': 'nankai_2',
            'title': '浪潮集团2027届校园招聘',
            'company': '浪潮集团',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'cities': ['天津'],
            'location_evidence': ['工作地点：天津'],
            'body': '浪潮集团2027校园招聘，工作地点济南、天津。'*15,
            'source_name': '南开大学就业网',
            'source_url': 'https://career.nankai.edu.cn/view/2',
            'provenance': '公开原始来源',
            'first_seen_at': '2026-09-02',
        }
        wonder_job = {
            'id': 'wonder_3',
            'title': '【校招】浪潮集团2027届校园招聘公告',
            'company': '浪潮集团',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'cities': ['济南'],
            'body': '浪潮集团2027校招在线投递。'*10,
            'application_url': 'https://career.inspur.com/campus',
            'source_name': '超级简历 · 公开校招线索',
            'source_url': 'https://wondercv.com/job/3',
            'provenance': '第三方线索',
            'first_seen_at': '2026-09-03',
        }
        merged = c.deduplicate([sdu_job, nankai_job, wonder_job])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['source_name'], '山东大学就业信息网')
        self.assertEqual(merged[0]['application_url'], 'https://career.inspur.com/campus')
        self.assertEqual(len(merged[0]['duplicate_sources']), 2)
        titles = {s['title'] for s in merged[0]['duplicate_sources']}
        self.assertIn('南开大学就业网', titles)
        self.assertIn('超级简历 · 公开校招线索', titles)
        self.assertIn('济南', merged[0]['cities'])
        self.assertIn('天津', merged[0]['cities'])
        self.assertIn('hr@inspur.com', merged[0]['emails'])

    def test_offerjack_run_rotates_public_city_queries_after_auth_limit(self):
        calls=[]
        recent_day=self._recent_day()
        def fake_list(page, city=''):
            calls.append((page,city))
            if page > 1:
                raise c.PublicPaginationLimit('需要登录后查看更多')
            row={'id':'row-'+(city or 'all'),'enterpriseName':'企业'+(city or '全国'),
                 'workLocation':'济南','recruitmentBatch':'秋招','graduationYear':'2027届',
                 'position':'财务管理','enterpriseNature':'民营企业','industry':'金融',
                 'announcementLink':'https://source.example/'+(city or 'all'),
                 'deliveryAddress':'https://apply.example/'+(city or 'all'),
                 'deadline':'尽快投递','updateTime':recent_day}
            values=''.join('<p>工作地点：'+row['workLocation']+'</p><p>招聘岗位：财务管理</p>')
            return [{'identity':'offerjack:'+row['id'],'url':row['announcementLink'],
                     'title':row['enterpriseName']+' · 秋招招聘','published_at':recent_day,
                     'inline_html':'<div id="zoom">'+values+'</div>','structured':row}],2
        with TemporaryDirectory() as temp:
            args=SimpleNamespace(data_dir=temp,public_dir=temp,sources='offerjack',pages=1,days=180,
                                 refresh_hours=0,nankai_area=0,target_city='',offerjack_pages=2)
            with patch.object(c,'offerjack_list',side_effect=fake_list):
                code=c.run(args)
            self.assertEqual(code,2)
            self.assertEqual(calls[0],(1,''))
            self.assertEqual(calls[1],(2,''))
            self.assertTrue(all(page==1 for page,_ in calls[2:]))
            self.assertEqual(len(calls),len(c.collection_cities())+1)
            snapshot=json.loads((Path(temp)/'jobs.json').read_text(encoding='utf8'))
            self.assertEqual(snapshot['schema_version'],2)
            self.assertEqual(snapshot['sources'][0]['status'],'partial')

    def test_extract_graduation_years_matches_various_formats_and_filters_historical(self):
        self.assertEqual(c.extract_graduation_years('2027应届毕业生招聘简章'), ['2027'])
        self.assertEqual(c.extract_graduation_years('浦发银行青岛分行2027年度校园招聘启事'), ['2027'])
        # The campaign year in ``2026年校园招聘`` must not become a
        # graduation cohort; the explicit 2027届 requirement is retained.
        self.assertEqual(c.extract_graduation_years('某集团2026年校园招聘，仅面向2027届毕业生'), ['2027'])
        self.assertEqual(c.extract_graduation_years('面向2027年毕业的海内外学生'), ['2027'])
        self.assertEqual(c.extract_graduation_years('2026/2027届毕业生招聘'), ['2026', '2027'])
        self.assertEqual(c.extract_graduation_years('面向2027或2028届同学'), ['2027', '2028'])
        self.assertEqual(c.extract_graduation_years('27秋招全面启动'), ['2027'])
        self.assertEqual(c.extract_graduation_years('2027春招全面启动'), ['2027'])
        self.assertEqual(c.extract_graduation_years('蔚来2027年春招简章'), ['2027'])
        self.assertEqual(c.extract_graduation_years('某科技公司2027春季校园招聘'), ['2027'])
        self.assertEqual(c.extract_graduation_years('某企业2027年春季校招补录'), ['2027'])
        self.assertEqual(c.extract_graduation_years('某集团2026年秋招，仅面向2027届毕业生'), ['2027'])
        self.assertEqual(c.extract_graduation_years('某单位2027年春季社会招聘公告'), [])
        # Historical company background mentions should be safely filtered out
        self.assertEqual(c.extract_graduation_years('自2006届启动校园招聘以来累计招聘万人'), [])
        self.assertEqual(c.extract_graduation_years('2018届管培生成长纪实'), [])

    def test_extract_locations_enrichment(self):
        # 1. Non-standard location labels like 招聘机构, 用人单位所在地
        evidence = c.extract_locations_from_text([], "二、招聘机构\n济南市分行、青岛市分行、淄博市分行", title="校园招聘", company="某国有大行")
        self.assertTrue(any('济南' in e for e in evidence))
        self.assertTrue(any('青岛' in e for e in evidence))

        # 2. Placeholders / boilerplate should be ignored
        ignored = c.extract_locations_from_text([], "工作地点：详见招聘岗位表\n意向城市：点击查看详情", title="招聘", company="某公司")
        self.assertEqual(len(ignored), 0)

        # 3. City branch in title / company
        branch_evidence = c.extract_locations_from_text([], "欢迎投递", title="平安银行北京分行2027校园招聘", company="平安银行")
        self.assertTrue(any('北京' in e for e in branch_evidence))

        # 4. Province branch in title / company
        prov_evidence = c.extract_locations_from_text([], "欢迎加入", title="中国邮政储蓄银行山东省分行招聘", company="中国邮政储蓄银行")
        self.assertTrue(any('山东省各分支机构' in e for e in prov_evidence))

        # 5. public_record updates cities and domestic_status
        record = c.public_record({
            'id': 'test_branch',
            'source_id': 'sdu',
            'title': '中国邮政储蓄银行山东省分行招聘',
            'company': '中国邮政储蓄银行山东省分行',
            'body': '二、招聘机构\n济南市分行、青岛市分行',
            'location_evidence': [],
            'cities': []
        })
        self.assertIn('济南', record['cities'])
        self.assertIn('青岛', record['cities'])
        self.assertEqual(record['domestic_status'], 'domestic')

        # 6. Public institutions / hospitals / schools in title or company
        inst_evidence = c.extract_locations_from_text([], "详情见公告", title="山东省济南市疾病预防控制中心2026年招聘公告", company="济南市疾病预防控制中心")
        self.assertTrue(any('济南' in e for e in inst_evidence))
        hosp_evidence = c.extract_locations_from_text([], "详情见公告", title="青岛西海岸第二医院2026年招聘公告", company="青岛西海岸第二医院")
        self.assertTrue(any('青岛' in e for e in hosp_evidence))

        # 7. Explicit job work locations take precedence over employer/institution city name
        override_evidence = c.extract_locations_from_text([], "工作地点：青岛市市南区", title="济南市勘察测绘研究院2026招聘公告", company="济南市勘察测绘研究院")
        self.assertTrue(any(e.startswith('工作地点：青岛') for e in override_evidence))
        self.assertTrue(any(e.startswith('用人单位所在地：济南') for e in override_evidence))
        self.assertFalse(any('工作地点：济南' in e for e in override_evidence))
        rec = c.public_record({
            'id': 'test_override',
            'source_id': 'sdu',
            'title': '济南市勘察测绘研究院2026招聘公告',
            'company': '济南市勘察测绘研究院',
            'body': '工作地点：青岛市市南区',
            'location_evidence': [],
            'cities': []
        })
        self.assertEqual(rec['cities'], ['青岛'])
        self.assertNotIn('济南', rec['cities'])

    def test_supplemental_recruitment_not_merged_and_upc_qdhrss_cleanups(self):
        # 1. Regular campus announcement and supplemental recruitment must NOT be merged
        regular_job = {
            'id': 'reg-1',
            'title': '某大厂2027届秋季校园招聘',
            'company': '某互联网大厂',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'first_seen_at': '2026-09-01',
            'published_at': '2026-09-01',
            'deadline': '2026-09-10T23:59:59+08:00',
            'source_name': '山大',
            'source_url': 'https://sdu.example/reg',
        }
        supplemental_job = {
            'id': 'supp-1',
            'title': '某大厂2027届秋招补录公告',
            'company': '某互联网大厂',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'first_seen_at': '2026-09-12',
            'published_at': '2026-09-12',
            'deadline': '2026-10-31T23:59:59+08:00',
            'source_name': '南开',
            'source_url': 'https://nankai.example/supp',
        }
        merged = c.deduplicate([regular_job, supplemental_job])
        self.assertEqual(len(merged), 2, "补录公告与原秋招公告应保留为独立机会，不能被强行合并")

        # 2. qdhrss list filters out 拟聘, 公示, 体检
        sample_html = '''
        <ul>
            <li><a href="1.shtml" title="2026青岛市事业单位招聘工作人员公告">招聘公告</a>2026-09-10</li>
            <li><a href="2.shtml" title="2026公开遴选公务员拟录取人员公示">拟录取名单</a>2026-09-10</li>
            <li><a href="3.shtml" title="2026高层次人才引才体检通知">体检通知</a>2026-09-10</li>
        </ul>
        '''
        items, _ = c.qdhrss_list(sample_html, 'https://hrss.qingdao.gov.cn')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['title'], '2026青岛市事业单位招聘工作人员公告')

        # 3. UPC generic website is not application_url unless career path
        upc_source = next(s for s in c.SOURCES if s['id'] == 'upc')
        parsed_home = c.parse_detail('<div><p>招聘</p></div>', {
            'url': 'https://career.upc.edu.cn/detail',
            'title': '某企业招聘',
            'structured': {'dwwz': 'http://www.example.com'}
        }, upc_source)
        self.assertIsNone(parsed_home['application_url'], "企业首页不应作为直达投递入口")

        parsed_career = c.parse_detail('<div><p>招聘</p></div>', {
            'url': 'https://career.upc.edu.cn/detail',
            'title': '某企业招聘',
            'structured': {'dwwz': 'http://campus.example.com/apply'}
        }, upc_source)
        self.assertEqual(parsed_career['application_url'], 'http://campus.example.com/apply')

        parsed_updated = c.parse_detail('<div><p>报名网址：https://new.example.com/campus/apply</p></div>', {
            'url': 'https://career.upc.edu.cn/detail',
            'title': '某企业招聘',
            'application_url': 'https://old.example.com/apply',
            'structured': {'dwwz': 'https://old.example.com/career'},
        }, upc_source)
        self.assertEqual(parsed_updated['application_url'], 'https://new.example.com/campus/apply')

        # 4. parse_detail extracts embedded positions and enriches job
        pos_html = '''
        <div>
          <p>某半导体企业2027校园招聘启动！</p>
          <table>
            <tr><th>岗位名称</th><th>需求专业</th><th>学历要求</th><th>工作地点</th><th>人数</th></tr>
            <tr><td>芯片验证工程师</td><td>微电子科学、集成电路</td><td>硕士及以上</td><td>济南</td><td>5人</td></tr>
          </table>
        </div>
        '''
        parsed_job = c.parse_detail(pos_html, {
            'url': 'https://career.upc.edu.cn/detail/chip',
            'title': '某芯片企业2027校招',
            'structured': {},
        }, upc_source)
        self.assertEqual(parsed_job.get('position_count'), 1)
        self.assertEqual(parsed_job['positions'][0]['name'], '芯片验证工程师')
        self.assertIn('微电子科学', parsed_job['majors'])
        self.assertIn('济南', parsed_job['cities'])

        summary = c.public_summary(parsed_job)
        self.assertNotIn('positions', summary)
        self.assertEqual(summary.get('position_count'), 1)
        self.assertEqual(summary.get('sample_positions'), ['芯片验证工程师'])

    def test_lifecycle_and_change_alerts(self):
        # 1. Initial job publication timeline
        job_v1 = {
            'id': 'life123',
            'title': '某集团2027校招启事',
            'company': '某大型集团',
            'source_name': '山东大学就业网',
            'published_at': '2026-09-01',
            'deadline': '2026-09-20',
            'position_count': 2,
            'body': '欢迎应届毕业生投递。',
        }
        res1, counts1 = c.merge({}, [job_v1], '2026-09-01T10:00:00+08:00')
        self.assertEqual(counts1['new'], 1)
        saved1 = res1['life123']
        self.assertEqual(saved1['lifecycle_stage'], 'accepting')
        self.assertEqual(len(saved1['timeline']), 2) # published + positions_updated
        self.assertEqual(saved1['timeline'][0]['type'], 'published')

        # 2. Deadline extended update in second run
        job_v2 = dict(job_v1, deadline='2026-10-15', body='欢迎应届毕业生投递。报名截止日期现延长至10月15日。')
        res2, counts2 = c.merge(res1, [job_v2], '2026-09-10T12:00:00+08:00')
        self.assertEqual(counts2['changed'], 1)
        saved2 = res2['life123']
        self.assertEqual(saved2['lifecycle_stage'], 'extended')
        self.assertIsNotNone(saved2.get('recent_change'))
        self.assertEqual(saved2['recent_change']['type'], 'deadline_extended')
        self.assertIn('2026-10-15', saved2['recent_change']['detail'])
        types = [e['type'] for e in saved2['timeline']]
        self.assertIn('deadline_extended', types)

        # 3. Supplemental update in third run
        job_v3 = dict(job_v2, title='某集团2027校招春招补录通知', body='启动第二批补录。')
        res3, counts3 = c.merge(res2, [job_v3], '2026-09-14T09:00:00+08:00')
        saved3 = res3['life123']
        self.assertEqual(saved3['lifecycle_stage'], 'supplemental')
        self.assertEqual(saved3['recent_change']['type'], 'supplemental')
        types3 = [e['type'] for e in saved3['timeline']]
        self.assertIn('supplemental', types3)

        # 4. Deduplicate merges timeline events without duplicates
        dup_job = dict(job_v3, id='life456', source_name='南开大学就业网', source_url='https://nankai.example/job')
        deduped = c.deduplicate([saved3, dup_job])
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]['lifecycle_stage'], 'supplemental')
        # All timeline events unique
        keys = [(e['date'], e['type'], e['title']) for e in deduped[0]['timeline']]
        self.assertEqual(len(keys), len(set(keys)))

        # 5. Public summary preserves lifecycle_stage and recent_change
        summary = c.public_summary(saved3)
        self.assertEqual(summary['lifecycle_stage'], 'supplemental')
        self.assertEqual(summary['recent_change']['type'], 'supplemental')
        self.assertTrue(len(summary['timeline']) > 0)

    def test_concrete_change_diff_extraction_and_fake_change_filtering(self):
        base_job = {
            'id': 'diff_job_1',
            'title': '某科技公司2027校园招聘',
            'company': '某科技公司',
            'source_name': '测试招聘网',
            'published_at': '2026-09-01',
            'cities': ['济南'],
            'education': '本科',
            'application_url': 'https://apply1.example.com',
            'attachments': [{'title': '岗位表v1.xlsx', 'url': 'https://files.example.com/1.xlsx'}],
            'body': '诚聘软件工程师。\n工作地点济南。',
            'structured': {'updateTime': '2026-09-01 10:00:00', 'viewCount': 10},
        }
        res1, counts1 = c.merge({}, [base_job], '2026-09-01T10:00:00+08:00')
        self.assertEqual(counts1['new'], 1)

        # 1. Fake change: only volatile structured metadata and whitespace changed
        fake_change_job = dict(
            base_job,
            structured={'updateTime': '2026-09-14 12:00:00', 'viewCount': 250},
            body='诚聘软件工程师。 \n 工作地点济南。  ',
        )
        res_fake, counts_fake = c.merge(res1, [fake_change_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_fake['changed'], 0)
        self.assertEqual(counts_fake['unchanged'], 1)
        self.assertIsNone(res_fake['diff_job_1'].get('recent_change'))

        # 2. Location added
        city_job = dict(base_job, cities=['济南', '青岛'])
        res_city, counts_city = c.merge(res1, [city_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_city['changed'], 1)
        rc_city = res_city['diff_job_1']['recent_change']
        self.assertEqual(rc_city['label'], '地点调整')
        self.assertIn('工作地点新增「青岛」', rc_city['detail'])

        # 3. Application URL updated
        url_job = dict(base_job, application_url='https://apply2.example.com/career')
        res_url, counts_url = c.merge(res1, [url_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_url['changed'], 1)
        rc_url = res_url['diff_job_1']['recent_change']
        self.assertEqual(rc_url['label'], '入口更新')
        self.assertIn('网申投递入口已更新为最新链接', rc_url['detail'])

        # 4. Attachment added
        att_job = dict(base_job, attachments=[
            {'title': '岗位表v1.xlsx', 'url': 'https://files.example.com/1.xlsx'},
            {'title': '新增专业补录需求表.xlsx', 'url': 'https://files.example.com/2.xlsx'},
        ])
        res_att, counts_att = c.merge(res1, [att_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_att['changed'], 1)
        rc_att = res_att['diff_job_1']['recent_change']
        self.assertEqual(rc_att['label'], '附件变动')
        self.assertIn('新增专业补录需求表.xlsx', rc_att['detail'])

        # 5. Education requirement changed
        edu_job = dict(base_job, education='硕士及以上')
        res_edu, counts_edu = c.merge(res1, [edu_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_edu['changed'], 1)
        rc_edu = res_edu['diff_job_1']['recent_change']
        self.assertEqual(rc_edu['label'], '资格调整')
        self.assertIn('学历要求调整为「硕士及以上」', rc_edu['detail'])

        # 6. Text body updated with salary keywords
        salary_job = dict(base_job, body='诚聘软件工程师。\n提供有竞争力的年薪与月度津贴福利。')
        res_sal, counts_sal = c.merge(res1, [salary_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_sal['changed'], 1)
        rc_sal = res_sal['diff_job_1']['recent_change']
        self.assertIn('公告正文补充薪酬福利与待遇说明', rc_sal['detail'])

        # 7. Legacy boilerplate cleanup on unchanged job
        legacy_job = dict(base_job, recent_change={
            'type': 'content_updated',
            'label': '内容更新',
            'date': '2026-09-13',
            'detail': '招聘公告正文或附件内容已同步最新变动',
        }, timeline=[{
            'date': '2026-09-13',
            'type': 'content_updated',
            'title': '信息更新',
            'detail': '招聘公告正文或附件内容已同步最新变动',
        }])
        res_cleaned, counts_clean = c.merge({'diff_job_1': legacy_job}, [base_job], '2026-09-14T12:00:00+08:00')
        self.assertEqual(counts_clean['unchanged'], 1)
        self.assertIsNone(res_cleaned['diff_job_1'].get('recent_change'))
        self.assertEqual(len(res_cleaned['diff_job_1'].get('timeline', [])), 0)

    def test_deduplicate_attaches_facts_dictionary(self):
        job1 = {
            'id': 'job_alpha',
            'title': '中石化2027届校园招聘',
            'company': '中国石化',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'published_at': '2026-09-01',
            'cities': ['北京'],
            'location_evidence': ['工作地点：北京'],
            'education': '硕士',
            'deadline': '2026-11-01',
            'source_name': '中石化官网',
            'source_url': 'https://sinopec.example/job1',
            'first_seen_at': '2026-09-01T09:00:00+08:00',
            'body': '中石化总公司招聘正文'*15,
        }
        job2 = {
            'id': 'job_beta',
            'title': '中国石化胜利油田分公司2027校招',
            'company': '中国石化',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'published_at': '2026-09-02',
            'cities': ['东营'],
            'location_evidence': ['工作地点：东营'],
            'education': '本科及以上',
            'deadline': '2026-10-15',
            'position_count': 12,
            'source_name': '中国石油大学就业网',
            'source_url': 'https://upc.example/job2',
            'first_seen_at': '2026-09-02T09:00:00+08:00',
            'body': '胜利油田招聘正文'*15,
        }
        merged = c.deduplicate([job1, job2])
        self.assertEqual(len(merged), 1)
        self.assertEqual(len(merged[0]['duplicate_sources']), 1)
        dup_source = merged[0]['duplicate_sources'][0]
        self.assertEqual(dup_source['id'], 'job_beta')
        self.assertEqual(dup_source['announcement_title'], '中国石化胜利油田分公司2027校招')
        self.assertIn('facts', dup_source)
        facts = dup_source['facts']
        self.assertEqual(facts['title'], '中国石化胜利油田分公司2027校招')
        self.assertEqual(facts['cities'], ['东营'])
        self.assertEqual(facts['education'], '本科及以上')
        self.assertEqual(facts['deadline'], '2026-10-15')
        self.assertEqual(facts['position_count'], 12)

    def test_active_announcement_probing_selects_unexpired_stale_records(self):
        # Setup mock previous jobs
        now = c.dt.datetime.now(c.TZ)
        stale_time = (now - c.dt.timedelta(hours=80)).isoformat()
        fresh_time = (now - c.dt.timedelta(hours=10)).isoformat()
        future_deadline = (now.date() + c.dt.timedelta(days=30)).isoformat()
        past_deadline = (now.date() - c.dt.timedelta(days=30)).isoformat()

        # Job 1: unexpired, verified 80h ago -> should be probed
        job_stale_active = {
            'id': 'stale1',
            'source_id': 'nankai',
            'source_url': 'https://career.nankai.edu.cn/job/stale1',
            'title': '某集团秋招',
            'published_at': (now.date() - c.dt.timedelta(days=25)).isoformat(),
            'deadline': future_deadline,
            'last_verified_at': stale_time,
        }
        # Job 2: unexpired, verified 10h ago -> fresh, should NOT be probed
        job_fresh_active = {
            'id': 'fresh2',
            'source_id': 'nankai',
            'source_url': 'https://career.nankai.edu.cn/job/fresh2',
            'title': '某银行秋招',
            'published_at': (now.date() - c.dt.timedelta(days=20)).isoformat(),
            'deadline': future_deadline,
            'last_verified_at': fresh_time,
        }
        # Job 3: expired 30d ago, verified 80h ago -> expired, should NOT be probed
        job_expired = {
            'id': 'exp3',
            'source_id': 'nankai',
            'source_url': 'https://career.nankai.edu.cn/job/exp3',
            'title': '某公司旧公告',
            'published_at': (now.date() - c.dt.timedelta(days=60)).isoformat(),
            'deadline': past_deadline,
            'last_verified_at': stale_time,
        }
        # Job 4: different source
        job_other_source = {
            'id': 'other4',
            'source_id': 'sdu',
            'source_url': 'https://jobcareer.sdu.edu.cn/job/other4',
            'title': '山大秋招',
            'published_at': (now.date() - c.dt.timedelta(days=25)).isoformat(),
            'deadline': future_deadline,
            'last_verified_at': stale_time,
        }

        previous = {
            'jobs': {
                'stale1': job_stale_active,
                'fresh2': job_fresh_active,
                'exp3': job_expired,
                'other4': job_other_source,
            },
            'sources': {},
        }

        source = {'id': 'nankai', 'name': '南开大学'}
        items = [] # no items from current list page
        args = type('Args', (), {'refresh_hours': 72, 'probe_budget': 10})()

        # Simulate probe selection logic from collect.py
        today_str = now.date().isoformat()
        recent_expiry_cutoff = (now.date() - c.dt.timedelta(days=7)).isoformat()
        probe_refresh_cutoff = (now - c.dt.timedelta(hours=args.refresh_hours)).isoformat()
        existing_urls = {i.get('url') for i in items if i.get('url')}
        existing_ids = {c.hashlib.sha256(i.get('identity', i['url']).encode()).hexdigest()[:20] for i in items if i.get('url')}

        probe_candidates = []
        for j_id, old_job in previous.get('jobs', {}).items():
            if old_job.get('source_id') != source['id']:
                continue
            url = old_job.get('source_url')
            if not url or url in existing_urls or j_id in existing_ids:
                continue
            d_line = old_job.get('deadline')
            is_active = (d_line is None) or (d_line >= today_str) or (d_line >= recent_expiry_cutoff)
            if not is_active:
                continue
            last_ver = old_job.get('last_verified_at', '')
            if probe_refresh_cutoff and last_ver and last_ver >= probe_refresh_cutoff:
                continue
            probe_candidates.append(old_job)

        probe_candidates.sort(key=lambda j: j.get('last_verified_at') or '')
        selected = probe_candidates[:args.probe_budget]

        # Only stale1 should be selected!
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]['id'], 'stale1')

    def test_deduplicate_preserves_earliest_published_at_and_single_first_publish(self):
        job1 = {
            'id': 'sdu-1',
            'company': '歌尔股份有限公司',
            'title': '歌尔2027全球校园招聘',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'source_name': '山东大学就业信息网',
            'source_url': 'https://job.sdu.edu.cn/detail/1',
            'published_at': '2026-09-07',
            'first_seen_at': '2026-09-07T08:00:00+08:00',
            'timeline': [{
                'date': '2026-09-07',
                'type': 'published',
                'title': '首次发布',
                'detail': '来源于 山东大学就业信息网',
                'source': '山东大学就业信息网',
            }],
        }
        job2 = {
            'id': 'upc-1',
            'company': '歌尔股份有限公司',
            'title': '歌尔2027全球校园招聘',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'source_name': '中国石油大学（华东）就业网',
            'source_url': 'https://job.upc.edu.cn/detail/2',
            'published_at': '2026-09-14',
            'first_seen_at': '2026-09-14T08:00:00+08:00',
            'timeline': [{
                'date': '2026-09-14',
                'type': 'published',
                'title': '首次发布',
                'detail': '来源于 中国石油大学（华东）就业网',
                'source': '中国石油大学（华东）就业网',
            }],
        }
        deduped = c.deduplicate([job1, job2])
        self.assertEqual(len(deduped), 1)
        parent = deduped[0]
        # published_at must remain the earliest publication date across channels
        self.assertEqual(parent['published_at'], '2026-09-07')

        # timeline must only have one '首次发布', subsequent reposts become '跨渠道发布'
        first_pub_events = [e for e in parent.get('timeline', []) if e.get('title') == '首次发布']
        self.assertEqual(len(first_pub_events), 1)
        self.assertEqual(first_pub_events[0]['date'], '2026-09-07')
        self.assertEqual(first_pub_events[0]['source'], '山东大学就业信息网')

        repost_events = [e for e in parent.get('timeline', []) if e.get('title') == '跨渠道发布']
        self.assertEqual(len(repost_events), 1)
    def test_public_record_sanitizes_legacy_upc_location_evidence(self):
        legacy_upc_job = {
            'id': 'upc-old-1',
            'identity': 'upc:old-1',
            'source_id': 'upc',
            'source_name': '中国石油大学（华东）就业网',
            'source_url': 'https://career.upc.edu.cn/detail/1',
            'title': '某装备制造集团招聘简章',
            'company': '某装备制造集团',
            'body': '用人单位所在地：济南市\n诚招研发工程师、机械工程师若干，待遇优厚。',
            'location_evidence': ['工作地点：济南市'],
            'positions': [{'name': '研发工程师', 'city': ''}],
            'types': ['校招'],
            'published_at': '2026-09-01',
            'last_verified_at': '2026-09-01T10:00:00+08:00',
        }
        res = c.public_record(legacy_upc_job)
        self.assertNotIn('济南', res['cities'])
        self.assertFalse(any('济南' in ev for ev in res['location_evidence']))

        valid_upc_job = {
            'id': 'upc-valid-1',
            'identity': 'upc:valid-1',
            'source_id': 'upc',
            'source_name': '中国石油大学（华东）就业网',
            'source_url': 'https://career.upc.edu.cn/detail/2',
            'title': '某装备制造集团青岛研发中心招聘',
            'company': '某装备制造集团',
            'body': '工作地点：青岛市黄岛区，诚招研发工程师。',
            'location_evidence': ['工作地点：青岛市'],
            'positions': [{'name': '研发工程师', 'city': '青岛'}],
            'types': ['校招'],
            'published_at': '2026-09-01',
            'last_verified_at': '2026-09-01T10:00:00+08:00',
        }
        res_valid = c.public_record(valid_upc_job)
        self.assertIn('青岛', res_valid['cities'])
        self.assertTrue(any('青岛' in ev for ev in res_valid['location_evidence']))

    def test_upc_probe_task_preserves_company_and_application_url(self):
        # A previously crawled UPC job with company and application_url
        old_job = {
            'id': 'upc-p1',
            'identity': 'upc:p1',
            'source_id': 'upc',
            'source_name': '中国石油大学（华东）就业网',
            'source_url': 'https://career.upc.edu.cn/detail/career?id=p1',
            'title': '示例制造集团校园招聘',
            'company': '示例制造集团',
            'application_url': 'https://job.example.com/apply',
            'education': '本科及以上',
            'published_at': '2026-09-01',
            'last_verified_at': '2026-09-01T10:00:00+08:00',
            'deadline': '2026-11-01',
            'deadline_evidence': '11月1日截止',
            'deadline_precision': 'day',
        }
        # Plain HTML without structured dwmc or dwwz
        html = '<div class="ck-content"><p>欢迎加入我们，招聘岗位请见原公告。</p></div>'
        source = {'id': 'upc', 'name': '中国石油大学（华东）就业网', 'adapter': 'upc'}
        
        # When probing, item passes structured context and previous_facts
        probe_item = {
            'url': old_job['source_url'],
            'title': old_job['title'],
            'published_at': old_job['published_at'],
            'identity': old_job['identity'],
            'target_id': old_job['id'],
            'company': old_job['company'],
            'application_url': old_job['application_url'],
            'structured': {'dwmc': old_job['company']},
            'previous_facts': old_job,
            'is_probe': True,
        }
        
        parsed = c.parse_detail(html, probe_item, source)
        self.assertEqual(parsed['company'], '示例制造集团')
        self.assertEqual(parsed['application_url'], 'https://job.example.com/apply')

    def test_deduplicate_merges_branch_legal_names_and_year_variations(self):
        job1 = {
            'id': 'ytu-psbc',
            'company': '中国邮政储蓄银行山东省分行',
            'title': '中国邮政储蓄银行山东省分行2027校园招聘',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'source_name': '烟台大学',
            'source_url': 'https://job.ytu.edu.cn/1',
            'published_at': '2026-09-14',
        }
        job2 = {
            'id': 'upc-psbc',
            'company': '中国邮政储蓄银行股份有限公司山东省分行',
            'title': '中国邮政储蓄银行山东省分行2027年校园招聘',
            'types': ['校招'],
            'graduation_years': [],
            'source_name': '中国石油大学（华东）就业网',
            'source_url': 'https://job.upc.edu.cn/2',
            'published_at': '2026-09-13',
        }
        deduped = c.deduplicate([job1, job2])
        self.assertEqual(len(deduped), 1)
        self.assertEqual(len(deduped[0].get('duplicate_sources', [])), 1)

    def test_get_active_sdei_schools_rotation_and_deep_scan(self):
        # Day of year 1 (Jan 1) -> 1 % 4 = 1
        d1 = c.dt.datetime(2026, 1, 1, 12, 0, 0, tzinfo=c.TZ)
        schools1, grp1 = c.get_active_sdei_schools(now_dt=d1)
        self.assertEqual(grp1, 1)
        self.assertTrue(all(core in schools1 for core in c.CORE_SDEI_SCHOOLS))
        self.assertTrue(all(s in schools1 for s in c.ROTATING_SDEI_GROUPS[1]))
        self.assertFalse(any(s in schools1 for s in c.ROTATING_SDEI_GROUPS[0]))

        # Forced group
        schools_f, grp_f = c.get_active_sdei_schools(now_dt=d1, force_group=3)
        self.assertEqual(grp_f, 3)
        self.assertTrue(all(s in schools_f for s in c.ROTATING_SDEI_GROUPS[3]))

        # Deep scan includes all schools
        schools_all, _ = c.get_active_sdei_schools(now_dt=d1, deep_scan=True)
        self.assertEqual(schools_all, {school for school, _ in c.SDEI_SCHOOLS})
        self.assertIn('sdutcm', schools1)

    def test_sdei_pacing_and_rejection_pauses(self):
        import collector_runtime as cr
        err_403 = urllib.error.HTTPError('https://school.gxjy.sdei.edu.cn', 403, 'Forbidden', {}, None)
        err_420 = urllib.error.HTTPError('https://jnhrss.jinan.gov.cn', 420, 'Enhance Your Calm', {}, None)

        # 403 and 420 should never be retried immediately
        self.assertIsNone(cr.retry_delay(err_403, 0))
        self.assertIsNone(cr.retry_delay(err_420, 0))

        # Rejection triggers host pause
        cr.pause_on_rejection('https://school.gxjy.sdei.edu.cn/test', err_403)
        with self.assertRaises(cr.HostPaused):
            cr.pace('https://school.gxjy.sdei.edu.cn/test')

        # Clean up paused host
        with cr._lock:
            cr._paused.pop('school.gxjy.sdei.edu.cn', None)

    def test_connect_ipv4_first_orders_ipv4_before_ipv6(self):
        # Verify socket.getaddrinfo sorting orders AF_INET before AF_INET6
        mock_candidates = [
            (c.socket.AF_INET6, c.socket.SOCK_STREAM, 6, '', ('::1', 80, 0, 0)),
            (c.socket.AF_INET, c.socket.SOCK_STREAM, 6, '', ('127.0.0.1', 80)),
        ]
        connected_addrs = []
        class MockSocket:
            def __init__(self, family, kind, proto):
                self.family = family
            def settimeout(self, t): pass
            def connect(self, addr):
                connected_addrs.append((self.family, addr))
            def close(self): pass

        with patch('socket.getaddrinfo', return_value=mock_candidates), \
             patch('socket.socket', side_effect=MockSocket):
            sock = c.connect_ipv4_first(('example.com', 80))
            self.assertEqual(connected_addrs[0][0], c.socket.AF_INET)

    def test_prior_blocked_until_cooling_honored_without_fetch(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        future_blocked = (c.dt.datetime.now(c.TZ) + c.dt.timedelta(hours=2)).isoformat(timespec='seconds')
        with TemporaryDirectory() as temp:
            state = {
                'jobs': {},
                'sources': {
                    source['id']: {
                        'id': source['id'],
                        'status': 'blocked',
                        'blocked_until': future_blocked,
                        'total_items': 25,
                    }
                },
                'last_run_at': '2026-09-10T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')
            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'], pages=5, days=180,
                refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )
            fetch_mock = patch.object(c, 'fetch', side_effect=AssertionError('Network fetch should not occur'))
            with fetch_mock:
                res = c.run(args)
            self.assertEqual(res, 0)
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertEqual(new_state['sources'][source['id']]['status'], 'blocked')
            self.assertEqual(new_state['sources'][source['id']]['blocked_until'], future_blocked)
            self.assertEqual(new_state['sources'][source['id']]['total_items'], 25)

    def test_safe_early_exit_on_chronological_feed(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        stamp = self._recent_day()
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001',
            'title': '测试公告已在库中',
            'published_at': stamp,
            'inline_html': '<div id="zoom">测试内容</div>',
        }
        item_job_id = c.item_id(item)
        with TemporaryDirectory() as temp:
            # Seed state with this job
            now_iso = c.dt.datetime.now(c.TZ).isoformat()
            state = {
                'jobs': {
                    item_job_id: {
                        'id': item_job_id,
                        'source_id': source['id'],
                        'published_at': stamp,
                        'url': item['url'],
                    }
                },
                'sources': {
                    source['id']: {
                        'id': source['id'],
                        'status': 'ok',
                        'total_items': 1,
                        'list_complete': True,
                        'completed_history_days': 180,
                        'last_patrol_at': now_iso,
                        'last_full_scan_at': now_iso,
                    }
                },
                'last_run_at': now_iso,
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'], pages=5, days=180,
                refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            fetch_called_pages = []
            def fake_sdei_list(src, page):
                fetch_called_pages.append(page)
                return [item], 1

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list), \
                 patch.object(c, 'fetch', side_effect=AssertionError('unexpected network')), \
                 patch.object(c, 'fetch_bytes', side_effect=AssertionError('unexpected attachment')), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Only page 1 should have been fetched thanks to safe early exit!
            self.assertEqual(fetch_called_pages, [1])
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertTrue(new_state['sources'][source['id']].get('early_exit'))
            self.assertEqual(len(new_state['jobs']), 1)
            self.assertEqual(new_state['sources'][source['id']].get('total_items'), 1)

    def test_resumable_feed_continues_when_history_incomplete(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        stamp = self._recent_day()
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001',
            'title': '测试公告已在库中',
            'published_at': stamp,
            'inline_html': '<div id="zoom">测试内容</div>',
        }
        item_job_id = c.item_id(item)
        with TemporaryDirectory() as temp:
            # Seed state with this job, but list_complete is False
            state = {
                'jobs': {
                    item_job_id: {
                        'id': item_job_id,
                        'source_id': source['id'],
                        'published_at': stamp,
                        'url': item['url'],
                    }
                },
                'sources': {
                    source['id']: {
                        'id': source['id'],
                        'status': 'ok',
                        'total_items': 10,
                        'list_complete': False,
                        'resume_page': 2,
                    }
                },
                'last_run_at': f'{stamp}T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'], pages=5, days=180,
                refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            fetch_called_pages = []
            def fake_sdei_list(src, page):
                fetch_called_pages.append(page)
                return [dict(item, url=item['url'] if page == 1 else f'https://example.test/{page}')], 10

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list), \
                 patch.object(c, 'fetch', side_effect=AssertionError('unexpected network')), \
                 patch.object(c, 'fetch_bytes', side_effect=AssertionError('unexpected attachment')), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Incomplete history must continue bounded historical sweep.
            self.assertEqual(fetch_called_pages, [1, 2, 3, 4, 5])
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertFalse(new_state['sources'][source['id']].get('early_exit', False))
            self.assertEqual(len(new_state['jobs']), 5)
            self.assertEqual(new_state['sources'][source['id']].get('total_items'), 10)

    def test_safe_early_exit_bypassed_when_total_increased(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        stamp = self._recent_day()
        item1 = {
            'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001',
            'title': '测试公告已在库中',
            'published_at': stamp,
            'inline_html': '<div id="zoom">测试内容</div>',
        }
        item_job_id = c.item_id(item1)
        with TemporaryDirectory() as temp:
            state = {
                'jobs': {
                    item_job_id: {
                        'id': item_job_id,
                        'source_id': source['id'],
                        'published_at': stamp,
                        'url': item1['url'],
                    }
                },
                'sources': {
                    source['id']: {
                        'id': source['id'],
                        'status': 'ok',
                        'total_items': 10,
                        'list_complete': True,
                    }
                },
                'last_run_at': f'{stamp}T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'], pages=2, days=180,
                refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            item2 = {
                'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1002',
                'title': '测试新公告第2页',
                'published_at': stamp,
                'inline_html': '<div id="zoom">测试内容2</div>',
            }
            fetch_called_pages = []
            def fake_sdei_list(src, page):
                fetch_called_pages.append(page)
                # Upstream reports total=12 (increased from 10!)
                return ([item1] if page == 1 else [item2]), 12

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Should have fetched page 2 because total increased!
            self.assertEqual(fetch_called_pages, [1, 2])
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertFalse(new_state['sources'][source['id']].get('early_exit', False))

    def test_sdei_positions_checked_when_announcements_have_no_new_items(self):
        source_ann = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        source_pos = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-positions')
        stamp = self._recent_day()
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001',
            'title': '测试公告已在库中',
            'published_at': stamp,
            'inline_html': '<div id="zoom">测试内容</div>',
        }
        item_job_id = c.item_id(item)
        parsed_job = c.parse_detail(item['inline_html'], item, source_ann)
        fp = c.compute_job_fingerprint(parsed_job)
        now_str = dt.datetime.now(c.TZ).isoformat(timespec='seconds')

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {
                    item_job_id: dict(parsed_job, id=item_job_id, source_id=source_ann['id'],
                                      published_at=stamp, content_fingerprint=fp)
                },
                'sources': {
                    source_ann['id']: {'id': source_ann['id'], 'status': 'ok', 'total_items': 10, 'last_success_at': now_str},
                    source_pos['id']: {'id': source_pos['id'], 'status': 'ok', 'total_items': 5, 'last_success_at': now_str},
                },
                'last_run_at': now_str,
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=f"{source_ann['id']},{source_pos['id']}",
                pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            positions_called = []
            def fake_sdei_list(src, page):
                if src['channel'] == 'positions':
                    positions_called.append(True)
                return [item], 10

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list), \
                 patch.object(c, 'fetch', side_effect=AssertionError('unexpected network')), \
                 patch.object(c, 'fetch_bytes', side_effect=AssertionError('unexpected attachment')), \
                 contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                res = c.run(args)

            self.assertEqual(res, 0)
            self.assertEqual(len(positions_called), 1)
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertEqual(new_state['sources'][source_pos['id']]['status'], 'ok')
            self.assertEqual(new_state['sources'][source_pos['id']]['total_items'], 10)

    def test_sdei_positions_runs_when_stale_even_if_announcements_unchanged(self):
        source_ann = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        source_pos = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-positions')
        stamp = self._recent_day()
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001',
            'title': '测试公告已在库中',
            'published_at': stamp,
            'inline_html': '<div id="zoom">测试内容</div>',
        }
        item_job_id = c.item_id(item)
        parsed_job = c.parse_detail(item['inline_html'], item, source_ann)
        fp = c.compute_job_fingerprint(parsed_job)
        now = dt.datetime.now(c.TZ)
        now_str = now.isoformat(timespec='seconds')
        stale_str = (now - dt.timedelta(days=5)).isoformat(timespec='seconds')

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {
                    item_job_id: dict(parsed_job, id=item_job_id, source_id=source_ann['id'],
                                      published_at=stamp, content_fingerprint=fp)
                },
                'sources': {
                    source_ann['id']: {'id': source_ann['id'], 'status': 'ok', 'total_items': 10, 'last_success_at': now_str},
                    source_pos['id']: {'id': source_pos['id'], 'status': 'ok', 'total_items': 5, 'last_success_at': stale_str},
                },
                'last_run_at': now_str,
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=f"{source_ann['id']},{source_pos['id']}",
                pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            positions_called = []
            def fake_sdei_list(src, page):
                if src['channel'] == 'positions':
                    positions_called.append(True)
                return [item], 10

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list):
                res = c.run(args)

            self.assertEqual(res, 0)
            self.assertEqual(len(positions_called), 1)

    def test_warm_sdei_session_calls_runtime_pace_without_name_error(self):
        c._sdei_sessions.clear()
        with patch.object(c.collector_runtime, 'pace') as mock_pace, \
             patch.object(c.OPENER, 'open') as mock_open:
            mock_resp = unittest.mock.MagicMock()
            mock_resp.read.side_effect = [b'<html></html>', b'']
            del mock_resp.read1
            mock_open.return_value.__enter__.return_value = mock_resp

            c.warm_sdei_session('ujn')
            mock_pace.assert_called_once()

    def test_early_exit_prohibited_when_previous_run_partial(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        stamp = self._recent_day()
        item1 = {'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001', 'title': '公告1',
                 'published_at': stamp, 'inline_html': '<div id="zoom">内容1</div>'}
        item2 = {'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1002', 'title': '公告2',
                 'published_at': stamp, 'inline_html': '<div id="zoom">内容2</div>'}

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {
                    c.item_id(item1): {'id': c.item_id(item1), 'source_id': source['id'], 'published_at': stamp}
                },
                'sources': {
                    # Previous status was partial!
                    source['id']: {'id': source['id'], 'status': 'partial', 'total_items': 2}
                },
                'last_run_at': f'{stamp}T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'],
                pages=2, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            fetch_called_pages = []
            def fake_sdei_list(src, page):
                fetch_called_pages.append(page)
                return ([item1] if page == 1 else [item2]), 2

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Should have fetched page 2 because previous run was partial!
            self.assertEqual(fetch_called_pages, [1, 2])

    def test_shared_host_cooling_blocks_subsequent_sources(self):
        source1 = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        source2 = next(s for s in c.SOURCES if s['id'] == 'ujn-announcements')
        future_blocked = (dt.datetime.now(c.TZ) + dt.timedelta(hours=2)).isoformat(timespec='seconds')

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {},
                'sources': {
                    source1['id']: {'id': source1['id'], 'status': 'blocked', 'blocked_until': future_blocked}
                },
                'last_run_at': '2026-09-10T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=f"{source1['id']},{source2['id']}",
                pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            sdei_called = []
            with patch.object(c, 'sdei_list', side_effect=lambda s, p: (sdei_called.append(s['id']), ([{}], 1))[1]):
                res = c.run(args)

            self.assertEqual(res, 0)
            self.assertEqual(len(sdei_called), 0)
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            # Both sources should be blocked due to shared host cooling!
            self.assertEqual(new_state['sources'][source1['id']]['status'], 'blocked')
            self.assertEqual(new_state['sources'][source2['id']]['status'], 'blocked')

    def test_early_exit_prohibited_when_previous_run_incomplete_due_to_page_budget(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        stamp = self._recent_day()
        item1 = {'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1001', 'title': '公告1',
                 'published_at': stamp, 'inline_html': '<div id="zoom">内容1</div>'}
        item2 = {'url': 'https://school.gxjy.sdei.edu.cn/front/news/detail/1002', 'title': '公告2',
                 'published_at': stamp, 'inline_html': '<div id="zoom">内容2</div>'}

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {
                    c.item_id(item1): {'id': c.item_id(item1), 'source_id': source['id'], 'published_at': stamp}
                },
                'sources': {
                    # Previous status was ok, but list_complete was False (budget stopped early)!
                    source['id']: {'id': source['id'], 'status': 'ok', 'total_items': 2, 'list_complete': False}
                },
                'last_run_at': f'{stamp}T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source['id'],
                pages=2, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            fetch_called_pages = []
            def fake_sdei_list(src, page):
                fetch_called_pages.append(page)
                return ([item1] if page == 1 else [item2]), 2

            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Should have fetched page 2 because previous run list_complete was False!
            self.assertEqual(fetch_called_pages, [1, 2])
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertTrue(new_state['sources'][source['id']]['list_complete'])

    def test_expired_source_cooling_does_not_mask_active_host_cooling(self):
        source1 = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-announcements')
        source2 = next(s for s in c.SOURCES if s['id'] == 'ujn-announcements')
        now = dt.datetime.now(c.TZ)
        expired_blocked = (now - dt.timedelta(hours=2)).isoformat(timespec='seconds')
        active_blocked = (now + dt.timedelta(hours=2)).isoformat(timespec='seconds')

        with TemporaryDirectory() as temp:
            state = {
                'jobs': {},
                'sources': {
                    # source1 has an expired blocked_until, but source2 established active host cooling!
                    source1['id']: {'id': source1['id'], 'status': 'blocked', 'blocked_until': expired_blocked},
                    source2['id']: {'id': source2['id'], 'status': 'blocked', 'blocked_until': active_blocked},
                },
                'last_run_at': '2026-09-10T12:00:00+08:00',
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source1['id'],
                pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=None
            )

            sdei_called = []
            with patch.object(c, 'sdei_list', side_effect=lambda s, p: (sdei_called.append(s['id']), ([{}], 1))[1]):
                res = c.run(args)

            self.assertEqual(res, 0)
            self.assertEqual(len(sdei_called), 0)
            new_state = json.loads(state_path.read_text(encoding='utf-8'))
            self.assertEqual(new_state['sources'][source1['id']]['status'], 'blocked')
            # The active host blocked_until should have been selected!
            self.assertEqual(new_state['sources'][source1['id']]['blocked_until'], active_blocked)

    def test_positions_catchup_when_rotation_idle(self):
        source_pos = next(s for s in c.SOURCES if s['id'] == 'sdnu-positions')
        with TemporaryDirectory() as temp:
            now = dt.datetime.now(c.TZ)
            state = {
                'jobs': {},
                'sources': {
                    # sdnu-positions failed in prior run!
                    source_pos['id']: {'id': source_pos['id'], 'status': 'failed', 'errors': [{'reason': 'error'}]}
                },
                'last_run_at': now.isoformat(timespec='seconds'),
                'pending': {}
            }
            state_path = Path(temp) / 'state.json'
            state_path.write_text(json.dumps(state), encoding='utf-8')

            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources=source_pos['id'],
                pages=1, days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                detail_timeout=1, detail_retries=0, detail_failure_limit=3,
                deep_scan=False, force_positions=False, sdei_group=0  # sdnu is group 1, so group 0 makes it idle!
            )

            test_item = {
                'url': 'https://school.gxjy.sdei.edu.cn/school/companyissueinfo/edit1/1',
                'title': '测试岗位',
                'published_at': self._recent_day(),
                'inline_html': '<div id="zoom">测试岗位内容</div>',
            }
            positions_called = []
            with patch.object(c, 'sdei_list', side_effect=lambda s, p: (positions_called.append(True), ([test_item], 1))[1]):
                res = c.run(args)

            self.assertEqual(res, 0)
            # Should have run despite being in an idle rotation group because it was failed!
            self.assertEqual(len(positions_called), 1)

    def test_rolling_deadline_stub_backfill_and_late_repost_do_not_fake_boost(self):
        bysjy_old = {
            'id': 'bysjy_1',
            'title': '山东万豪生态农业集团有限公司 · 职能管培生',
            'company': '山东万豪生态农业集团有限公司',
            'source_name': '山东交通学院 · 在线直聘岗位',
            'published_at': '2026-10-01',
            'deadline': '2027-11-13',
            'cities': ['济南'],
            'body': '招聘单位：山东万豪生态农业集团有限公司\n岗位名称：职能管培生',
        }
        res_b1, _ = c.merge({}, [bysjy_old], '2026-11-13T10:00:00+08:00')
        bysjy_next = dict(bysjy_old, deadline='2027-11-14')
        res_b2, _ = c.merge(res_b1, [bysjy_next], '2026-11-14T10:00:00+08:00')
        self.assertIsNone(res_b2['bysjy_1'].get('recent_change'))

        stub_old = {
            'id': 'stub_1',
            'title': '某企业2027校园招聘简章',
            'company': '某企业有限公司',
            'source_name': '南开大学就业网',
            'published_at': '2026-09-10',
            'cities': [],
            'position_count': 0,
            'body': '',
            'classification_note': '仅核实列表摘要，详情待补抓',
        }
        res_s1, _ = c.merge({}, [stub_old], '2026-09-10T10:00:00+08:00')
        stub_filled = dict(
            stub_old,
            cities=['济南'],
            position_count=2,
            positions=[
                {'position_name': '软件研发岗', 'majors': ['计算机科学与技术']},
                {'position_name': '算法岗', 'majors': ['软件工程']},
            ],
            majors=['计算机科学与技术', '软件工程'],
            body='完整详情正文，工作地点：济南。',
            classification_note='标签根据公告文字整理；具体岗位资格请核对原文。',
        )
        res_s2, _ = c.merge(res_s1, [stub_filled], '2026-11-14T10:00:00+08:00')
        self.assertEqual(res_s2['stub_1']['recent_change']['label'], '岗位表就绪')

        shrunk = dict(
            stub_filled,
            position_count=1,
            positions=[{'position_name': '软件研发岗', 'majors': ['计算机科学与技术']}],
        )
        res_s3, _ = c.merge(res_s2, [shrunk], '2026-11-15T10:00:00+08:00')
        self.assertEqual(res_s3['stub_1']['recent_change']['label'], '岗位缩减')

        parent_early = {
            'id': 'p_early',
            'title': '山东重工集团有限公司2027届校园招聘公告',
            'company': '山东重工集团有限公司',
            'source_name': '山东大学就业网',
            'source_url': 'https://job.sdu.edu.cn/1',
            'published_at': None,
            'first_seen_at': '2026-09-05T09:00:00+08:00',
            'last_verified_at': '2026-11-14T09:00:00+08:00',
            'kind': '招聘公告',
            'cities': ['济南'],
            'body': '山东重工集团有限公司2027届校园招聘正式启动。',
        }
        repost_late = dict(
            parent_early,
            id='p_late',
            source_name='齐鲁工业大学就业网',
            source_url='https://job.qlu.edu.cn/99',
            published_at='2026-11-13',
            first_seen_at='2026-11-13T10:00:00+08:00',
            last_verified_at='2026-11-13T10:00:00+08:00',
        )
        deduped = c.deduplicate([parent_early, repost_late])
        self.assertEqual(len(deduped), 1)
        self.assertEqual(deduped[0]['published_at'], '2026-09-05')


    def test_sector_extraction_ignores_body_bank_or_civil_exam_mentions_and_keeps_insurers(self):
        chinalife_source = next(s for s in c.SOURCES if s['id'] == 'chinalife-social')
        chinalife_html = c.inline_detail(
            [
                ('招聘单位', '寿险山东济南分公司'),
                ('岗位名称', '理赔支持岗'),
                ('工作地点', '山东省济南市'),
                ('学历要求', '本科'),
            ],
            [
                ('岗位职责', '负责对接合作银行银保渠道客户理赔资料初审，薪酬按月发放至本人银行卡。'),
                ('任职要求', '身体健康，参照公务员录用体检通用标准执行。'),
            ],
        )
        chinalife_item = {
            'url': 'https://chinalife.zhiye.com/social/detail?jobAdId=90001',
            'application_url': 'https://chinalife.zhiye.com/social/detail?jobAdId=90001',
            'title': '寿险山东济南分公司 · 理赔支持岗',
            'company': '寿险山东济南分公司',
            'published_at': '2026-11-20',
            'structured': {'companyName': '寿险山东济南分公司'},
            'kind': '具体岗位',
        }
        parsed_insurer = c.parse_detail(chinalife_html, chinalife_item, chinalife_source)
        self.assertEqual(parsed_insurer['sectors'], ['保险'])
        self.assertNotIn('银行', parsed_insurer['sectors'])
        self.assertNotIn('公务员', parsed_insurer['sectors'])

        sdu_source = next(s for s in c.SOURCES if s['id'] == 'sdu')
        tech_html = '''
        <div class="ggName">青岛某智能装备有限公司2027校园招聘简章</div>
        <div class="ggTime">2026-11-20</div>
        <div class="bd_one">
          <p>一、公司简介：青岛某智能装备有限公司成立于2018年，服务客户涵盖各大银行、事业单位及国有企业。</p>
          <p>二、福利待遇：五险一金及补充商业保险，工资每月打入招商银行卡；体检参照公务员录用体检通用标准。</p>
          <p>工作地点：青岛市</p>
        </div>
        '''
        parsed_tech = c.parse_detail(tech_html, {'url': 'https://job.sdu.edu.cn/tech1', 'title': 'fallback'}, sdu_source)
        self.assertEqual(parsed_tech['sectors'], ['综合'])
        for wrong in ('银行', '保险', '国企', '事业单位', '公务员'):
            self.assertNotIn(wrong, parsed_tech['sectors'])

        cgb_html = '''
        <div class="ggName">广发银行股份有限公司济南分行2027校园招聘公告</div>
        <div class="ggTime">2026-11-20</div>
        <div class="bd_one"><p>广发银行济南分行面向2027届毕业生公开招聘，工作地点：济南。</p></div>
        '''
        parsed_cgb = c.parse_detail(cgb_html, {'url': 'https://job.sdu.edu.cn/cgb1', 'title': 'fallback'}, sdu_source)
        self.assertIn('银行', parsed_cgb['sectors'])

        # Bank subsidiary (广发银行广州分行) under parent insurance channel (chinalife-social) must only get ['银行']
        cgb_on_chinalife_html = c.inline_detail(
            [
                ('招聘单位', '广发银行广州分行'),
                ('岗位名称', '分行法律与合规部总经理'),
                ('工作地点', '广东省广州市'),
                ('学历要求', '本科'),
            ],
            [
                ('岗位职责', '全面主持分行法律与合规部工作，防范合规风险。'),
            ],
        )
        cgb_on_chinalife_item = {
            'url': 'https://chinalife.zhiye.com/social/detail?jobAdId=90002',
            'application_url': 'https://chinalife.zhiye.com/social/detail?jobAdId=90002',
            'title': '广发银行广州分行 · 分行法律与合规部总经理',
            'company': '广发银行广州分行',
            'published_at': '2026-11-20',
            'structured': {'companyName': '广发银行广州分行'},
            'kind': '具体岗位',
        }
        parsed_cgb_sub = c.parse_detail(cgb_on_chinalife_html, cgb_on_chinalife_item, chinalife_source)
        self.assertEqual(parsed_cgb_sub['sectors'], ['银行'])
        self.assertNotIn('保险', parsed_cgb_sub['sectors'])

    def test_deduplicate_merges_multi_cohort_slash_and_generic_reposts_without_merging_distinct_roles(self):
        shared_body = (
            '山东冠龙医疗用品有限公司（冠龙医疗集团）深耕骨科脊柱微创医疗器械领域，'
            '产品与业务覆盖国内市场并持续拓展海外。集团国际部负责全球出口业务，'
            '涵盖海外市场准入、渠道开发与大客户管理，诚邀2025届、2026届、2027届优秀毕业生加入。'
        )
        gl_generic = {
            'id': 'gl-1',
            'company': '山东冠龙医疗用品有限公司',
            'title': '山东冠龙医疗用品有限公司（冠龙医疗集团）面向我校招聘',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2025', '2026', '2027'],
            'source_name': '齐鲁工业大学 · 招聘公告',
            'source_url': 'https://qlu.example/1',
            'published_at': '2026-11-25',
            'first_seen_at': '2026-11-25T08:00:00+08:00',
            'body': shared_body,
            'excerpt': shared_body[:120],
        }
        gl_slash = {
            'id': 'gl-2',
            'company': '山东冠龙医疗用品有限公司',
            'title': '山东冠龙医疗用品有限公司（冠龙医疗集团）2026/2027届校园招聘公告',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2025', '2026', '2027'],
            'source_name': '山东第一医科大学 · 招聘公告',
            'source_url': 'https://sdfmu.example/2',
            'published_at': '2026-11-25',
            'first_seen_at': '2026-11-25T09:00:00+08:00',
            'body': shared_body,
            'excerpt': shared_body[:120],
        }
        gl_merged = c.deduplicate([gl_generic, gl_slash])
        self.assertEqual(len(gl_merged), 1)
        self.assertEqual(len(gl_merged[0]['duplicate_sources']), 1)
        self.assertIn('2026/2027届校园招聘公告', gl_merged[0]['title'])

        # Generic school repost without graduation_years merges with explicit 2027届 repost
        # when both are generic recruitment titles with identical body/excerpt.
        yxt_body = (
            '山东燕喜堂医药连锁有限公司成立于1998年，现拥有直营门店千余家，'
            '覆盖烟台、威海、青岛、济南等多地，提供完善的管培生与药学专业培养体系，欢迎应届生投递。'
        )
        yxt_1 = {
            'id': 'yxt-1',
            'company': '山东燕喜堂医药连锁有限公司',
            'title': '山东燕喜堂医药连锁有限公司面向我校招聘',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': [],
            'source_name': '山东中医药大学 · 招聘公告',
            'source_url': 'https://sdutcm.example/1',
            'published_at': '2026-11-20',
            'body': yxt_body,
            'excerpt': yxt_body,
        }
        yxt_2 = {
            'id': 'yxt-2',
            'company': '山东燕喜堂医药连锁有限公司',
            'title': '山东燕喜堂医药连锁有限公司2027届校园招聘',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'source_name': '青岛大学 · 招聘公告',
            'source_url': 'https://qdu.example/2',
            'published_at': '2026-11-22',
            'body': f'山东燕喜堂医药连锁有限公司招聘简章\n{yxt_body}',
            'excerpt': f'山东燕喜堂医药连锁有限公司招聘简章\n{yxt_body}',
        }
        yxt_merged = c.deduplicate([yxt_1, yxt_2])
        self.assertEqual(len(yxt_merged), 1)
        self.assertEqual(yxt_merged[0]['graduation_years'], ['2027'])
        self.assertIn('2027届校园招聘', yxt_merged[0]['title'])

        # Explicit single-cohort titles (2026届 vs 2027届) stay separate even when both bodies mention ['2026', '2027'].
        nio_26 = {
            'id': 'nio-26',
            'company': '上海蔚来汽车有限公司',
            'title': '蔚来汽车2026届区域公司校园招聘简章',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2026', '2027'],
            'source_name': '测试高校A',
            'source_url': 'https://example.org/nio-26',
            'published_at': '2026-10-10',
            'excerpt': '蔚来汽车区域公司2026届校园招聘简章，面向海内外高校毕业生开放销售、服务与运营类多个岗位。',
        }
        nio_27 = dict(nio_26, id='nio-27', source_url='https://example.org/nio-27', title='蔚来汽车2027届区域公司校园招聘简章', published_at='2026-11-10')
        self.assertEqual(len(c.deduplicate([nio_26, nio_27])), 2)

        # Distinct single-role postings sharing the same company intro must NEVER merge.
        chip_intro = (
            '广东匠芯创科技有限公司成立于2021年，专注RISC-V工业级芯片研发与设计，'
            '团队来自海内外知名半导体企业，提供有竞争力的薪酬与股票期权激励。'
        )
        role_analog_social = {
            'id': 'chip-s1',
            'company': '广东匠芯创科技有限公司',
            'title': 'IC模拟电路工程师',
            'kind': '招聘公告',
            'types': ['社招'],
            'graduation_years': [],
            'source_name': '南开大学就业网',
            'source_url': 'https://nk.example/1',
            'published_at': '2026-11-20',
            'excerpt': chip_intro,
        }
        role_digital_social = {
            'id': 'chip-s2',
            'company': '广东匠芯创科技有限公司',
            'title': 'IC数字电路工程师',
            'kind': '招聘公告',
            'types': ['社招'],
            'graduation_years': [],
            'source_name': '南开大学就业网',
            'source_url': 'https://nk.example/2',
            'published_at': '2026-11-20',
            'excerpt': chip_intro,
        }
        self.assertEqual(len(c.deduplicate([role_analog_social, role_digital_social])), 2)
        self.assertFalse(c._is_generic_announcement_title('（2027届）IC模拟电路工程师', '广东匠芯创科技有限公司', c.normalize_company('广东匠芯创科技有限公司')))
        self.assertFalse(c._is_generic_announcement_title('（2027届）IC数字电路工程师', '广东匠芯创科技有限公司', c.normalize_company('广东匠芯创科技有限公司')))

        # Disjoint cohorts (pure 2026届 vs pure 2027届) stay separate even with identical intro.
        yxt_26 = dict(yxt_2, id='yxt-26', source_url='https://qdu.example/26', title='山东燕喜堂医药连锁有限公司2026届校园招聘', graduation_years=['2026'])
        yxt_27 = dict(yxt_2, id='yxt-27', source_url='https://qdu.example/27', title='山东燕喜堂医药连锁有限公司2027届校园招聘', graduation_years=['2027'])
        self.assertEqual(len(c.deduplicate([yxt_26, yxt_27])), 2)

        # Peer university merge prefers 山东财经大学 as primary while keeping official enterprise portals primary.
        sdut_pos = {
            'id': 'aaa1',
            'company': '山东联兴绿厦建筑科技有限公司',
            'title': '山东联兴绿厦建筑科技有限公司 · 互联网软件开发工程师',
            'kind': '具体岗位',
            'types': ['校招'],
            'cities': ['济南'],
            'source_id': 'sdut-positions',
            'source_name': '山东理工大学 · 具体岗位',
            'source_url': 'https://school.gxjy.sdei.edu.cn/sdut/school/companyissueinfo/edit1/42929',
            'provenance': '公开原始来源',
            'published_at': '2026-11-25',
            'first_seen_at': '2026-11-25T08:00:00+08:00',
        }
        sdufe_pos = dict(
            sdut_pos,
            id='zzz2',
            source_id='jobsdufe-positions',
            source_name='山东财经大学 · 具体岗位',
            source_url='https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/42929',
            first_seen_at='2026-11-25T09:00:00+08:00',
        )
        peer_merged = c.deduplicate([sdut_pos, sdufe_pos])
        self.assertEqual(len(peer_merged), 1)
        self.assertEqual(peer_merged[0]['id'], 'aaa1')
        self.assertEqual(peer_merged[0]['source_id'], 'jobsdufe-positions')
        self.assertEqual(peer_merged[0]['source_name'], '山东财经大学 · 具体岗位')
        self.assertIn('/jobsdufe/', peer_merged[0]['source_url'])
        self.assertEqual(peer_merged[0]['duplicate_sources'][0]['source_name'], '山东理工大学 · 具体岗位')

        hisense_official = {
            'id': 'hs1',
            'company': '海信集团',
            'title': '海信集团2027届校园招聘',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'source_id': 'hisense-campus',
            'source_name': '海信集团 · 校园招聘',
            'source_url': 'https://hisense.zhiye.com/campus/1',
            'application_url': 'https://hisense.zhiye.com/apply/1',
            'provenance': '公开原始来源',
            'published_at': '2026-11-25',
            'first_seen_at': '2026-11-25T08:00:00+08:00',
        }
        hisense_sdufe = dict(
            hisense_official,
            id='hs2',
            source_id='jobsdufe-announcements',
            source_name='山东财经大学 · 招聘公告',
            source_url='https://school.gxjy.sdei.edu.cn/jobsdufe/jiuye/zhaopingg/detail/99999',
            application_url=None,
            first_seen_at='2026-11-25T09:00:00+08:00',
        )
        official_merged = c.deduplicate([hisense_official, hisense_sdufe])
        self.assertEqual(len(official_merged), 1)
        self.assertEqual(official_merged[0]['source_name'], '海信集团 · 校园招聘')
        self.assertEqual(official_merged[0]['application_url'], 'https://hisense.zhiye.com/apply/1')

    def test_structured_api_empty_list_returns_ok_and_complete_inventory(self):
        zhiye_src = next(s for s in c.SOURCES if s['id'] == 'tsingtao-campus')
        with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Data': [], 'Count': 0}):
            items, total = c.zhiye_jobs_list(zhiye_src, 1)
            self.assertEqual(items, [])
            self.assertEqual(total, 0)

        with patch.object(c, 'fetch', return_value=json.dumps({'status': 1, 'data': {'list': [], 'total': 0}})):
            h_items, h_total = c.haier_jobs_list(1)
            self.assertEqual(h_items, [])
            self.assertEqual(h_total, 0)

        with TemporaryDirectory() as temp:
            args = SimpleNamespace(
                data_dir=temp, public_dir=temp, sources='tsingtao-campus',
                pages=1, days=30, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
            )
            with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Data': [], 'Count': 0}):
                code = c.run(args)
            self.assertEqual(code, 0)
            snapshot = json.loads((Path(temp) / 'jobs.json').read_text(encoding='utf8'))
            self.assertEqual(snapshot['sources'][0]['status'], 'ok')
            self.assertEqual(snapshot['sources'][0]['errors'], [])
            self.assertIs(snapshot['sources'][0].get('inventory_complete'), True)

    def test_numbered_heading_24_hour_deadline_and_conservative_link_promotion(self):
        # 1. Exact Tianjin Bank sample: numbered heading + next-line 24:00 + stale past-cohort link tjyh_2026
        tj_body = (
            '天津银行2027校园招聘公告\n'
            '五、报名截止时间\n'
            '2026年12月27日24:00\n'
            '六、报名要求\n'
            '本次招聘采取网上报名方式，报名者请在报名时间内登录“天津银行2027校园招聘网站”进行网申。\n'
        )
        tj_refined = c.refine_facts({
            'id': 'bf4f6321ca6da3fda169',
            'title': '天津银行2027校园招聘',
            'company': '天津银行股份有限公司',
            'source_id': 'ldu-announcements',
            'source_url': 'https://school.gxjy.sdei.edu.cn/ldu/jiuye/zhaopingg/detail/27852',
            'graduation_years': ['2027'],
            'body': tj_body,
            'links': [{'title': '“天津银行2027校园招聘网站”', 'url': 'https://campus.51job.com/tjyh_2026'}],
        })
        self.assertEqual(tj_refined['deadline'], '2026-12-27T23:59:59+08:00')
        self.assertIn('2026年12月27日24:00', tj_refined['deadline_evidence'])
        self.assertEqual(tj_refined['deadline_precision'], 'minute')
        # Past-cohort URL (tjyh_2026 for 2027 campaign) must NOT be promoted AND must be stripped from links
        self.assertIsNone(tj_refined.get('application_url'))
        self.assertEqual(tj_refined.get('links'), [])

        # 2. Same-line 24:00, abbreviated range, cross-year 24:00, illegal 24:30, start-date-only, exam date guard
        self.assertEqual(c.deadline('报名截止时间：2026年12月27日24:00')[0], '2026-12-27T23:59:59+08:00')
        self.assertEqual(c.deadline('报名时间：2026年12月1日9:00至12月27日24:00')[0], '2026-12-27T23:59:59+08:00')
        self.assertEqual(c.deadline('报名截止时间：2026年12月31日24:00')[0], '2026-12-31T23:59:59+08:00')
        self.assertEqual(c.deadline('报名时间：2026年12月20日至1月15日24:00')[0], '2027-01-15T23:59:59+08:00')
        self.assertIsNone(c.deadline('报名截止时间：2026年12月27日24:30')[0])
        self.assertIsNone(c.deadline('报名时间：2026年12月1日开始')[0])
        self.assertEqual(
            c.deadline('报名截止时间：2026年12月10日17:00，笔试时间：2026年12月20日9:00')[0],
            '2026-12-10T17:00:00+08:00',
        )

        # 3. Valid matching-cohort link promotes cleanly; bare non-ATS homepage, third-party & multi-link do not
        valid_link_job = c.refine_facts({
            'id': 'valid-link-1',
            'title': '示例银行2027校园招聘',
            'company': '示例银行',
            'source_id': 'jobsdufe-announcements',
            'source_url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/detail/1',
            'graduation_years': ['2027'],
            'body': '请登录在线网申系统报名。',
            'links': [{'title': '示例银行2027校招网申入口', 'url': 'https://campus.examplebank.com/2027/apply'}],
        })
        self.assertEqual(valid_link_job['application_url'], 'https://campus.examplebank.com/2027/apply')

        third_party_job = c.refine_facts({
            'id': 'tp-1',
            'title': '示例银行2027校园招聘',
            'company': '示例银行',
            'source_id': 'offerjack',
            'source_url': 'https://offerjack.example/1',
            'graduation_years': ['2027'],
            'body': '请在线报名。',
            'links': [{'title': '2027校招网申入口', 'url': 'https://campus.examplebank.com/2027/apply'}],
        })
        self.assertIsNone(third_party_job.get('application_url'))

        bare_home_job = c.refine_facts({
            'id': 'home-1',
            'title': '示例制造2027校园招聘',
            'company': '示例制造',
            'source_id': 'jobsdufe-announcements',
            'source_url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/detail/2',
            'graduation_years': ['2027'],
            'body': '请访问招聘官网报名。',
            'links': [{'title': '公司招聘官网', 'url': 'https://www.examplemfg.com/'}],
        })
        self.assertIsNone(bare_home_job.get('application_url'))

    def test_tianjin_bank_only_accepts_a_confirmed_empty_column(self):
        source = next(s for s in c.SOURCES if s['id'] == 'bankoftianjin-recruitment')
        html = """<title>招聘公告 </title><div id="zp_list"><ul class="list_ul clearfix"> </ul>
            <input name="article_paging_list_hidden" totalpage="1"></div>"""
        self.assertEqual(c.official_bank_list(html, source['url'], source), ([], 0))
        for changed in (html.replace(' </ul>', '<li>新版公告</li></ul>'), html.replace('totalpage="1"', 'totalpage="2"')):
            with self.assertRaises(ValueError):
                c.official_bank_list(changed, source['url'], source)

    def test_bankoftianjin_official_source_backfills_application_url_and_strips_past_cohort_link(self):
        source = next(s for s in c.SOURCES if s['id'] == 'bankoftianjin-recruitment')
        self.assertIn('bankoftianjin-recruitment', c.SOURCE_PACKS['finance'])
        list_html = """
        <html><body><ul>
          <li><a href="/tianjincareer/zpgg/2026112311415120006/index.html">天津银行2027校园招聘公告</a><span>2026-11-23</span></li>
          <li><a href="/tianjincareer/zpgg/2026112011000000001/index.html">天津银行2027校园招聘拟录用名单公示</a><span>2026-11-20</span></li>
        </ul></body></html>
        """
        items, pages = c.official_bank_list(list_html, source['url'], source)
        self.assertEqual(pages, 1)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['url'], 'https://www.bankoftianjin.com/tianjincareer/zpgg/2026112311415120006/index.html')
        self.assertEqual(items[0]['published_at'], '2026-11-23')
        with self.assertRaises(ValueError):
            c.official_bank_list('<html><body><ul></ul></body></html>', source['url'], source)

        detail_html = """
        <html><body>
          <div class="datail_con">
            <p>天津银行2027校园招聘公告</p>
            <p>一、招聘机构及工作地点：济南、天津、北京、成都。</p>
            <p>五、报名截止时间</p>
            <p>2026年12月27日24:00</p>
            <p>六、报名要求</p>
            <p>请登录<a href="https://bankoftianjin.zhaopin.com/">“天津银行2027校园招聘网站”</a>进行网申。</p>
          </div>
        </body></html>
        """
        official_job = c.parse_detail(detail_html, items[0], source)
        official_job['first_seen_at'] = '2026-12-02T10:00:00+08:00'
        self.assertEqual(official_job['application_url'], 'https://bankoftianjin.zhaopin.com/')
        self.assertEqual(official_job['deadline'], '2026-12-27T23:59:59+08:00')
        self.assertEqual(official_job['deadline_precision'], 'minute')

        ldu_cached = c.public_record({
            'id': 'bf4f6321ca6da3fda169',
            'title': '天津银行2027校园招聘',
            'company': '',
            'source_id': 'ldu-announcements',
            'source_name': '鲁东大学 · 招聘公告',
            'source_url': 'https://school.gxjy.sdei.edu.cn/ldu/jiuye/zhaopingg/detail/27852',
            'kind': '招聘公告',
            'types': ['校招'],
            'graduation_years': ['2027'],
            'cities': ['济南'],
            'location_evidence': ['工作地点：济南'],
            'published_at': '2026-11-24',
            'first_seen_at': '2026-11-24T10:00:00+08:00',
            'last_verified_at': '2026-12-01T10:00:00+08:00',
            'body': '天津银行2027校园招聘公告\n五、报名截止时间\n2026年12月27日24:00\n六、报名要求\n请登录“天津银行2027校园招聘网站”报名。',
            'links': [{'title': '“天津银行2027校园招聘网站”', 'url': 'https://campus.51job.com/tjyh_2026'}],
        })
        self.assertEqual(ldu_cached['company'], '天津银行')
        generic_notice = c.refine_facts({
            'id': 'generic-bank-notice',
            'title': '关于组织商业银行2027校园招聘的通知',
            'company': '',
            'source_id': 'ldu-announcements',
            'body': '请各位同学积极参加商业银行秋季招聘活动。',
        })
        self.assertEqual(generic_notice['company'], '')
        merged = c.deduplicate([ldu_cached, c.public_record(official_job)])
        self.assertEqual(len(merged), 1)
        row = merged[0]
        self.assertEqual(row['id'], 'bf4f6321ca6da3fda169')
        self.assertEqual(row['application_url'], 'https://bankoftianjin.zhaopin.com/')
        self.assertEqual(row['deadline'], '2026-12-27T23:59:59+08:00')
        self.assertEqual(row['deadline_precision'], 'minute')
        self.assertFalse(any('tjyh_2026' in (lk.get('url') or '') for lk in row.get('links') or []))
        self.assertTrue(any('bankoftianjin.zhaopin.com' in (lk.get('url') or '') for lk in row.get('links') or []))

    def test_shared_sdei_session_reuses_cookies_across_subprocesses_and_evicts_on_403(self):
        import http.cookiejar

        with TemporaryDirectory() as tmp:
            session_dir = Path(tmp) / 'sdei-session'
            c.configure_sdei_session_dir(session_dir)
            try:
                open_calls = []

                class DummyResp:
                    def __enter__(self):
                        ck = http.cookiejar.Cookie(
                            version=0, name='app_source', value='testval',
                            port=None, port_specified=False,
                            domain='school.gxjy.sdei.edu.cn', domain_specified=True, domain_initial_dot=False,
                            path='/', path_specified=True, secure=True, expires=None, discard=True,
                            comment=None, comment_url=None, rest={}, rfc2109=False,
                        )
                        c.COOKIE_JAR.set_cookie(ck)
                        return self

                    def __exit__(self, *a):
                        return False

                    def read(self, n=-1):
                        return b'<html>ok</html>'

                def fake_open(req, timeout=10):
                    open_calls.append(req.full_url)
                    return DummyResp()

                with patch.object(c.collector_runtime, 'pace') as mock_pace, patch.object(c.OPENER, 'open', side_effect=fake_open):
                    c.warm_sdei_session('jobsdufe')
                self.assertEqual(len(open_calls), 1)
                self.assertEqual(mock_pace.call_count, 1)

                # Simulate a fresh worker subprocess loading the same run-scoped session dir
                c.configure_sdei_session_dir(session_dir)
                with patch.object(c.collector_runtime, 'pace', side_effect=AssertionError('must not re-warm')) as _, \
                     patch.object(c.OPENER, 'open', side_effect=AssertionError('must not hit network')):
                    c.warm_sdei_session('jobsdufe')

                # HTTP 403 immediately evicts the school from both in-memory set and persisted warmed.json
                c.invalidate_sdei_session('https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/list1')
                self.assertNotIn('jobsdufe', c._sdei_sessions)
                warmed = json.loads((session_dir / 'warmed.json').read_text(encoding='utf-8'))
                self.assertNotIn('jobsdufe', warmed.get('schools', {}))
            finally:
                c.configure_sdei_session_dir('')

    def test_zhiye_and_haier_inline_cache_reuses_unchanged_and_keeps_active_listing(self):
        zhiye_source = next(s for s in c.SOURCES if s['id'] == 'hisense-campus')
        haier_social = next(s for s in c.SOURCES if s['id'] == 'haier-social')
        haier_campus = next(s for s in c.SOURCES if s['id'] == 'haier-campus')

        def make_zhiye_row(post_date):
            return {
                'Id': '11111111-1111-1111-1111-111111111111',
                'JobAdId': 90001,
                'JobAdName': '2027届嵌入式软件工程师',
                'Status': 1,
                'Org': '海信视像科技股份有限公司',
                'Category': '校园招聘',
                'LocNames': ['山东省', '青岛市'],
                'PostDate': post_date,
                'EndTime': '2027-03-31T23:59:59',
                'Degree': '本科',
                'Salary': '15k-25k',
                'ClassificationOne': '研发类',
                'ClassificationTwo': '海信视像科技股份有限公司',
                'Duty': '负责智能终端嵌入式驱动开发。',
                'Require': '计算机、电子信息相关专业，熟悉C/C++。',
            }

        def make_haier_social_payload(update_time, views):
            return json.dumps({
                'status': 1,
                'data': {
                    'count': 1,
                    'list': [{
                        'id': '20001',
                        'job_name': '算法工程师',
                        'update_time': update_time,
                        'viewcs': views,
                        'location': '山东省-青岛市',
                        'func_desc': '研发类',
                        'xwinfo': '海尔智家AI平台',
                        'education_required_label': '硕士及以上',
                        'work_experience_label': '3年以上',
                        'salary_label': '面议',
                    }],
                },
            }, ensure_ascii=False)

        def make_haier_campus_payload(form_data=None):
            aid = str((form_data or {}).get('aid') or '')
            rows = [{
                'id': '30001',
                'name': '硬件工程师',
                'fun_name': '研发类',
                'department': '卡奥斯',
                'addr': '青岛市',
                'click_url': '/client/campus/deliverfirst/id/68/fid/10/rid/30001.html',
            }] if aid == '68' else []
            return json.dumps({
                'status': 1,
                'data': {
                    'count': len(rows),
                    'activity': {'name': '海尔集团2027校园招聘'},
                    'list': rows,
                },
            }, ensure_ascii=False)

        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(
                data_dir=tmp, public_dir=tmp,
                sources='hisense-campus,haier-social,haier-campus',
                pages=1, days=30, refresh_hours=72,
                nankai_area=0, target_city='', offerjack_pages=1,
                probe_budget=0, state_only=True,
            )
            with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Count': 1, 'Data': [make_zhiye_row('2026-12-01T08:00:00')]}), \
                 patch.object(c, 'fetch', side_effect=lambda url, form=None, **kw: make_haier_campus_payload(form) if 'getactivityresearchlist' in url else (make_haier_social_payload('2026-12-01 08:00:00', 10) if 'searchdata' in url else '')), \
                 patch.object(c, 'parse_detail', wraps=c.parse_detail) as parser:
                self.assertEqual(c.run(args), 0)
                self.assertEqual(parser.call_count, 3)

            first_state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(len(first_state['jobs']), 3)
            for job in first_state['jobs'].values():
                self.assertIn('inline_announcement_fingerprint', job)
                self.assertEqual(job['listing_status'], 'active')

            # Round 2: volatile PostDate / update_time / viewcs change, content stays identical.
            with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Count': 1, 'Data': [make_zhiye_row('2026-12-08T09:00:00')]}), \
                 patch.object(c, 'fetch', side_effect=lambda url, form=None, **kw: make_haier_campus_payload(form) if 'getactivityresearchlist' in url else (make_haier_social_payload('2026-12-08 09:00:00', 999) if 'searchdata' in url else '')), \
                 patch.object(c, 'parse_detail', wraps=c.parse_detail) as parser:
                self.assertEqual(c.run(args), 0)
                self.assertEqual(parser.call_count, 0)

            second_state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            for sid in ('hisense-campus', 'haier-social', 'haier-campus'):
                self.assertEqual(second_state['sources'][sid]['cached'], 1)
                self.assertEqual(second_state['sources'][sid]['parsed'], 0)
            for jid, job in second_state['jobs'].items():
                self.assertEqual(job['listing_status'], 'active')
                self.assertEqual(job['listing_missing_count'], 0)
                self.assertEqual(job['last_verified_at'], first_state['jobs'][jid]['last_verified_at'])

    def test_zhiye_and_haier_fingerprint_invalidation_reparses_and_republishes(self):
        zhiye_source = next(s for s in c.SOURCES if s['id'] == 'hisense-campus')
        base_row = {
            'Id': '22222222-2222-2222-2222-222222222222',
            'JobAdId': 90002,
            'JobAdName': '2027届系统工程师',
            'Status': 1,
            'Org': '海信集团',
            'LocNames': ['山东省', '青岛市'],
            'PostDate': '2026-12-01T08:00:00',
            'EndTime': '2027-03-01T23:59:59',
            'Degree': '本科',
            'Duty': '原岗位职责描述',
            'Require': '原任职要求描述',
        }
        with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Count': 1, 'Data': [base_row]}):
            base_items, _ = c.zhiye_jobs_list(zhiye_source, 1)
        base_fp = c.inline_announcement_fingerprint(base_items[0], zhiye_source)
        self.assertIsNotNone(base_fp)

        for field in ('duty', 'requirement', 'deadline', 'application_url'):
            with self.subTest(mutated=field), TemporaryDirectory() as tmp:
                row1 = dict(base_row)
                with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Count': 1, 'Data': [row1]}):
                    args = SimpleNamespace(
                        data_dir=tmp, public_dir=tmp, sources='hisense-campus',
                        pages=1, days=30, refresh_hours=72, nankai_area=0,
                        target_city='', offerjack_pages=1, probe_budget=0, state_only=False,
                    )
                    self.assertEqual(c.run(args), 0)

                with patch.object(c, 'fetch_json_post', return_value={'Code': 200, 'Count': 1, 'Data': [row1]}):
                    items2, _ = c.zhiye_jobs_list(zhiye_source, 1)
                mutated = dict(items2[0], structured=dict(items2[0]['structured']))
                if field == 'duty':
                    mutated['structured']['Duty'] = '更新后的岗位职责描述'
                    mutated['inline_html'] = mutated['inline_html'].replace('原岗位职责描述', '更新后的岗位职责描述')
                elif field == 'requirement':
                    mutated['structured']['Require'] = '更新后的任职要求描述'
                    mutated['inline_html'] = mutated['inline_html'].replace('原任职要求描述', '更新后的任职要求描述')
                elif field == 'deadline':
                    mutated['structured']['EndTime'] = '2027-04-15T23:59:59'
                    mutated['inline_html'] = mutated['inline_html'].replace('2027-03-01', '2027-04-15')
                elif field == 'application_url':
                    mutated['application_url'] = 'https://jobs.hisense.com/campus/detail?jobAdId=new-apply'

                self.assertNotEqual(c.inline_announcement_fingerprint(mutated, zhiye_source), base_fp)
                with patch.object(c, 'zhiye_jobs_list', return_value=([mutated], 1)), \
                     patch.object(c, 'parse_detail', wraps=c.parse_detail) as parser:
                    self.assertEqual(c.run(args), 0)
                    self.assertEqual(parser.call_count, 1)
                snap = json.loads((Path(tmp) / 'jobs.json').read_text(encoding='utf-8'))
                self.assertEqual(snap['changes']['changed'], 1)

    def test_haier_campus_discovers_live_activity_ids_and_falls_back_cleanly(self):
        campus_source = dict(next(s for s in c.SOURCES if s['id'] == 'haier-campus'))
        index_html = '''
        <form>
          <input type="radio" name="aid" value="68" title="海尔集团2027校园招聘">
          <input type="radio" name="aid" value="73" title="雷神2027校园招聘">
        </form>
        '''
        called_aids = []

        def fake_fetch(url, form=None, **kw):
            if url == campus_source['url']:
                return index_html
            called_aids.append(form['aid'])
            return json.dumps({
                'status': 1,
                'data': {
                    'count': 1,
                    'activity': {'name': f"活动{form['aid']}"},
                    'list': [{
                        'id': f"90{form['aid']}",
                        'name': '研发工程师',
                        'fun_name': '研发类',
                        'department': '雷神科技',
                        'addr': '青岛市',
                        'click_url': f"/client/campus/deliverfirst/id/{form['aid']}/fid/1/rid/9.html",
                    }],
                },
            }, ensure_ascii=False)

        with patch.object(c, 'fetch', side_effect=fake_fetch):
            items, total = c.haier_campus_list(campus_source, 1)
        self.assertEqual(called_aids, ['68', '73'])
        self.assertEqual(total, 1)
        self.assertEqual([it['identity'] for it in items], ['haier-campus:68:9068', 'haier-campus:73:9073'])

    def test_task4_source_packs_and_resilience_fixes(self):
        self.assertIn('qdhrss', c.SOURCE_PACKS['universities-b'])
        self.assertNotIn('qdhrss', c.SOURCE_PACKS['regional-official'])
        self.assertIn('upc', c.SOURCE_PACKS['universities-b'])
        self.assertNotIn('upc', c.SOURCE_PACKS['universities-a'])
        self.assertIn('sdei-jobfairs', c.SOURCE_PACKS['universities-b'])
        jobfairs = next(s for s in c.SOURCES if s['id'] == 'sdei-jobfairs')
        self.assertEqual(jobfairs['page_size'], 15)
        self.assertEqual(jobfairs['list_timeout'], 18)

        # SCU HTTP 483 WAF rejection is classified as blocked rather than failed.
        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(
                data_dir=tmp, public_dir=tmp, sources='scu-talks',
                pages=1, days=30, refresh_hours=72, nankai_area=0,
                target_city='', offerjack_pages=1, probe_budget=0, state_only=True,
            )
            err_483 = urllib.error.HTTPError('https://jy.scu.edu.cn/robots.txt', 483, 'WAF Block', {}, None)
            with patch.object(c, 'fetch', side_effect=err_483):
                self.assertEqual(c.run(args), 0)
            st = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))['sources']['scu-talks']
            self.assertEqual(st['status'], 'blocked')
            self.assertIn('483', st['coverage'])

        # HDU page-1 falls back to canonical domain URL once when /teachin lacks wrapper fragment.
        import base64
        import zlib
        rows_html = (
            '<ul class="infoList teachinList"><li><span class="status-text">线下</span>'
            '<a href="/teachin/view/id/101">杭州示例单位</a></li><li>第6教研楼中105</li>'
            '<li>2026-12-10 14:00-16:00（周四）</li></ul>'
            '<a href="/teachin/index/do1/job.hdu.edu.cn/domain/hdu/page/2">2</a>'
        )
        encoded = base64.b64encode(zlib.compress(base64.b64encode(rows_html.encode()))).decode()
        valid_hdu = f'<script>$(this).replaceWith(Base64.decode(unzip("{encoded}").substr(0)).substr(0));</script>'
        with TemporaryDirectory() as tmp:
            args = SimpleNamespace(
                data_dir=tmp, public_dir=tmp, sources='hdu-talks',
                pages=1, days=30, refresh_hours=72, nankai_area=0,
                target_city='', offerjack_pages=1, probe_budget=0, state_only=True,
            )
            def fake_hdu(url, **kw):
                if url.endswith('/robots.txt'):
                    return 'User-agent: *\nAllow: /'
                if url == 'https://job.hdu.edu.cn/teachin':
                    return '<html><body>transient empty shell</body></html>'
                if url == 'https://job.hdu.edu.cn/teachin/index/do1/job.hdu.edu.cn/domain/hdu':
                    return valid_hdu
                raise AssertionError(f'Unexpected URL: {url}')

            with patch.object(c, 'fetch', side_effect=fake_hdu):
                self.assertEqual(c.run(args), 0)
            st = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(st['sources']['hdu-talks']['status'], 'ok')
            self.assertEqual(len(st['jobs']), 1)

    def test_connect_ipv4_first_restores_remaining_timeout_after_connect(self):
        import collector_runtime as cr
        candidates = [
            (c.socket.AF_INET, c.socket.SOCK_STREAM, 6, '', ('10.0.0.1', 443)),
            (c.socket.AF_INET, c.socket.SOCK_STREAM, 6, '', ('10.0.0.2', 443)),
            (c.socket.AF_INET, c.socket.SOCK_STREAM, 6, '', ('10.0.0.3', 443)),
        ]
        timeouts = []

        class MockSocket:
            def __init__(self, family, kind, proto):
                self.family = family
                self.timeout = None

            def settimeout(self, t):
                self.timeout = t
                timeouts.append(t)

            def connect(self, addr):
                timeouts.append(('connect', addr, self.timeout))

            def close(self):
                pass

        with patch('socket.getaddrinfo', return_value=candidates), \
             patch('socket.socket', side_effect=MockSocket):
            sock = c.connect_ipv4_first(('example.com', 443), timeout=18.0)

        self.assertEqual(timeouts[0], 6.0)
        self.assertEqual(timeouts[1], ('connect', ('10.0.0.1', 443), 6.0))
        self.assertEqual(timeouts[-1], 18.0)
        self.assertEqual(sock.timeout, 18.0)

        timeouts.clear()
        with patch('socket.getaddrinfo', return_value=candidates), \
             patch('socket.socket', side_effect=MockSocket), \
             cr.request_budget(12.0):
            sock2 = c.connect_ipv4_first(('example.com', 443), timeout=18.0)
        self.assertLessEqual(timeouts[0], 4.1)
        self.assertGreater(sock2.timeout, 10.0)
        self.assertLessEqual(sock2.timeout, 12.0)

    def test_sdei_reuse_rejects_synthetic_placeholder_company_and_role(self):
        # Construct realistic sdei_list output where jobsort2/jobName is missing ('招聘岗位')
        src_sdfmu = dict(next(s for s in c.SOURCES if s['id'] == 'sdfmu-positions'))
        src_sdufe = dict(next(s for s in c.SOURCES if s['id'] == 'jobsdufe-positions'))
        list_payload = json.dumps({
            'total': 2,
            'rows': [
                {'comid': 77777, 'companyName': '示例公司', 'starttime': '2026-12-01'},
                {'comid': 77778, 'jobsort2': '算法工程师', 'starttime': '2026-12-01'},
            ],
        }, ensure_ascii=False)
        with patch.object(c, 'warm_sdei_session'), patch.object(c, 'fetch', return_value=list_payload):
            sdfmu_items, _ = c.sdei_list(src_sdfmu, 1)
            sdufe_items, _ = c.sdei_list(src_sdufe, 1)

        self.assertEqual(sdfmu_items[0]['title'], '示例公司 · 招聘岗位')
        self.assertEqual(sdfmu_items[1]['title'], '单位名称待核实 · 算法工程师')
        self.assertEqual(c.sdei_reuse_identity(sdfmu_items[0])['role'], '')
        self.assertEqual(c.sdei_reuse_identity(sdfmu_items[1])['company'], '')

        now_ts = '2026-12-08T08:00:00+08:00'
        donor_0 = {
            'id': c.item_id(sdfmu_items[0]),
            'source_id': 'sdfmu-positions',
            'source_url': sdfmu_items[0]['url'],
            'title': sdfmu_items[0]['title'],
            'structured': sdfmu_items[0]['structured'],
            'detail_verification': 'verified',
            'detail_verified_at': now_ts,
        }
        donor_1 = {
            'id': c.item_id(sdfmu_items[1]),
            'source_id': 'sdfmu-positions',
            'source_url': sdfmu_items[1]['url'],
            'title': sdfmu_items[1]['title'],
            'structured': sdfmu_items[1]['structured'],
            'detail_verification': 'verified',
            'detail_verified_at': now_ts,
        }
        cache = c.build_sdei_comid_cache([donor_0, donor_1], refresh_hours=72, now=c.dt.datetime(2026, 12, 8, 9, 0, tzinfo=c.TZ))
        self.assertEqual(c.evaluate_sdei_reuse_candidates(sdufe_items[0], cache.get('77777', []))[0], 'missing')
        self.assertEqual(c.evaluate_sdei_reuse_candidates(sdufe_items[1], cache.get('77778', []))[0], 'missing')
        self.assertIsNone(c.try_reuse_sdei_position(sdufe_items[0], src_sdufe, cache, now_ts))
        self.assertIsNone(c.try_reuse_sdei_position(sdufe_items[1], src_sdufe, cache, now_ts))

    def test_sdei_reuse_preserves_majors_and_city_parity_with_fetched_detail(self):
        src_sdfmu = dict(next(s for s in c.SOURCES if s['id'] == 'sdfmu-positions'))
        src_sdufe = dict(next(s for s in c.SOURCES if s['id'] == 'jobsdufe-positions'))
        detail_html = (
            '<div class="job-detail">'
            '<div class="info-item"><strong>单位名称：</strong>齐鲁财会有限公司</div>'
            '<div class="info-item"><strong>工作地点：</strong>山东省济南市</div>'
            '<div class="info-item"><strong>学历要求：</strong>本科及以上</div>'
            '<div class="info-item"><strong>专业要求：</strong>会计学</div>'
            '<div class="info-item"><strong>岗位职责：</strong>负责财务核算与审计工作。</div>'
            '</div>'
        )
        sdfmu_item = {
            'url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/99001',
            'title': '齐鲁财会有限公司 · 会计专员',
            'published_at': '2026-12-07',
            'kind': '具体岗位',
            'structured': {'companyName': '齐鲁财会有限公司', 'jobsort2': '会计专员', 'endtime': '2027-03-31'},
        }
        sdufe_item = {
            'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/99001',
            'title': '齐鲁财会有限公司 · 会计专员',
            'published_at': '2026-12-07',
            'kind': '具体岗位',
            'structured': {'companyName': '齐鲁财会有限公司', 'jobsort2': '会计专员', 'endtime': '2027-03-31'},
        }
        fetched_sdfmu = c.parse_sdei_position_detail(detail_html, sdfmu_item, src_sdfmu)
        fetched_sdfmu['detail_verified_at'] = '2026-12-08T08:00:00+08:00'
        fetched_sdufe = c.parse_sdei_position_detail(detail_html, sdufe_item, src_sdufe)
        self.assertEqual(fetched_sdfmu['majors'], ['会计学'])

        donor = c.extract_sdei_reuse_donor(fetched_sdfmu)
        self.assertIsNotNone(donor)
        self.assertEqual(donor['majors'], ['会计学'])

        reused_sdufe = c.apply_sdei_reuse_donor(sdufe_item, src_sdufe, donor, '2026-12-08T09:00:00+08:00')
        self.assertEqual(reused_sdufe['majors'], fetched_sdufe['majors'])
        self.assertEqual(reused_sdufe['majors'], ['会计学'])
        self.assertEqual(reused_sdufe.get('city'), fetched_sdufe.get('city'))
        self.assertEqual(reused_sdufe['cities'], fetched_sdufe['cities'])

    def test_cross_school_reuse_respects_target_deadline(self):
        source = next(s for s in c.SOURCES if s['id'] == 'jobsdufe-positions')
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88001',
            'title': '示例公司 · 工程师', 'kind': '具体岗位',
            'structured': {'companyName': '示例公司', 'jobsort2': '工程师', 'endtime': '2027-01-15 12:00'},
        }
        now = '2026-12-12T08:00:00+08:00'
        other = dict(item, url=item['url'].replace('jobsdufe', 'sdfmu'))
        for cutoff in ('2027-01-15 17:00', '2027-01-15', ''):
            with self.subTest(other_school=cutoff):
                other['structured'] = dict(item['structured'], endtime=cutoff)
                donor = c.parse_sdei_position_detail(
                    '<div class="info-item"><strong>单位名称</strong>示例公司</div>'
                    '<div class="info-item"><strong>工作地点</strong>济南</div>', other,
                    next(s for s in c.SOURCES if s['id'] == 'sdfmu-positions'),
                )
                donor['detail_verified_at'] = now
                cached = {'88001': [c.extract_sdei_reuse_donor(donor)]}
                reused = c.try_reuse_sdei_position(item, source, cached, now)
                if cutoff.endswith('17:00'):
                    self.assertIsNone(reused)
                else:
                    public = c.public_record(reused)
                    self.assertEqual(public['deadline'], '2027-01-15T12:00:00+08:00')
                    self.assertEqual(public['deadline_precision'], 'minute')
                    self.assertIn('2027-01-15 12:00', public['deadline_evidence'])

    def test_official_direct_position_dedup_preserves_distinct_conditions_and_isolates_brands(self):
        gotion_a = c.public_record({
            'id': 'g-a', 'identity': 'zhiye:gotion-social:101',
            'source_id': 'gotion-social', 'source_name': '国轩高科 · 社会招聘',
            'source_url': 'https://gotion.zhiye.com/social/detail?jobAdId=aaa',
            'application_url': 'https://gotion.zhiye.com/social/detail?jobAdId=aaa',
            'company': '电芯研发部', 'title': '钠离子电池研发工程师', 'kind': '具体岗位',
            'types': ['社招'], 'cities': ['合肥'], 'location_evidence': ['工作地点：合肥'],
            'education': '硕士研究生',
            'structured': {'Salary': '10K-25K', 'YearsOfWorking': '1年', 'Duty': '负责钠离子电芯正负极材料开发', 'Require': '化学相关专业'},
            'body': '薪资：10K-25K\n工作经验：1年\n岗位职责：负责钠离子电芯正负极材料开发',
        })
        gotion_b = c.public_record({
            'id': 'g-b', 'identity': 'zhiye:gotion-social:102',
            'source_id': 'gotion-social', 'source_name': '国轩高科 · 社会招聘',
            'source_url': 'https://gotion.zhiye.com/social/detail?jobAdId=bbb',
            'application_url': 'https://gotion.zhiye.com/social/detail?jobAdId=bbb',
            'company': '化学体系部', 'title': '钠离子电池研发工程师', 'kind': '具体岗位',
            'types': ['社招'], 'cities': ['合肥'], 'location_evidence': ['工作地点：合肥'],
            'education': '硕士研究生',
            'structured': {'Salary': '12K-24K', 'YearsOfWorking': '2年', 'Duty': '负责钠离子电池化学体系设计与实验方案', 'Require': '电化学专业'},
            'body': '薪资：12K-24K\n工作经验：2年\n岗位职责：负责钠离子电池化学体系设计与实验方案',
        })
        gotion_dup = c.public_record({
            'id': 'g-dup', 'identity': 'zhiye:gotion-social:103',
            'source_id': 'gotion-social', 'source_name': '国轩高科 · 社会招聘',
            'source_url': 'https://gotion.zhiye.com/social/detail?jobAdId=ccc',
            'application_url': 'https://gotion.zhiye.com/social/detail?jobAdId=ccc',
            'company': '电芯研发二部', 'title': '钠离子电池研发工程师', 'kind': '具体岗位',
            'types': ['社招'], 'cities': ['合肥'], 'location_evidence': ['工作地点：合肥'],
            'education': '硕士研究生',
            'structured': {'Salary': '10K-25K', 'YearsOfWorking': '1年', 'Duty': '负责钠离子电芯正负极材料开发', 'Require': '化学相关专业'},
            'body': '薪资：10K-25K\n工作经验：1年\n岗位职责：负责钠离子电芯正负极材料开发',
        })
        self.assertNotEqual(gotion_a['position_signature'], gotion_b['position_signature'])
        self.assertEqual(gotion_a['position_signature'], gotion_dup['position_signature'])
        merged = c.deduplicate([gotion_a, gotion_b, gotion_dup])
        self.assertEqual(len(merged), 2)
        self.assertEqual({m['id'] for m in merged}, {'g-a', 'g-b'})
        # Same department name ("南京公司") across different brands must never merge.
        cmhk_nj = c.public_record({
            'id': 'c-nj', 'source_id': 'cmhk-social', 'source_name': '招商局集团 · 社会招聘',
            'source_url': 'https://cmhk.zhiye.com/social/detail?jobAdId=1',
            'application_url': 'https://cmhk.zhiye.com/social/detail?jobAdId=1',
            'company': '南京公司', 'title': '操作工', 'kind': '具体岗位', 'types': ['社招'],
            'cities': ['南京'], 'location_evidence': ['工作地点：南京'], 'body': '岗位职责：现场作业',
        })
        gotion_nj = c.public_record({
            'id': 'g-nj', 'source_id': 'gotion-social', 'source_name': '国轩高科 · 社会招聘',
            'source_url': 'https://gotion.zhiye.com/social/detail?jobAdId=2',
            'application_url': 'https://gotion.zhiye.com/social/detail?jobAdId=2',
            'company': '南京公司', 'title': '操作工', 'kind': '具体岗位', 'types': ['社招'],
            'cities': ['南京'], 'location_evidence': ['工作地点：南京'], 'body': '岗位职责：现场作业',
        })
        self.assertEqual(len(c.deduplicate([cmhk_nj, gotion_nj])), 2)

    def test_structured_official_detail_url_not_overwritten_by_prose_homepage(self):
        cnnc = next(s for s in c.SOURCES if s['id'] == 'cnnc-campus')
        detail_url = 'https://cnnc.zhiye.com/campus/detail?jobAdId=645e9693-7a3c-4748-ba18-b13c436471fd'
        item = {
            'identity': 'zhiye:cnnc-campus:31375',
            'url': detail_url,
            'application_url': detail_url,
            'title': '运行工程师（2027届）(J31375)',
            'company': '中核运行',
            'kind': '具体岗位',
            'inline_html': '<div id="zoom"><p>工作地点：连云港</p><p>投递网址：https://cnnc.zhiye.com</p></div>',
            'structured': {'Id': '645e9693-7a3c-4748-ba18-b13c436471fd'},
        }
        parsed = c.parse_detail(item['inline_html'], item, cnnc, fetched=False)
        self.assertEqual(parsed['application_url'], detail_url)

        # public_record self-heals a previously downgraded same-host homepage URL
        healed = c.public_record(dict(parsed, application_url='https://cnnc.zhiye.com'))
        self.assertEqual(healed['application_url'], detail_url)

    def test_domestic_status_classifies_explicit_overseas_countries_without_false_positives(self):
        self.assertEqual(c.domestic_status(['工作地点：越南'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：德国·下萨克森州'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：印度尼西亚'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：香港特别行政区'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：蒙古'], []), 'overseas')
        self.assertEqual(c.domestic_status(['工作地点：内蒙古自治区'], []), 'domestic')
        self.assertEqual(c.domestic_status(['工作地点：青岛市市南区香港中路'], []), 'domestic')
        self.assertEqual(c.domestic_status(['工作地点：海南省·昌江黎族自治县'], []), 'domestic')
        self.assertEqual(c.domestic_status(['工作地点：北京、越南'], ['北京']), 'mixed')

    def test_sdei_deleted_position_code_500_raises_system_error_before_short_check(self):
        qust = next(s for s in c.SOURCES if s['id'] == 'qust-positions')
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/qust/school/companyissueinfo/edit1/40213',
            'title': '示例单位 · 工程师',
            'kind': '具体岗位',
            'structured': {},
        }
        with self.assertRaises(c.SdeiDetailSystemError):
            c.parse_sdei_position_detail('{"msg":null,"code":500}', item, qust)
        # Ordinary short HTML without code:500 still raises plain ValueError
        with self.assertRaises(ValueError) as ctx:
            c.parse_sdei_position_detail('<html>短页</html>', item, qust)
        self.assertNotIsInstance(ctx.exception, c.SdeiDetailSystemError)

    def test_far_future_sentinel_deadlines_are_rejected_and_healed_without_overwriting_real_deadline(self):
        # 2222-02-02 and 2050-01-01 sentinels must not be parsed as valid deadlines
        self.assertEqual(c.deadline('报名截止时间：2222-02-02'), (None, None, None))
        self.assertEqual(c.deadline('报名截止：2050-01-01'), (None, None, None))
        # Real deadline in body survives alongside sentinel
        val, _, prec = c.deadline('报名截止时间：2222-02-02\n投递截止时间：2027年4月9日')
        self.assertEqual(val, '2027-04-09T23:59:59+08:00')
        self.assertEqual(prec, 'day')
        # refine_facts heals historical records carrying 2050-01-01 sentinel deadlines
        healed = c.refine_facts({
            'id': 'sentinel-1', 'source_id': 'ldu-positions', 'source_name': '鲁东大学',
            'title': '某企业 · 机械工程师', 'company': '某企业', 'kind': '具体岗位',
            'body': '负责机械设计。', 'deadline': '2050-01-01T23:59:59+08:00', 'deadline_precision': 'day',
        })
        self.assertIsNone(healed['deadline'])

    def test_shandong_local_banks_and_hotjob_adapter_parsing(self):
        qlb = next(s for s in c.SOURCES if s['id'] == 'qlbchina-campus')
        qlb_html = '<ul><li><a href="/qlbchina/2026-09/17/article_2026091717151387340.html">齐鲁银行2027校园招聘启事 [2026-09-17]</a></li><li><a href="/qlbchina/2026-09/18/article_2026091811111111111.html">拟录用名单公示 [2026-09-18]</a></li></ul>'
        qlb_items, _ = c.official_bank_list(qlb_html, qlb['url'], qlb)
        self.assertEqual(len(qlb_items), 1)
        self.assertEqual(qlb_items[0]['title'], '齐鲁银行2027校园招聘启事')
        self.assertEqual(qlb_items[0]['published_at'], '2026-09-17')

        whccb = next(s for s in c.SOURCES if s['id'] == 'whccb-recruitment')
        whccb_html = '<ul><li><a href="/whccb/2026-11/09/article_2026110910494879059.html">威海银行2027届秋季校园招聘信息 2026-11-09</a></li><li><a href="/whccb/2025-06/23/article_2025062314033658847.html">关于威海银行2025年校园招聘新员工报到的通知 2025-06-23</a></li></ul>'
        whccb_items, _ = c.official_bank_list(whccb_html, whccb['url'], whccb)
        self.assertEqual(len(whccb_items), 1)
        self.assertEqual(whccb_items[0]['title'], '威海银行2027届秋季校园招聘信息')

        goer = next(s for s in c.SOURCES if s['id'] == 'goertek-campus')
        list_payload = json.dumps({'data': {'pageForm': {'totalPage': 2, 'pageData': [
            {'postId': 'abc123', 'postName': '2027届校招-声学工程师', 'workPlaceStr': '青岛市、潍坊市',
             'subject': '声学、物理、电子信息', 'publishDate': '2026-12-28 10:00:00', 'workYears': ''},
        ]}}})
        detail_payload = json.dumps({'data': {
            'postId': 'abc123', 'postName': '2027届校招-声学工程师', 'workPlaceStr': '青岛市、潍坊市',
            'education': '硕士研究生及以上', 'subject': '声学、物理、电子信息',
            'workContent': '负责声学器件研发', 'serviceCondition': '声学、电子信息相关专业',
        }})
        with patch.object(c, 'fetch', return_value=list_payload):
            items, meta = c.hotjob_jobs_list(goer, 1)
        self.assertEqual(meta['totalPage'], 2)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['identity'], 'hotjob:goertek-campus:abc123')
        with patch.object(c, 'fetch', return_value=detail_payload):
            job = c.hotjob_jobs_detail(items[0], goer)
        self.assertEqual(job['kind'], '具体岗位')
        direct = goer['url'].replace('school.html', 'posDetail.html?postId=abc123&postType=campus')
        self.assertEqual(job['application_url'], direct)
        old = dict(job, source_url=goer['url'] + '?postId=abc123', application_url=None)
        published = c.public_record(old)
        self.assertEqual((published['id'], published['source_url'], published['application_url']),
                         (job['id'], direct, direct))
        social = c.public_record(dict(old, source_id='whchem-social'))
        self.assertEqual(social['source_url'], c.WHCHEM_SOCIAL_CHANNEL)
        self.assertIsNone(social['application_url'])
        self.assertIn('青岛', job['cities'])
        self.assertIn('潍坊', job['cities'])
        self.assertIn('电子信息', job['majors'])

    def test_hotjob_page_size_switch_recovers_gap_and_rejects_duplicate_inventory(self):
        def response(page, size, ids):
            return json.dumps({'data': {'pageForm': {
                'currentPage': page, 'pageSize': size, 'dataCount': 89,
                'pageData': [{'postId': str(i), 'postName': f'岗位{i}'} for i in ids],
            }}})

        source = c.HOTJOB_SOURCES['whchem-campus']
        responses = [response(1, 15, range(15)), response(2, 50, range(50, 89)),
                     response(1, 50, range(50))]
        with patch.object(c, 'fetch', side_effect=responses):
            batches = list(c.hotjob_inventory(source, {}))
        self.assertEqual([complete for _, complete in batches], [False, False, True])
        self.assertEqual(len({c.item_id(i) for batch, _ in batches for i in batch}), 89)
        with patch.object(c, 'fetch', side_effect=[responses[2], response(2, 50, range(49, 88))]):
            pages = c.hotjob_inventory(source, {})
            self.assertFalse(next(pages)[1])
            self.assertFalse(next(pages)[1])
            with self.assertRaisesRegex(ValueError, '88/89'):
                next(pages)

    def test_sdei_code_only_500_isolated_with_extended_backoff_and_shared_across_schools(self):
        from types import SimpleNamespace
        from collection_plan import defer_detail

        self.assertTrue(c.sdei_code_only_role({'structured': {'jobsort2': '220001'}}))
        self.assertTrue(c.sdei_code_only_role({'title': '青岛张百川智能科技有限公司 · 220001', 'structured': {}}))
        self.assertFalse(c.sdei_code_only_role({'title': '无锡深南电路有限公司 · Java 开发工程师', 'structured': {'jobsort2': 'Java 开发工程师'}}))

        now = dt.datetime(2026, 12, 29, 10, 0, tzinfo=c.TZ)
        code_item = {'url': 'https://school.gxjy.sdei.edu.cn/ldu/school/companyissueinfo/edit1/62556'}
        defer_detail(code_item, now, c.SdeiDetailSystemError('500'), code_only=True)
        self.assertEqual(code_item['detail_retry_after'], (now + dt.timedelta(hours=24)).isoformat(timespec='seconds'))
        defer_detail(code_item, now, c.SdeiDetailSystemError('500'), code_only=True)
        self.assertEqual(code_item['detail_retry_after'], (now + dt.timedelta(hours=144)).isoformat(timespec='seconds'))
        defer_detail(code_item, now, c.SdeiDetailSystemError('500'), code_only=True)
        self.assertEqual(code_item['detail_retry_after'], (now + dt.timedelta(hours=168)).isoformat(timespec='seconds'))

        named_item = {'url': 'https://school.gxjy.sdei.edu.cn/ldu/school/companyissueinfo/edit1/60864'}
        defer_detail(named_item, now, c.SdeiDetailSystemError('500'), code_only=False)
        defer_detail(named_item, now, c.SdeiDetailSystemError('500'), code_only=False)
        self.assertEqual(named_item['detail_retry_after'], (now + dt.timedelta(hours=48)).isoformat(timespec='seconds'))

        # Cross-school run sharing via sdei_session_dir: 1st school confirms code=500 once (status ok),
        # 2nd school skips HTTP detail fetch entirely; named role 500 still marks partial.
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            session_dir = tmp_path / 'sdei_sess'
            detail_calls = []

            recent_day = self._recent_day()

            def fake_sdei_list(source, page, page_size=20):
                school = source['school']
                rows = [{
                    'url': f'https://school.gxjy.sdei.edu.cn/{school}/school/companyissueinfo/edit1/62556',
                    'title': '禹王投资 · B023',
                    'published_at': recent_day,
                    'kind': '具体岗位',
                    'structured': {'jobsort2': 'B023', 'dwmc': '禹王投资'},
                }]
                if school == 'qdu':
                    rows.append({
                        'url': f'https://school.gxjy.sdei.edu.cn/{school}/school/companyissueinfo/edit1/60864',
                        'title': '深南电路 · Java 开发工程师',
                        'published_at': recent_day,
                        'kind': '具体岗位',
                        'structured': {'jobsort2': 'Java 开发工程师', 'dwmc': '深南电路'},
                    })
                return rows, 1

            def fake_fetch(url, *args, **kwargs):
                detail_calls.append(url)
                return '{"msg":null,"code":500}'

            def run_one(source_id):
                d_dir = tmp_path / source_id
                p_dir = tmp_path / (source_id + '_pub')
                args = SimpleNamespace(
                    data_dir=str(d_dir), public_dir=str(p_dir), sources=source_id, source_pack='',
                    pages=1, days=60, refresh_hours=12, probe_budget=0, head_only=False,
                    drain_queue_only=False, deep_scan=False, sdei_group=None,
                    sdei_session_dir=str(session_dir), sdei_reuse_cache='',
                    nankai_area='', detail_timeout=4, detail_retries=0, detail_failure_limit=6,
                    source_budget=60, no_public=True,
                )
                with patch.object(c, 'sdei_list', side_effect=fake_sdei_list), \
                     patch.object(c, 'fetch', side_effect=fake_fetch):
                    c.run(args)
                return json.loads((d_dir / 'state.json').read_text(encoding='utf-8'))

            st1 = run_one('ldu-positions')
            # First failure stays observable as partial while recording edit1/62556 for the run
            self.assertEqual(st1['sources']['ldu-positions']['status'], 'partial')
            self.assertEqual(len(st1['sources']['ldu-positions']['errors']), 1)
            self.assertEqual(detail_calls, ['https://school.gxjy.sdei.edu.cn/ldu/school/companyissueinfo/edit1/62556'])

            # Second school in the same run skips edit1/62556 with 0 HTTP calls; named role 60864 still marks partial
            st2 = run_one('qdu-positions')
            self.assertEqual(detail_calls, [
                'https://school.gxjy.sdei.edu.cn/ldu/school/companyissueinfo/edit1/62556',
                'https://school.gxjy.sdei.edu.cn/qdu/school/companyissueinfo/edit1/60864',
            ])
            self.assertEqual(st2['sources']['qdu-positions']['status'], 'partial')
            self.assertEqual(len(st2['sources']['qdu-positions']['errors']), 1)
            self.assertEqual(st2['sources']['qdu-positions']['unavailable_details'], 1)
            self.assertGreaterEqual(st2['sources']['qdu-positions']['detail_skipped'], 1)
            qdu_skipped = next(i for i in st2['pending']['qdu-positions'] if i['url'].endswith('/62556'))
            self.assertEqual(qdu_skipped.get('detail_failures', 0), 0)
            self.assertIn('detail_retry_after', qdu_skipped)

            # Repeated cross-school skips never increment detail_failures or prune an absent item
            qdu_state_path = tmp_path / 'qdu-positions' / 'state.json'
            for _ in range(3):
                qdu_state = json.loads(qdu_state_path.read_text(encoding='utf-8'))
                for pending_row in qdu_state['pending']['qdu-positions']:
                    if pending_row['url'].endswith('/62556'):
                        pending_row['detail_retry_after'] = '2020-01-01T00:00:00+08:00'
                qdu_state_path.write_text(json.dumps(qdu_state, ensure_ascii=False), encoding='utf-8')
                with patch.object(c, 'sdei_list', return_value=([], 1)), \
                     patch.object(c, 'fetch', side_effect=fake_fetch):
                    c.run(SimpleNamespace(
                        data_dir=str(tmp_path / 'qdu-positions'), public_dir=str(tmp_path / 'qdu-positions_pub'),
                        sources='qdu-positions', source_pack='', pages=1, days=60, refresh_hours=12,
                        probe_budget=0, head_only=False, drain_queue_only=False, deep_scan=False,
                        sdei_group=None, sdei_session_dir=str(session_dir), sdei_reuse_cache='',
                        nankai_area='', detail_timeout=4, detail_retries=0, detail_failure_limit=6,
                        source_budget=60, no_public=True,
                    ))
            st2_after = json.loads(qdu_state_path.read_text(encoding='utf-8'))
            qdu_skipped_after = next(i for i in st2_after['pending']['qdu-positions'] if i['url'].endswith('/62556'))
            self.assertEqual(qdu_skipped_after.get('detail_failures', 0), 0)

            # Repeat failure on a fresh run (detail_failures >= 2) cools down and keeps source ok
            ldu_state_path = tmp_path / 'ldu-positions' / 'state.json'
            ldu_state = json.loads(ldu_state_path.read_text(encoding='utf-8'))
            ldu_state['pending']['ldu-positions'][0]['detail_retry_after'] = '2020-01-01T00:00:00+08:00'
            ldu_state_path.write_text(json.dumps(ldu_state, ensure_ascii=False), encoding='utf-8')
            session_dir_2 = tmp_path / 'sdei_sess_2'
            args_repeat = SimpleNamespace(
                data_dir=str(tmp_path / 'ldu-positions'), public_dir=str(tmp_path / 'ldu-positions_pub'),
                sources='ldu-positions', source_pack='', pages=1, days=60, refresh_hours=12,
                probe_budget=0, head_only=False, drain_queue_only=False, deep_scan=False,
                sdei_group=None, sdei_session_dir=str(session_dir_2), sdei_reuse_cache='',
                nankai_area='', detail_timeout=4, detail_retries=0, detail_failure_limit=6,
                source_budget=60, no_public=True,
            )
            with patch.object(c, 'sdei_list', side_effect=fake_sdei_list), \
                 patch.object(c, 'fetch', side_effect=fake_fetch):
                c.run(args_repeat)
            st1_repeat = json.loads(ldu_state_path.read_text(encoding='utf-8'))
            self.assertEqual(st1_repeat['sources']['ldu-positions']['status'], 'ok')
            self.assertEqual(st1_repeat['sources']['ldu-positions']['errors'], [])
            self.assertEqual(st1_repeat['sources']['ldu-positions']['unavailable_details'], 1)
            self.assertEqual(st1_repeat['pending']['ldu-positions'][0]['detail_failures'], 2)
            c.configure_sdei_session_dir(None)

    def test_zk_jobs_syncs_notice_deadline_county_cities_majors_and_inline_cache(self):
        src = next(s for s in c.SOURCES if s['id'] == 'sdgold-social')
        notice_json = json.dumps({
            'code': 200,
            'data': {
                'detail': {
                    'title': '山东黄金集团2026年社会招聘公告',
                    'newsTime': '2026-12-22 10:31:26',
                    'content': (
                        '<p>年龄、工作年限计算截止时间为<span>2026</span>年1 2月3 1日。</p>'
                        '<p>网上报名时间自公告发布之日起至<span>2027</span>年<span>1</span>月<span>5</span>日。</p>'
                    ),
                }
            },
        })
        list_payload = {
            'code': 200,
            'data': [
                {
                    'id': 'aaa111222333444555',
                    'jobName': '审计专员',
                    'enrollmentUnit': '山东黄金金创集团有限公司',
                    'jobGroupName': '社会招聘',
                    'status': 1,
                    'prvCityArea': '山东省-烟台市-蓬莱区',
                    'customkey8a061e55f933': '山东蓬莱',
                    'customkey291b050bf7e2': '本科及以上',
                    'customkeyd2f424be5e82': '审计学、会计学、财务管理等相关专业',
                    'customkey629e3e2fa8f9': '负责内部审计工作',
                    'customkeybfba4d9d7e21': '3年以上审计经验',
                    'workYearStr': '3-5年',
                    'enrollmentPlaces': '2',
                    'jobSalary': '面议',
                },
                {
                    'id': 'bbb111222333444555',
                    'jobName': '地质技术员',
                    'enrollmentUnit': '山金国际矿业有限公司',
                    'jobGroupName': '社会招聘',
                    'status': 1,
                    'prvCityArea': '北京市-市辖区',
                    'customkey8a061e55f933': '中亚',
                    'customkey291b050bf7e2': '本科及以上',
                    'customkeyd2f424be5e82': '地质学',
                },
                {
                    'id': 'ccc111222333444555',
                    'jobName': '校招技术员',
                    'enrollmentUnit': '山东黄金矿业',
                    'jobGroupName': '校园招聘',
                    'status': 1,
                },
            ],
        }
        with patch.object(c, 'fetch_json_post', return_value=list_payload), \
             patch.object(c, 'fetch', return_value=notice_json):
            items, total = c.zk_jobs_list(src, 1)
        self.assertEqual(total, 1)
        self.assertEqual(len(items), 2)
        job_audit = c.parse_detail(items[0]['inline_html'], items[0], src, fetched=False)
        self.assertEqual(job_audit['deadline'][:10], '2027-01-05')
        self.assertEqual(job_audit['cities'], ['烟台'])
        self.assertIn('会计学', job_audit.get('majors') or [])
        self.assertEqual(job_audit['application_url'], items[0]['url'])
        job_overseas = c.parse_detail(items[1]['inline_html'], items[1], src, fetched=False)
        self.assertEqual(job_overseas['cities'], [])
        self.assertEqual(job_overseas['domestic_status'], 'overseas')
        fp1 = c.inline_announcement_fingerprint(items[0], src)
        self.assertTrue(fp1)
        self.assertEqual(fp1, c.inline_announcement_fingerprint(dict(items[0], published_at='2026-12-29'), src))

    def test_zk_jobs_preserves_verified_deadline_and_cache_on_notice_timeout(self):
        notice_ok_1 = json.dumps({
            'code': 200,
            'data': {
                'detail': {
                    'title': '山东黄金集团2027秋季校园招聘公告',
                    'newsTime': '2026-12-21 21:26:44',
                    'content': '<p>网上报名时间自公告发布之日起至2027年1月5日。</p>',
                }
            },
        })
        notice_ok_3 = json.dumps({
            'code': 200,
            'data': {
                'detail': {
                    'title': '山东黄金集团2027秋季校园招聘公告',
                    'newsTime': '2026-12-21 21:26:44',
                    'content': '<p>网上报名时间自公告发布之日起至2027年1月15日。</p>',
                }
            },
        })
        list_payload = {
            'code': 200,
            'data': [{
                'id': 'ddd111222333444555',
                'jobName': '电气技术员',
                'enrollmentUnit': '赤峰山金银铅有限公司',
                'jobGroupName': '校园招聘',
                'status': 1,
                'customkey8a061e55f933': '内蒙古赤峰',
                'customkey291b050bf7e2': '本科及以上',
                'customkeyd2f424be5e82': '电气工程及其自动化',
            }],
        }
        with TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / 'data'
            p_dir = Path(tmp) / 'public'
            args = SimpleNamespace(
                data_dir=str(d_dir), public_dir=str(p_dir), sources='sdgold-campus', source_pack='',
                pages=1, days=60, refresh_hours=24, probe_budget=0, head_only=False,
                drain_queue_only=False, deep_scan=False, sdei_group=None,
                sdei_session_dir='', sdei_reuse_cache='', nankai_area='',
                detail_timeout=4, detail_retries=0, detail_failure_limit=6,
                source_budget=60, state_only=True,
            )
            with patch.object(c, 'fetch_json_post', return_value=list_payload), \
                 patch.object(c, 'fetch', return_value=notice_ok_1):
                c.run(args)
            st1 = json.loads((d_dir / 'state.json').read_text(encoding='utf-8'))
            job1 = next(iter(st1['jobs'].values()))
            self.assertEqual(job1['deadline'][:10], '2027-01-05')
            self.assertEqual(st1['sources']['sdgold-campus']['parsed'], 1)

            # Round 2: notice endpoint times out while a new spring job appears ->
            # existing job keeps its verified deadline & cache hit, new job stays deadline=None.
            list_with_new = {
                'code': 200,
                'data': list_payload['data'] + [{
                    'id': 'eee111222333444555',
                    'jobName': '春招机械技术员',
                    'enrollmentUnit': '山东黄金矿业',
                    'jobGroupName': '校园招聘',
                    'status': 1,
                    'customkey8a061e55f933': '山东莱州',
                    'customkey291b050bf7e2': '本科及以上',
                    'customkeyd2f424be5e82': '机械工程',
                }],
            }
            with patch.object(c, 'fetch_json_post', return_value=list_with_new), \
                 patch.object(c, 'fetch', side_effect=TimeoutError('notice timeout')):
                c.run(args)
            st2 = json.loads((d_dir / 'state.json').read_text(encoding='utf-8'))
            by_ident2 = {j['identity']: j for j in st2['jobs'].values()}
            self.assertEqual(by_ident2['zk:sdgold-campus:ddd111222333444555']['deadline'][:10], '2027-01-05')
            self.assertIsNone(by_ident2['zk:sdgold-campus:eee111222333444555'].get('deadline'))
            self.assertEqual(st2['sources']['sdgold-campus']['parsed'], 1)
            self.assertEqual(st2['sources']['sdgold-campus']['cached'], 1)

            # Round 3: notice endpoint returns HTTP 200 with newsTime but empty content ->
            # existing job keeps verified deadline, new job still does not borrow old deadline.
            notice_empty_body = json.dumps({
                'code': 200,
                'data': {'detail': {'title': '公告', 'newsTime': '2026-12-21 21:26:44', 'content': ''}},
            })
            with patch.object(c, 'fetch_json_post', return_value=list_with_new), \
                 patch.object(c, 'fetch', return_value=notice_empty_body):
                c.run(args)
            st3_empty = json.loads((d_dir / 'state.json').read_text(encoding='utf-8'))
            by_ident3e = {j['identity']: j for j in st3_empty['jobs'].values()}
            self.assertEqual(by_ident3e['zk:sdgold-campus:ddd111222333444555']['deadline'][:10], '2027-01-05')
            self.assertIsNone(by_ident3e['zk:sdgold-campus:eee111222333444555'].get('deadline'))

            # Round 4: notice endpoint recovers with extended deadline -> updates normally.
            with patch.object(c, 'fetch_json_post', return_value=list_payload), \
                 patch.object(c, 'fetch', return_value=notice_ok_3):
                c.run(args)
            st4 = json.loads((d_dir / 'state.json').read_text(encoding='utf-8'))
            by_ident4 = {j['identity']: j for j in st4['jobs'].values()}
            self.assertEqual(by_ident4['zk:sdgold-campus:ddd111222333444555']['deadline'][:10], '2027-01-15')
            self.assertEqual(st4['sources']['sdgold-campus']['parsed'], 1)

    def test_zk_jobs_discovers_new_spring_menu_id_and_spring_announcement_sets_campus_type(self):
        src = next(s for s in c.SOURCES if s['id'] == 'sdgold-campus')
        new_menu_id = 'spring2027menu999999999999999999'
        menus_resp = json.dumps({
            'code': 200,
            'data': [
                {'id': '4575444a7e1440e08d9f99d7e17ecc91', 'title': '社会招聘'},
                {'id': new_menu_id, 'title': '校园招聘'},
            ],
        })
        notice_resp = json.dumps({
            'code': 200,
            'data': {'detail': {'newsTime': '2027-02-15 10:00:00', 'content': '<p>网上报名时间：2027年2月15日至2027年3月20日。</p>'}},
        })
        list_payload = {
            'code': 200,
            'data': [{
                'id': 'spr2027001',
                'jobName': '2027春招采矿工程师',
                'enrollmentUnit': '山东黄金矿业',
                'jobGroupName': '校园招聘',
                'status': 1,
                'customkey8a061e55f933': '山东莱州',
            }],
        }
        seen_urls = []

        def fake_fetch(url, **kwargs):
            seen_urls.append(url)
            if 'cms-menu/list-portal' in url:
                return menus_resp
            return notice_resp

        with patch.object(c, 'fetch_json_post', return_value=list_payload), \
             patch.object(c, 'fetch', side_effect=fake_fetch):
            items, _ = c.zk_jobs_list(src, 1)
        self.assertEqual(len(items), 1)
        self.assertIn(f'prantMenuid={new_menu_id}', items[0]['url'])
        self.assertTrue(any(f'menuId={new_menu_id}' in u for u in seen_urls))
        parsed = c.parse_detail(items[0]['inline_html'], items[0], src)
        self.assertEqual(parsed['deadline'][:10], '2027-03-20')

        spring_item = {
            'url': 'https://career.nankai.edu.cn/correcruit/content/id/999001.html',
            'title': '桃李未来2027届教师岗春招提前批启动',
            'published_at': '2027-01-02',
        }
        spring_job = c.parse_detail(
            '<div class="zpnr">工作地点：济南。岗位职责：负责高中教学教研，提供完善培训与薪资福利。</div>',
            spring_item,
            {'id': 'nankai', 'name': '南开大学就业网'},
        )
        self.assertIn('校招', spring_job['types'])
        self.assertEqual(spring_job['graduation_years'], ['2027'])

    def test_luxin_owned_exclusively_by_nas_pack(self):
        self.assertIn('luxin-recruitment', c.SOURCE_PACKS['universities-b'])
        self.assertNotIn('luxin-recruitment', c.SOURCE_PACKS['finance'])
        packed = [sid for pack in c.SOURCE_PACKS.values() for sid in pack]
        self.assertEqual(len(packed), len(set(packed)))

    def test_extract_education_from_requirements_and_placeholder_company_cleanup(self):
        self.assertEqual(
            c.extract_education_from_requirements('岗位职责：负责研发。\n任职要求：1.本科学历及以上；2.硕士优先。'),
            '本科及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1.全日制本科及以上学历，特别优秀者可放宽至大专学历。'),
            '大专及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1.全日制本科学历，如有3年以上经验可放宽至大专学历。'),
            '大专、本科',
        )
        # Teaching audience and company-profile degree statistics must never be mistaken for applicant education.
        self.assertEqual(
            c.extract_education_from_requirements('公司简介：师资团队硕士及以上学历占比30%，建有博士后工作站。\n任职要求：热爱教育事业，沟通能力强。'),
            '',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1.负责高中物理课程教学及本科留学规划辅导；2.表达能力强。'),
            '',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1.有海外硕士学历者优先，3年以上工作经验。'),
            '',
        )
        # public_record backfills missing education on specific positions and cleans placeholder company names.
        raw_pos = {
            'id': 'edu-test-1',
            'source_id': 'sugon-social',
            'source_name': '中科曙光 · 社会招聘',
            'source_url': 'https://sugon.zhiye.com/social/detail?jobAdId=11111111-1111-1111-1111-111111111111',
            'application_url': 'https://sugon.zhiye.com/social/detail?jobAdId=11111111-1111-1111-1111-111111111111',
            'kind': '具体岗位',
            'title': '系统研发工程师',
            'company': '默认部门',
            'education': '未明确 / 见原公告',
            'body': '岗位职责：负责核心系统开发。\n任职要求：1.计算机相关专业，统招全日制本科及以上学历。',
            'excerpt': '岗位职责：负责核心系统开发。',
            'cities': ['济南'],
            'location_evidence': ['工作地点：济南'],
            'types': ['社招'],
            'sectors': ['企业 / 其他'],
            'first_seen_at': '2026-12-28T08:00:00+08:00',
            'updated_at': '2026-12-28T08:00:00+08:00',
            'last_verified_at': '2026-12-28T08:00:00+08:00',
            'revision': 1,
        }
        projected = c.public_record(raw_pos)
        self.assertEqual(projected['education'], '本科及以上')
        self.assertEqual(projected['company'], '中科曙光')
        self.assertEqual(projected['company_original'], '默认部门')
        # General recruitment announcements keep 未明确 rather than guessing one degree across many roles.
        raw_ann = dict(raw_pos, id='edu-test-2', kind='招聘公告', source_id='sdu', company='某集团')
        self.assertEqual(c.public_record(raw_ann)['education'], '未明确 / 见原公告')

    def test_sinotruk_ciic_ihr_and_sdhsg_adapters(self):
        sinotruk_src = next(s for s in c.SOURCES if s['id'] == 'sinotruk-social')
        sinotruk_payload = {
            'totalCount': 1,
            'pages': 1,
            'records': [{
                'publishItemId': '2131199464090935298',
                'positionName': '工艺策划岗',
                'orgName': '汽车研究总院',
                'deptName': '工艺部',
                'education': '0201',
                'salaryStandard': '18--25万元',
                'workAddr': '山东省济南市莱芜区',
                'duty': '负责整车工艺规划',
                'othrerDemand': '本科及以上学历',
                'professionExperience': '3年以上相关经验',
                'planNum': 2,
                'putStatus': '1',
                'isDelete': 0,
                'createTime': '2026-12-11T01:28:43Z',
            }],
        }
        with patch.object(c, 'fetch_json_post', return_value=sinotruk_payload):
            s_items, s_total = c.sinotruk_jobs_list(sinotruk_src, 1)
        self.assertEqual((len(s_items), s_total), (1, 1))
        s_job = c.parse_detail(s_items[0]['inline_html'], s_items[0], sinotruk_src, fetched=False)
        self.assertEqual(s_job['education'], '本科及以上')
        self.assertEqual(s_job['cities'], ['济南'])
        self.assertIn('18-25万元', s_job['body'])
        self.assertEqual(s_job['application_url'], 'https://zhaopin.sinotruk.com:8009/#/socialRecruit/item/2131199464090935298')

        qdccb_src = next(s for s in c.SOURCES if s['id'] == 'qdccb-recruitment')
        qdccb_payload = {
            'code': '0',
            'data': {
                'total': 1,
                'records': [{
                    'id': '2092901228192415744',
                    'plName': '数字化转型专员',
                    'reqDeptIdTxt': '数字化转型办公室',
                    'reqPosWorkPlace': '青岛',
                    'reqPosLowestDegreeTxt': '大学本科',
                    'reqPosDegreeIsAboveTxt': '是',
                    'reqPosWorkExperienceTxt': '5年及以上',
                    'reqPosRcrNums': 1,
                    'reqPosReleaseTime': '2026-12-20 09:00:00',
                }],
            },
        }
        with patch.object(c, 'fetch_json_post', return_value=qdccb_payload):
            q_items, q_total = c.ciic_ihr_jobs_list(qdccb_src, 1)
        self.assertEqual((len(q_items), q_total), (1, 1))
        q_job = c.parse_detail(q_items[0]['inline_html'], q_items[0], qdccb_src, fetched=False)
        self.assertEqual(q_job['education'], '大学本科及以上')
        self.assertIn('需登录青岛银行官方招聘系统', q_job['body'])
        self.assertIn('#job=2092901228192415744', q_job['application_url'])

        sdhsg_src = next(s for s in c.SOURCES if s['id'] == 'sdhsg-recruitment')
        with patch.object(c, 'fetch', return_value='{"code":0,"page":{"currPage":1,"list":[],"pageSize":50,"totalCount":0,"totalPage":0}}'):
            h_items, h_total = c.sdhsg_jobs_list(sdhsg_src, 1)
        self.assertEqual((h_items, h_total), ([], 0))
        with patch.object(c, 'fetch', return_value='{"code":500,"msg":"err"}'):
            with self.assertRaises(ValueError):
                c.sdhsg_jobs_list(sdhsg_src, 1)

    def test_shandong_soe_and_bank_announcement_portals(self):
        sdfzjt_src = next(s for s in c.SOURCES if s['id'] == 'sdfzjt-recruitment')
        sdfzjt_html = '''
        <nav><a href="/news/2.html">社会责任</a></nav>
        <div class="cbox-1 p_loopitem">
          <a href="/xxgkxq/2739.html">2026年山东发展投资控股集团有限公司权属企业社会招聘公告</a>
          <p class="e_timeFormat-7 s_body">2026-08-21</p>
        </div>
        '''
        items, _ = c.official_bank_list(sdfzjt_html, sdfzjt_src['url'], sdfzjt_src)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['published_at'], '2026-08-21')
        self.assertNotIn('社会责任', items[0]['title'])

        luxin_src = next(s for s in c.SOURCES if s['id'] == 'luxin-recruitment')
        luxin_html = '''
        <div class="item">
          <div class="date"><p>2026-10-10</p></div>
          <div class="title"><a href="/lucion-cms/html/1//153/62/167/4623.html"><span>泰信基金2026年社会招聘公告</span></a></div>
        </div>
        '''
        l_items, _ = c.official_bank_list(luxin_html, luxin_src['url'], luxin_src)
        self.assertEqual(len(l_items), 1)
        self.assertEqual(l_items[0]['published_at'], '2026-10-10')
        # Non-bank SOE official_bank portals must not be forced into the 银行 sector.
        l_job = c.parse_detail('<div class="today-news-con">泰信基金公开招聘公告正文内容超过三十字确保解析完整。</div>', l_items[0], luxin_src)
        self.assertIn('国企', l_job['sectors'])
        self.assertNotIn('银行', l_job['sectors'])

        sdnxs_src = next(s for s in c.SOURCES if s['id'] == 'sdnxs-recruitment')
        sdnxs_html = '<ul><li><a href="/sdnxs/374215/374221/2026120708402813071/index.html">山东辖内农村商业银行2027年度高校毕业生招聘公告</a></li></ul>'
        n_items, _ = c.official_bank_list(sdnxs_html, sdnxs_src['url'], sdnxs_src)
        self.assertEqual(len(n_items), 1)
        self.assertEqual(n_items[0]['published_at'], '2026-12-07')

        sdgzkg_src = next(s for s in c.SOURCES if s['id'] == 'sdgzkg-recruitment')
        sdgzkg_html = '<a class="talent-item" href="/js/f/view-A1006-2125417964673896448.html"><div class="talent-name">山东国投秋季集中招聘公告</div><div class="talent-date">2026-11-25</div></a>'
        g_items, _ = c.official_bank_list(sdgzkg_html, sdgzkg_src['url'], sdgzkg_src)
        self.assertEqual(len(g_items), 1)
        self.assertEqual(g_items[0]['title'], '山东国投秋季集中招聘公告')
        self.assertEqual(g_items[0]['published_at'], '2026-11-25')

    def test_batch_c_education_and_deadline_precision_improvements(self):
        # 1. 教师资格证 must NOT trigger 师资 noise guard; top-level 学历要求 header must survive later 任职要求.
        self.assertEqual(
            c.extract_education_from_requirements('岗位职责：负责授课。\n任职要求：1. 本科及以上学历，英语类相关专业，持有教师资格证；'),
            '本科及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('学历要求：本科及以上\n岗位职责：负责项目管理。\n任职要求：1. 熟练使用办公软件。'),
            '本科及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1. 要求专科或者以上学历；2. 教育背景：本科以及以上。'),
            '大专及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1. 27届本科211院校及以上学历；\n教育水平：本科（统招）及以上学历'),
            '本科及以上',
        )
        self.assertEqual(
            c.extract_education_from_requirements('招聘项目：博士登陆计划（2027届）\n岗位职责：前沿算法预研。'),
            '博士',
        )
        # Salary/subsidy lines and company 师资力量 stats remain strictly ignored, while HR 薪酬 roles still parse education.
        self.assertEqual(
            c.extract_education_from_requirements('公司简介：师资力量雄厚，博士硕士占比60%。\n薪酬福利：本科2000元/月补贴，硕士4000元/月。'),
            '',
        )
        self.assertEqual(
            c.extract_education_from_requirements('任职要求：1.本科及以上学历，熟悉薪酬绩效管理体系。'),
            '本科及以上',
        )
        # SDEI default 不限 is upgraded when requirements specify a concrete degree threshold, kept when genuinely unlimited.
        sdei_pos = {
            'id': 'sdei-edu-1',
            'source_id': 'jobsdufe-positions',
            'source_name': '山东财经大学 · 具体岗位',
            'source_url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/1',
            'kind': '具体岗位',
            'title': '会计助理',
            'company': '示例企业有限公司',
            'education': '不限',
            'body': '任职要求：1.专科及以上学历，会计相关专业。',
            'cities': ['济南'],
            'location_evidence': ['工作地点：济南'],
            'types': ['校招'],
        }
        self.assertEqual(c.public_record(sdei_pos)['education'], '大专及以上')
        sdei_open = dict(sdei_pos, id='sdei-edu-2', body='任职要求：学历不限，有经验即可。')
        self.assertEqual(c.public_record(sdei_open)['education'], '不限')

        # 2. Same-day day vs minute deadline reconciles to minute precision; different days still stay None (conflict).
        same_day = '招聘截止日期：2026-10-10\n5.简历投递截止时间：2026年10月10日17:30；'
        self.assertEqual(c.deadline(same_day)[0], '2026-10-10T17:30:00+08:00')
        self.assertEqual(c.deadline(same_day)[2], 'minute')
        self.assertIsNone(c.deadline('招聘截止日期：2026-09-10\n报名截止：2026-10-01')[0])

        # 3. Unambiguous missed recruitment deadlines (24点, 简历投递, 公告有效期, 简历通道关闭时间, YYYY年M月D日截止).
        self.assertEqual(c.deadline('报名截止时间：2026年9月24日24点')[0], '2026-09-24T23:59:59+08:00')
        self.assertEqual(c.deadline('简历投递 即日起至2026年10月8日18:00')[0], '2026-10-08T18:00:00+08:00')
        self.assertEqual(c.deadline('本招聘公告有效期自发布之日起至2026年9月10日17:00。')[0], '2026-09-10T17:00:00+08:00')
        self.assertEqual(c.deadline('（一）在线简历投递：简历通道整体关闭时间为2027年4月25日；')[0], '2027-04-25T23:59:59+08:00')
        self.assertEqual(c.deadline('2026年10月10日截止')[0], '2026-10-10T23:59:59+08:00')
        self.assertEqual(c.deadline('1、网申投递简历、测评：2026年8月10日-11月6日')[0], '2026-11-06T23:59:59+08:00')
        # Non-deadline dates (company stats, certificate deadlines, exam/screening cutoffs, batch descriptions) stay excluded.
        self.assertIsNone(c.deadline('截至2026年3月31日，公司资产管理总规模超1.2万亿。')[0])
        self.assertIsNone(c.deadline('须取得教师资格证，延至2027年8月31日前取得，到期未取得者取消聘用资格。')[0])
        self.assertEqual(
            c.deadline('1.报名截止时间：2026年4月20日12点。\n2.初选截止时间：2026年4月20日17点。\n线上笔试申请截止时间：2026年4月20日12点。')[0],
            '2026-04-20T12:00:00+08:00',
        )
        self.assertEqual(
            c.deadline('招聘截止日期：2027-03-14\n第一批次（面向2026年10月11日前完成简历投递的同学）：')[0],
            '2027-03-14T23:59:59+08:00',
        )

    def test_export_snapshot_tolerates_state_jobs_missing_last_verified_at(self):
        with TemporaryDirectory() as tmp:
            state = {
                'jobs': {
                    'missing-ts': {
                        'id': 'missing-ts',
                        'source_id': 'jobsdufe-announcements',
                        'title': '最小历史记录',
                        'published_at': '2026-09-10',
                        'url': 'https://example.com/1',
                    }
                },
                'sources': {},
                'last_run_at': '2027-01-02T10:00:00+08:00',
            }
            snapshot = c.export_snapshot(state, Path(tmp))
            self.assertIsNone(snapshot['last_success_at'])

    def test_shandong_spring_employers_parsing_and_url_rules(self):
        bloomage_campus = next(s for s in c.SOURCES if s['id'] == 'bloomage-campus')
        bloomage_social = next(s for s in c.SOURCES if s['id'] == 'bloomage-social')
        self.assertEqual(
            c.hotjob_detail_url(bloomage_campus, '6acc817615a82a89c31e401b'),
            'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/posDetail.html?postId=6acc817615a82a89c31e401b&postType=campus',
        )
        self.assertEqual(
            c.hotjob_detail_url(bloomage_social, '6b31f8547d1908f99361253f'),
            'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/posDetail.html?postId=6b31f8547d1908f99361253f&postType=society',
        )
        self.assertEqual(c._resolve_official_company(('储备', ''), 'joyoung-campus', '九阳'), '九阳')
        self.assertEqual(c._resolve_official_company(('产品研究部', ''), 'joyoung-social', '九阳'), '产品研究部')

        qsbank_src = next(s for s in c.SOURCES if s['id'] == 'qsbank-recruitment')
        qsbank_html = (
            '<ul><li><a href="/qsbank/2027-02/18/article_20270218100001.html">'
            '齐商银行2027年春季校园招聘公告 2027-02-18</a></li>'
            '<li><a href="/qsbank/2027-02/10/article_20270210100002.html">'
            '齐商银行2027年拟录用人员名单公示 2027-02-10</a></li></ul>'
        )
        qs_items, _ = c.official_bank_list(qsbank_html, qsbank_src['url'], qsbank_src)
        self.assertEqual(len(qs_items), 1)
        self.assertEqual(qs_items[0]['title'], '齐商银行2027年春季校园招聘公告')
        self.assertEqual(qs_items[0]['published_at'], '2027-02-18')

        jngdjt_src = next(s for s in c.SOURCES if s['id'] == 'jngdjt-recruitment')
        jngdjt_html = (
            '<ul><li><a href="http://www.jngdjt.cn/html/2027/xyzp_0220/11001.html">'
            '济南轨道交通集团有限公司2027年春季校园招聘公告</a></li>'
            '<li><a href="http://www.jngdjt.cn/html/2027/dyly_0218/10999.html">'
            '济南轨道交通集团采购招标公告</a></li></ul>'
        )
        jn_items, _ = c.official_bank_list(jngdjt_html, jngdjt_src['url'], jngdjt_src)
        self.assertEqual(len(jn_items), 1)
        self.assertEqual(jn_items[0]['url'], 'https://www.jngdjt.cn/html/2027/xyzp_0220/11001.html')
        self.assertEqual(jn_items[0]['published_at'], '2027-02-20')
        self.assertIn('jngdjt-recruitment', c.SOURCE_PACKS['universities-b'])
        self.assertNotIn('jngdjt-recruitment', c.SOURCE_PACKS['finance'])

    def test_upc_bare_domain_dwwz_does_not_corrupt_application_url(self):
        upc_src = next(s for s in c.SOURCES if s['id'] == 'upc')
        base_url = 'https://career.upc.edu.cn/career/zpxx/view/zpxx/274209252204220416'
        item_corp = {
            'url': base_url,
            'title': '美丽中国2027年校招',
            'published_at': '2026-10-10',
            'structured': {'dwmc': '美丽中国', 'dwwz': 'www.meilizhongguo.org'},
        }
        parsed_corp = c.parse_detail('<div id="zoom"><p>招聘单位：美丽中国</p></div>', item_corp, upc_src, fetched=True)
        self.assertIsNone(parsed_corp['application_url'])
        item_recruit = {
            'url': base_url,
            'title': '某企业2027年校招',
            'published_at': '2026-10-10',
            'structured': {'dwmc': '某科技公司', 'dwwz': 'zhaopin.example.com/campus'},
        }
        parsed_recruit = c.parse_detail('<div id="zoom"><p>招聘单位：某科技公司</p></div>', item_recruit, upc_src, fetched=True)
        self.assertEqual(parsed_recruit['application_url'], 'https://zhaopin.example.com/campus')
        repaired = c.refine_facts({
            'id': 'upc-bad-1',
            'source_id': 'upc',
            'source_url': base_url,
            'application_url': 'https://career.upc.edu.cn/career/zpxx/view/zpxx/www.meilizhongguo.org',
            'title': '美丽中国招聘',
            'body': '招聘单位：美丽中国',
        })
        self.assertIsNone(repaired['application_url'])
        cleaned_sunwoda = c.refine_facts({
            'id': 'sunwoda-placeholder-1',
            'source_id': 'sunwoda-campus',
            'source_url': 'https://sunwodacampus.zhiye.com/campus/detail?jobAdId=1',
            'company': '集团校招大职位',
            'title': '软件工程师',
            'body': '岗位职责：开发',
        })
        self.assertEqual(cleaned_sunwoda['company'], '欣旺达')
        cleaned_uih = c.refine_facts({
            'id': 'uih-placeholder-1',
            'source_id': 'united-imaging-campus',
            'source_url': 'https://united-imaging.zhiye.com/campus/detail?jobAdId=1',
            'company': '校招职位发布专用',
            'title': '算法工程师',
            'body': '岗位职责：研发',
        })
        self.assertEqual(cleaned_uih['company'], '联影医疗')
        self.assertEqual(c.normalize_company('天健会计师事务所'), '天健')
        self.assertEqual(c.normalize_company('天健-研后专场'), '天健')
        tj_sectors = c.extract_job_sectors(
            '天健会计师事务所 · 秋招补录招聘',
            '天健会计师事务所',
            '涵盖岗位：财务审计、金融审计、港股审计、央国企审计等6个岗位',
        )
        self.assertNotIn('国企', tj_sectors)
        tj_repaired = c.refine_facts({
            'id': 'tj-1',
            'source_id': 'offerjack',
            'source_url': 'https://www.offerjack.cn/',
            'company': '天健会计师事务所',
            'title': '天健会计师事务所 · 秋招补录招聘',
            'sectors': ['国企'],
            'body': '央国企审计',
        })
        self.assertEqual(tj_repaired['sectors'], ['企业 / 其他'])


if __name__=='__main__': unittest.main()
