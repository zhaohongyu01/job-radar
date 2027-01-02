import datetime as dt
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import audit_job_links as checker
import job_links as links
from job_links import apply_checks, destination


class JobLinkTests(unittest.TestCase):
    def test_hotjob_list_is_not_a_job_detail(self):
        base = 'https://whchem.hotjob.cn/SU6a7ad69c43154813049755d7/pb/'
        post = '6b0d0d7758795091329884ff'
        detail = base + 'posDetail.html?postId=' + post + '&postType=campus'
        self.assertEqual(checker.check_dynamic_detail(base + 'school.html?postId=' + post, '工程师'), 'detail_unconfirmed')
        data = {'postId': post, 'postName': 'Java工程师', 'recruitType': 1, 'showDeliverButton': 1}
        with patch.object(checker, 'fetch_page', return_value=(200, json.dumps({'data': data}), '')):
            self.assertEqual(checker.check_dynamic_detail(detail, 'java工程师'), 'official_detail')
            self.assertEqual(checker.check_dynamic_detail(detail, '销售'), 'detail_mismatch')
        for closed_flag in (0, '0', False):
            closed = dict(data, showDeliverButton=closed_flag)
            with patch.object(checker, 'fetch_page', return_value=(200, json.dumps({'data': closed}), '')):
                self.assertEqual(checker.check_dynamic_detail(detail, 'Java工程师'), 'detail_unconfirmed')

    def test_long_page_navbar_login_is_not_restricted_and_sdu_redirect_uses_ajax_show(self):
        long_body = '<html><body>导航 使用微信扫码登录 其他注册方式 ' + ('某企业2027届校园招聘简章正式启动，岗位职责与投递流程说明。' * 25) + '</body></html>'
        self.assertEqual(checker.diagnose(200, long_body), 'ok')
        self.assertEqual(checker.diagnose(200, '<html><body>请先登录或扫码登录后查看招聘详情</body></html>'), 'restricted')
        waf_long = '<html><body>访问受限，请完成安全验证 ' + ('填充内容' * 200) + '</body></html>'
        self.assertEqual(checker.diagnose(200, waf_long), 'restricted')

        sdu_url = 'https://jobcareer.sdu.edu.cn/f/recruitmentinfo/show?recruitmentId=NvuN5RpDpq2BRMFzpY99MZ'
        sdu_redir = (302, '', 'https://jobcareer.sdu.edu.cn/frontpage/sdu/html/recruitmentinfoForm.html?positionDetailId=NvuN5RpDpq2BRMFzpY99MZ')
        ok_api = (200, json.dumps({'state': 1, 'object': {'recruitmentinfo': {'title': '长江大学2026年人才招聘'}}}), '')
        with patch.object(checker, 'fetch_page', side_effect=[sdu_redir, ok_api]):
            self.assertEqual(checker.probe(sdu_url, '长江大学2026年人才招聘'), 'official_detail')
        missing_api = (200, json.dumps({'state': 0, 'msg': '招聘信息不存在或审核不通过'}), '')
        sdu_home = (302, '', 'https://jobcareer.sdu.edu.cn/')
        with patch.object(checker, 'fetch_page', side_effect=[sdu_home, missing_api]):
            self.assertEqual(checker.probe(sdu_url, '长江大学2026年人才招聘'), 'missing')
        with patch.object(checker, 'fetch_page', side_effect=[sdu_home, ok_api]):
            self.assertEqual(checker.probe(sdu_url, '长江大学2026年人才招聘'), 'redirect')
        mismatch_api = (200, json.dumps({'state': 1, 'object': {'recruitmentinfo': {'title': '完全不同的另一条公告'}}}), '')
        with patch.object(checker, 'fetch_page', side_effect=[sdu_redir, mismatch_api]):
            self.assertEqual(checker.probe(sdu_url, '长江大学2026年人才招聘'), 'detail_mismatch')

    def test_repairs_only_the_web_address_and_keeps_spa_routes(self):
        self.assertEqual(destination('https://zhaopin.sinotruk.com:8009（电脑端'), 'https://zhaopin.sinotruk.com:8009')
        self.assertEqual(destination('https://job.sinopec.com进行报名'), 'https://job.sinopec.com')
        self.assertIsNone(destination('https://***.***/'))
        self.assertIsNone(destination('邮箱投递：hr@example.org'))
        portal = 'https://example.org/校招?next=abc#/jobs/济南'
        self.assertEqual(destination(portal), portal)

    def test_employer_portal_and_independent_tenant_evidence(self):
        school = dict(source_id='sdu', source_name='山东大学', company='甲科技有限公司',
                      source_url='https://example.edu/news', graduation_years=['2027'],
                      application_url='https://app.mokahr.com/campus_apply/acme/123?from=sdu')
        evidence = links.recruitment_evidence([school], {}, '2026-12-23')

        def lead(company, url, year='2027', body=''):
            row = dict(source_id='offerjack', company=company, application_url=url,
                       graduation_years=[year], body=body, source_url='')
            job = dict(row, primary_facts=row, duplicate_sources=[])
            links.select_routes(job, {}, {}, evidence)
            return job

        portal = 'https://job.byd.com/portal/pc/'
        self.assertEqual(lead('比亚迪-研发团队专场', portal)['application_priority'], 2)
        self.assertIsNone(lead('比亚迪经销商', portal)['application_url'])
        self.assertEqual(lead('国轩高科-产品研发类', 'https://gotion.zhiye.com/campus')['application_priority'], 2)
        self.assertIsNone(lead('国轩高科', 'https://other.zhiye.com/campus')['application_url'])
        self.assertIsNone(lead('比亚迪', portal + '?redirect=other')['application_url'])
        self.assertIsNone(destination('https://invalid.uri/'))
        tenant = 'https://app.mokahr.com/campus_apply/acme/123?from=jack'
        self.assertIn('山东大学', lead('甲科技', tenant)['application_evidence'])
        self.assertIsNone(lead('甲科技', tenant.replace('123', '456'))['application_url'])
        self.assertIsNone(lead('甲科技', tenant, '2026')['application_url'])
        self.assertIsNone(lead('乙科技', tenant)['application_url'])
        orphan = lead('天健-研后专场', None, body='财务审计、金融审计')
        self.assertIsNone(orphan['application_url'])
        self.assertIn('zhaopin.pccpa.cn', orphan['recruitment_lookup_url'])
        self.assertNotIn('recruitment_lookup_url', lead('天健', None, body='其他行业'))
        branch = lead('招商银行济南分行', 'https://cmb-recruitment-mobile.paas.cmbchina.com/positionList/school?orgId=1')
        self.assertIsNone(branch['application_url'])
        self.assertEqual(branch['recruitment_lookup_url'], 'https://career.cmbchina.com/')

    def test_nankai_expiry_notice_disables_only_the_confirmed_link(self):
        url = 'https://career.nankai.edu.cn/correcruit/content/id/120054.html'
        html = '<head><title>跳转提示</title></head><p>操作失败！</p><p class="error">该信息已过期！</p>'
        now = dt.datetime.now(checker.TZ)
        with patch.object(checker, 'fetch_page', return_value=(200, html, '')):
            self.assertEqual(checker.next_check(checker.probe(url), {}, now)['status'], 'broken')
            self.assertEqual(checker.next_check(checker.probe('https://example.org'), {}, now)['status'], 'suspect')

    def test_dynamic_detail_requires_id_name_and_active_status(self):
        jid = '5fb2ec0e-76d6-4eca-ba68-0420dfb65d3c'
        url = 'https://jobs.hisense.com/social/detail?jobAdId=' + jid
        shell = (200, '<script src="app.js"></script>', '')
        for change in ({}, {'Id': 'other'}, {'JobAdName': '另一岗位'}, {'Status': 0}):
            data = dict({'Id': jid, 'JobAdName': '销售经理', 'Status': 1}, **change)
            detail = (200, json.dumps({'Code': 200, 'Data': data}), '')
            with patch.object(checker, 'fetch_page', side_effect=[shell, detail]):
                reason = checker.probe(url, '销售经理')
                result = checker.next_check(reason, {}, dt.datetime.now(checker.TZ))
                self.assertEqual(result['status'], 'unknown' if change else 'ok')
                if not change:
                    self.assertEqual(result['reason'], 'official_detail')
        with patch.object(checker, 'fetch_page', return_value=(403, '访问受限', '')) as fetch:
            self.assertEqual(checker.probe(url, '销售经理'), 'restricted')
            fetch.assert_called_once()
        self.assertEqual(checker.classify(200, '操作失败！ 该信息已过期！ 页面自动跳转'), 'missing')
        self.assertEqual(checker.classify(200, 'You need to enable JavaScript to run this app.'), 'unknown')

    def test_link_rotation_skips_past_events_and_revisits_unknowns(self):
        now = dt.datetime.now(checker.TZ)
        rows = [dict(id=str(i), source_id='demo', source_url=f'https://example.org/{i}') for i in range(10)]
        rows[0].update(kind='宣讲会', talk_event={'date': '2020-01-01'})
        key = links.link_key(rows[-1]['source_url'])
        cache = {key: checker.next_check('dynamic', {}, now - dt.timedelta(days=3))}
        with patch.object(checker, 'probe', return_value='ok'), patch.object(checker.time, 'sleep'):
            _, report, total = checker.audit(rows, cache, now, 4)
        self.assertEqual((total, len(report)), (9, 4))
        self.assertIn('9', {item['job_id'] for item in report})

    def test_no_false_withdrawal_and_repeated_failures_recover(self):
        self.assertEqual(checker.classify(200, '<body><script src="app.js"></script></body>'), 'unknown')
        self.assertEqual(checker.classify(200, '<body> </body>'), 'blank')
        self.assertEqual(checker.classify(200, '<h2>Unexpected Application Error!</h2><p>404 Not Found</p>'), 'missing')
        template = '<p class="ggName"></p><table id="zpxxtab"><td id="tdnr"> </td></table>'
        self.assertEqual(checker.classify(200, template + '页面导航' * 12), 'blank')
        self.assertEqual(checker.classify(403, 'Forbidden'), 'unknown')
        now = dt.datetime.now(checker.TZ)
        rows = [dict(id='a', source_id='demo', source_url='https://example.org/apply')]
        with patch.object(checker, 'probe', side_effect=['missing', 'missing', 'ok']) as probe:
            cache = {}
            for hours, expected in [(0,'suspect'), (1,'suspect'), (7,'broken'), (32,'ok')]:
                stamp = now + dt.timedelta(hours=hours)
                cache, _, _ = checker.audit(rows, cache, stamp, 10)
                apply_checks(rows, cache, stamp)
                self.assertEqual(rows[0]['link_check']['status'], expected)
            self.assertEqual(probe.call_count, 3)
        rows[0]['source_url'] += '/new'
        apply_checks(rows, cache, stamp)
        self.assertNotIn('link_check', rows[0])

    def test_timeout_preserves_conclusive_status_and_mass_timeout_skips_cache_write(self):
        now = dt.datetime(2026, 12, 29, 14, 0, tzinfo=checker.TZ)
        old_at = (now - dt.timedelta(days=2)).isoformat(timespec='seconds')
        broken_prev = {'status': 'broken', 'reason': 'source_expired', 'at': old_at}
        ok_prev = {'status': 'ok', 'reason': 'official_detail', 'at': old_at}
        # Single timeout must not overwrite prior conclusive status or extend its timestamp.
        self.assertEqual(checker.next_check('timeout', broken_prev, now), broken_prev)
        self.assertEqual(checker.next_check('network', ok_prev, now), ok_prev)

        rows = [
            {'id': 'b1', 'source_id': 'nankai', 'source_url': 'https://a.example.org/broken'},
            {'id': 't1', 'source_id': 'sdu', 'source_url': 'https://b.example.org/new1'},
            {'id': 't2', 'source_id': 'sdu', 'source_url': 'https://c.example.org/new2'},
            {'id': 'ok1', 'source_id': 'goertek', 'source_url': 'https://d.example.org/good'},
        ]
        k_broken = links.link_key(rows[0]['source_url'])
        k_t1 = links.link_key(rows[1]['source_url'])
        k_t2 = links.link_key(rows[2]['source_url'])
        k_ok = links.link_key(rows[3]['source_url'])
        old_cache = {k_broken: dict(broken_prev)}

        def fake_probe(url, title=''):
            return 'ok' if url.endswith('/good') else 'timeout'

        with patch.object(checker, 'probe', side_effect=fake_probe), patch.object(checker.time, 'sleep'):
            plan, pruned, total = checker.select_targets(rows, old_cache, now, 10)
            updated, report, mass_timeout = checker.run_plan(plan, pruned, now)
        self.assertEqual(total, 4)
        self.assertTrue(mass_timeout)
        # Broken entry preserved untouched; new timeouts skipped from cache; ok entry saved.
        self.assertEqual(updated[k_broken], broken_prev)
        self.assertNotIn(k_t1, updated)
        self.assertNotIn(k_t2, updated)
        self.assertEqual(updated[k_ok]['status'], 'ok')
        self.assertEqual(sum(1 for r in report if r.get('cache_skipped')), 3)

    def test_priority_rechecks_recent_timeouts_and_favors_new_and_soon_deadline_jobs(self):
        now = dt.datetime(2026, 12, 29, 14, 0, tzinfo=checker.TZ)
        rows = [
            {'id': 'old', 'source_id': 's', 'source_url': 'https://old.example.org/1', 'published_at': '2026-10-01'},
            {'id': 'new', 'source_id': 's', 'source_url': 'https://new.example.org/2', 'published_at': '2026-12-29'},
            {'id': 'soon', 'source_id': 's', 'source_url': 'https://soon.example.org/3', 'published_at': '2026-11-01', 'deadline': '2027-01-02'},
            {'id': 'to', 'source_id': 's', 'source_url': 'https://to.example.org/4', 'published_at': '2026-11-10'},
        ]
        k_to = links.link_key(rows[3]['source_url'])
        cache = {
            k_to: {'status': 'unknown', 'reason': 'timeout', 'at': (now - dt.timedelta(hours=3)).isoformat(timespec='seconds')},
        }
        plan, _, _ = checker.select_targets(rows, cache, now, 3)
        selected_ids = [item['job_id'] for item in plan]
        # Timeout (only 3h old), today's new job, and soon-deadline job are chosen ahead of old listing.
        self.assertEqual(set(selected_ids), {'to', 'new', 'soon'})
        self.assertNotIn('old', selected_ids)

    def test_allowed_nonstandard_ports_and_destination_suffix(self):
        self.assertTrue(links.eligible_portal('https://zhaopin.sinotruk.com:8009/#/socialRecruit/item/2131199464090935298'))
        self.assertTrue(links.eligible_portal('https://ehr.qdboffice.com:7000/TalentRecruit/social?aisiteOutPageId=abc#job=2092901228192415744'))
        self.assertFalse(links.eligible_portal('https://example.com:8009/jobs'))
        self.assertFalse(links.eligible_portal('https://zhaopin.sinotruk.com:7000/jobs'))
        self.assertEqual(checker.fetch_page('https://example.com:8009/jobs'), (0, '', 'port'))
        self.assertEqual(links.destination('https://ideal.51job.com/ftfund查看招聘信息'), 'https://ideal.51job.com/ftfund')

    def test_dynamic_detail_verification_for_sdgold_sinotruk_and_qdccb(self):
        sdgold_url = 'https://sdhjjt.zhaopin.com/zk/#/pages/position-detail/index?id=9a2bafcf23115dffa320aa5a46d4f381&prantMenuid=77df'
        sinotruk_url = 'https://zhaopin.sinotruk.com:8009/#/socialRecruit/item/2131199464090935298'
        qdccb_url = 'https://ehr.qdboffice.com:7000/TalentRecruit/social?aisiteOutPageId=abc#job=2092901228192415744'

        def fake_fetch(url, *, form=None, json_body=None, headers=None):
            if url in (sdgold_url, sinotruk_url, qdccb_url):
                return 0, '', 'dynamic'
            if 'zkapi.zhaopin.com' in url:
                return 200, '{"code":200,"data":{"id":"9a2bafcf23115dffa320aa5a46d4f381","jobName":"电气技术员","status":1}}', ''
            if 'selectByPublishItemId' in url:
                return 200, '{"publishItemId":"2131199464090935298","positionName":"工艺策划岗","putStatus":"1","isDelete":0}', ''
            if 'query-rcr-door-list' in url:
                return 200, '{"code":"0","data":{"total":1,"records":[{"id":"2092901228192415744","plName":"数字化转型专员"}]}}', ''
            return 404, '', ''

        with patch.object(checker, 'fetch_page', side_effect=fake_fetch):
            self.assertEqual(checker.probe(sdgold_url, '电气技术员'), 'official_detail')
            self.assertEqual(checker.probe(sinotruk_url, '工艺策划岗'), 'official_detail')
            self.assertEqual(checker.probe(qdccb_url, '数字化转型专员'), 'official_list')
            self.assertEqual(checker.probe(sdgold_url, '其他岗位'), 'detail_mismatch')
        now = dt.datetime(2026, 12, 29, 15, 0, tzinfo=checker.TZ)
        list_entry = checker.next_check('official_list', {}, now)
        self.assertEqual(list_entry['status'], 'ok')
        self.assertEqual(list_entry['reason'], 'official_list')

    def test_dynamic_detail_verification_for_bloomage_and_joyoung(self):
        bloomage_social_url = 'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/posDetail.html?postId=6b31f8547d1908f99361253f&postType=society'
        bloomage_wrong_type = 'https://bloomagebiotech.hotjob.cn/SU64de19ec6202cc6de345b915/pb/posDetail.html?postId=6b31f8547d1908f99361253f&postType=campus'
        whchem_social_url = 'https://whchem.hotjob.cn/SU6a7ad69c43154813049755d7/pb/posDetail.html?postId=6b0d0d7758795091329884ff&postType=society'
        joyoung_url = 'https://zhaopin.joyoung.com/campus/detail?jobAdId=8cff57fc-b52d-4ca5-aec3-427c0355e6b0'

        def fake_fetch(url, *, form=None, json_body=None, headers=None):
            if url in (bloomage_social_url, bloomage_wrong_type, whchem_social_url, joyoung_url):
                return 0, '', 'dynamic'
            if 'bloomagebiotech.hotjob.cn/wecruit/positionInfo/listPositionDetail/' in url:
                return 200, '{"data":{"postId":"6b31f8547d1908f99361253f","postName":"医学经理(002057)","recruitType":"2","showDeliverButton":true}}', ''
            if 'zhaopin.joyoung.com/api/JobAd/GetJobAdInfo' in url:
                return 200, '{"Code":200,"Data":{"Id":"8cff57fc-b52d-4ca5-aec3-427c0355e6b0","JobAdName":"【2027秋招】品牌营销岗(J11769)","Status":1}}', ''
            return 404, '', ''

        with patch.object(checker, 'fetch_page', side_effect=fake_fetch):
            self.assertEqual(checker.probe(bloomage_social_url, '医学经理(002057)'), 'official_detail')
            self.assertEqual(checker.probe(bloomage_wrong_type, '医学经理(002057)'), 'detail_unconfirmed')
            self.assertEqual(checker.probe(whchem_social_url, '万华社招测试岗'), 'detail_unconfirmed')
            self.assertEqual(checker.probe(joyoung_url, '【2027秋招】品牌营销岗(J11769)'), 'official_detail')

    def test_nankai_rejected_bysjy_expired_and_structural_unknown_pacing(self):
        # 1. Nankai rejected/missing notice is confirmed source_expired (broken immediately).
        nk_url = 'https://career.nankai.edu.cn/correcruit/content/id/121063.html'
        nk_html = '<head><title>跳转提示</title></head><h1>操作失败！</h1><p class="error">该招聘信息未审核通过！</p>'
        with patch.object(checker, 'fetch_page', return_value=(200, nk_html, '')):
            self.assertEqual(checker.probe(nk_url), 'source_expired')
        # 2. BYSJY expired/missing short notice is diagnosed as missing, not short.
        self.assertEqual(checker.diagnose(200, '该信息不存在或已过期，即将跳回首页，请浏览其他信息'), 'missing')
        # 3. Structural restricted/port unknowns wait 7 days and yield queue slots to verifiable unknowns.
        now = dt.datetime(2027, 1, 2, 16, 0, tzinfo=checker.TZ)
        rows = [
            {'id': 'wx', 'source_id': 'offerjack', 'source_url': 'https://mp.weixin.qq.com/s/abc'},
            {'id': 'sdu', 'source_id': 'sdu', 'source_url': 'https://jobcareer.sdu.edu.cn/f/recruitmentinfo/show?recruitmentId=123456'},
            {'id': 'wx_old', 'source_id': 'offerjack', 'source_url': 'https://mp.weixin.qq.com/s/old'},
        ]
        k_wx = links.link_key(rows[0]['source_url'])
        k_sdu = links.link_key(rows[1]['source_url'])
        k_wx_old = links.link_key(rows[2]['source_url'])
        cache = {
            k_wx: {'status': 'unknown', 'reason': 'restricted', 'at': (now - dt.timedelta(days=3)).isoformat(timespec='seconds')},
            k_sdu: {'status': 'unknown', 'reason': 'redirect', 'at': (now - dt.timedelta(days=3)).isoformat(timespec='seconds')},
            k_wx_old: {'status': 'unknown', 'reason': 'restricted', 'at': (now - dt.timedelta(days=8)).isoformat(timespec='seconds')},
        }
        plan, _, _ = checker.select_targets(rows, cache, now, 2)
        selected_ids = [item['job_id'] for item in plan]
        self.assertEqual(selected_ids, ['sdu', 'wx_old'])
        self.assertNotIn('wx', selected_ids)
