import sys, json, io, copy, time
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect_reputation as c
from tests.test_reputation import document, AT, CONFIG, FakePublicClient

class QualityTests(unittest.TestCase):
    def test_board_and_client_are_not_automatically_the_employer(self):
        for title, name in [('在58同城找到的美团实习体验', '58集团'), ('在阿里云客户公司的工作体验', '阿里巴巴集团'),
                            ('在大华的供应商工作体验', '大华股份')]:
            self.assertEqual(c.attribution_for(title, '我在这里工作了一年。', [name]), 'uncertain')
        self.assertEqual(c.attribution_for('58同城职场体验', '我在这里工作了一年。', ['58集团']), 'target')
        self.assertEqual(c.attribution_for('在牛客上投递的美团实习体验', '我在美团实习了三个月。', ['美团']), 'target')
        self.assertEqual(c.attribution_for('在58同城找到的美团实习体验', '我在美团实习了三个月。', ['美团']), 'target')

    def moment_document(self, **changes):
        state = c.extract_state(document())
        row = state['app']['random-app-key']['postList'][0]
        old = row.pop('contentData')
        row['momentData'] = {**old, 'uuid': 'a' * 32, 'createdAt': old['createTime'],
            'userId': old['authorId'], 'ip4Location': '北京', **changes}
        return '<script>window.__INITIAL_STATE__=' + json.dumps(state) + '</script>'

    def test_public_moments_preserve_source_identity_date_and_same_account_hash(self):
        old = c.parse_page(document(), 1, 'discussion', AT)['records'][0]
        row = c.parse_page(self.moment_document(editTime=1, showTime=1), 1, 'discussion', AT)['records'][0]
        self.assertEqual(row['url'], 'https://www.nowcoder.com/feed/main/detail/' + 'a' * 32)
        self.assertEqual(row['published_at'], old['published_at'])
        self.assertEqual(row['contributor'], old['contributor'])
        self.assertEqual(row['city'], '济南')
        self.assertEqual(row['attribution'], 'uncertain')
        self.assertEqual(row['signals'], [])
        self.assertNotIn('userId', row)
        self.assertNotIn('ip4Location', row)

    def test_moment_questions_and_interviews_never_become_employee_scores(self):
        doc = self.moment_document(title='浪潮加班严重吗？', content='想问工作地点：济南。福利很好吗？')
        row = c.parse_page(doc, 1, 'discussion', AT)['records'][0]
        self.assertEqual(row['kind'], 'question')
        self.assertEqual(row['signals'], [])
        row = c.parse_page(self.moment_document(), 1, 'interview', AT)['records'][0]
        self.assertEqual(row['kind'], 'interview')
        self.assertEqual(row['signals'], [])

    def test_restricted_or_unlinkable_moments_cannot_become_public_evidence(self):
        for changes in [{'beMyOnly': True}, {'uuid': None}, {'uuid': 'not-a-public-id'}]:
            page = c.parse_page(self.moment_document(**changes), 1, 'discussion', AT)
            self.assertEqual(page['records'], [])
        raw = self.moment_document().replace('"companyId": 1}', '"companyId": 2}')
        self.assertEqual(c.parse_page(raw, 1, 'discussion', AT)['records'], [])

    def test_confirmed_topic_replaces_first_read_without_exceeding_page_budget(self):
        config = dict(CONFIG, max_pages=2, enterprises=[dict(id=1, expected_names=['示例科技'], discussion_topic=13)])
        paths = []
        class Client(FakePublicClient):
            def get(self, path):
                paths.append(path)
                return super().get(path)
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', Client):
            state, _ = c.collect(config, {}, Path(tmp)/'state.json', 30, 1)
        self.assertIn('/enterprise/1/discussion?evaluateSubscriptTab=13', paths)
        self.assertNotIn('/enterprise/1/discussion', paths)
        self.assertEqual(sum('/discussion' in path for path in paths), 1)
        self.assertEqual(state['enterprises']['1']['channels']['discussion']['first_page_mode'], 'public_experience_topic')

    def test_question_and_two_company_post_cannot_contribute_even_when_cached(self):
        rows = [dict(id=str(i), title=title, excerpt=text, kind='experience', attribution='target', signals=['old'])
                for i, (title, text) in enumerate([('北森工作体验如何', '想问问有没有在北森工作过的'),
                                                   ('满帮与孩子王工作体验分享', '我在满帮工作了两年。')])]
        self.assertFalse(c.is_experience(rows[0]['title'], rows[0]['excerpt']))
        self.assertEqual(c.attribution_for(rows[1]['title'], rows[1]['excerpt'], ['满帮集团']), 'uncertain')
        state = dict(normalizer_version=6, enterprises={'1': dict(channels={'discussion': dict(names=['满帮集团'], records=rows)})})
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', FakePublicClient):
            c.collect(CONFIG, state, Path(tmp)/'state.json', 30, 0)
        self.assertEqual((rows[0]['kind'], rows[1]['attribution']), ('question', 'uncertain'))
        self.assertFalse(any(r['signals'] for r in rows))

    def test_short_name_requires_matching_company_and_experience_not_a_comparison(self):
        names = ['中国建设银行股份有限公司', '中国建设银行']
        self.assertEqual(c.attribution_for('在建行的工作体验', '网点工作两年。', names), 'target')
        for title in ('在中行的工作体验', '建行工作体验怎么样？', '对比中行和建行工作体验'):
            self.assertEqual(c.attribution_for(title, '网点工作两年。', names), 'uncertain')
        self.assertEqual(c.attribution_for('在国信证券实习的三个月', '实习期间学到了不少。', ['国信证券']), 'target')

    def test_normalizer_refresh_keeps_failure_cooldown_and_reuses_new_cache(self):
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', FakePublicClient):
            p = Path(tmp)/'state.json'
            state, _ = c.collect(CONFIG, {}, p, 30, 30)
            state['enterprises']['1']['normalizer_version'] = 3
            state['enterprises']['2']['normalizer_version'] = 3
            state['enterprises']['2']['retry_after'] = time.time() + 3600
            previous = copy.deepcopy(state['enterprises']['2']['channels'])
            state, report = c.collect(CONFIG, state, p, 30, 30)
            self.assertEqual(report['attempted'], 1)
            self.assertEqual(report['cached'], 5)
            self.assertEqual(state['enterprises']['1']['normalizer_version'], c.NORMALIZER_VERSION)
            self.assertEqual(state['enterprises']['2']['channels'], previous)
            _, report = c.collect(CONFIG, state, p, 30, 30)
            self.assertEqual(report['attempted'], 0)
            self.assertEqual(report['cached'], 6)

    def test_public_shell_uses_second_request_for_page_one_and_rechecks_original(self):
        requests = []

        class Client(FakePublicClient):
            def get(self, path):
                requests.append(path)
                if path.endswith('/discussion'):
                    return '<script src="/page/enterprise/main.entry.js"></script>'
                if path.endswith('page=1'):
                    return document(2, dict(id=1234, title='示例科技实习体验', authorId=12,
                                            content='我在示例科技工作两年，工作氛围很好。', createTime=1700000000000))
                return super().get(path)

        old = c.parse_page(document(2), 2, 'discussion', AT)
        row = old['records'][0]
        row.update(normalizer_version=4, kind='experience', attribution='uncertain',
                   title='示例科技实习体验', excerpt='我在示例科技工作两年…')
        state = dict(normalizer_version=4, enterprises={'2': dict(normalizer_version=4, channels={'discussion': old})})
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', Client):
            state, report = c.collect(dict(CONFIG, max_pages=2), state, Path(tmp)/'state.json', 30, 1)
        self.assertEqual([url for url in requests if '/discussion' in url],
                         ['/enterprise/2/discussion', '/enterprise/2/discussion?page=1'])
        self.assertEqual((report['recheck_candidates'], report['rechecked'], report['confirmed']), (1, 1, 1))

    def test_interview_only_success_does_not_upgrade_discussion_version(self):
        class Client(FakePublicClient):
            def get(self, path):
                return '<html>Unavailable</html>' if path.endswith('/discussion') else super().get(path)

        state = dict(normalizer_version=4, enterprises={'1': dict(normalizer_version=4)})
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', Client):
            state, _ = c.collect(CONFIG, state, Path(tmp)/'state.json', 30, 1)
        self.assertEqual(state['enterprises']['1']['status'], 'partial')
        self.assertEqual(state['enterprises']['1']['normalizer_version'], 4)

    def test_discussion_rotates_distinct_topics_within_two_requests(self):
        config = dict(CONFIG, max_pages=2, enterprises=[CONFIG['enterprises'][0]])
        paths = []
        class Client(FakePublicClient):
            def get(self, path):
                html = super().get(path)
                if '/discussion' in path:
                    paths.append(path)
                    html += '<a href="/enterprise/1/discussion?evaluateSubscriptTab=13">工作强度</a>' * 2
                    html += '<a href="/enterprise/1/discussion?evaluateSubscriptTab=14">晋升空间</a>'
                return html
        with TemporaryDirectory() as tmp, patch.object(c, 'PublicClient', Client):
            state = {}
            for _ in range(3):
                state, _ = c.collect(config, state, Path(tmp)/'state.json', 30, 1, force=True)
        self.assertEqual(len(paths), 6)
        self.assertEqual([p.split('=')[-1] for p in paths[1::2]], ['13', '14', '13'])

    def test_topic_discovery_uses_only_same_enterprise_public_experience_tabs(self):
        html = '<a href="/enterprise/1/discussion?evaluateSubscriptTab=12">公司福利(5)</a><a href="/enterprise/1/discussion?evaluateSubscriptTab=13">工作强度(8)</a>'
        self.assertEqual(c.discussion_topic_path(html, '1'), '/enterprise/1/discussion?evaluateSubscriptTab=13')
        self.assertIsNone(c.discussion_topic_path(html, '2'))
        self.assertIsNone(c.discussion_topic_path('<a href="https://evil.test/enterprise/1/discussion?evaluateSubscriptTab=1">工作强度</a>', '1'))
        self.assertIsNone(c.discussion_topic_path(html.replace('evaluateSubscriptTab=', 'private='), '1'))
        prefixed = '<a href="/enterprise/1/discussion?evaluateSubscriptTab=13">示例科技工作强度 172人发布</a>'
        self.assertEqual(c.discussion_topic_path(prefixed, '1', ['示例科技']), '/enterprise/1/discussion?evaluateSubscriptTab=13')
        self.assertIsNone(c.discussion_topic_path(prefixed, '1', ['另一公司']))
        self.assertIsNone(c.discussion_topic_path(prefixed, '2', ['示例科技']))
    def test_exclusion_diagnostics_account_for_public_rows_without_exporting_raw_text(self):
        page = c.parse_page(document(), 1, 'discussion', AT)
        self.assertEqual(sum(page['exclusion_counts'].values()), page['excluded'])
        self.assertNotIn('author', str(page['exclusion_counts']))
    def test_discovery_diversity_does_not_turn_branch_names_into_company_aliases(self):
        rows = [{'name': name} for name in ['示例保险股份有限公司山东分公司', '示例保险股份有限公司河北分公司', '第二科技有限公司', '第三公司']]
        candidates = c.discovery_candidates(rows, {}, 200000)
        self.assertEqual(candidates, [rows[0], rows[2], rows[3]])
        self.assertEqual(c.discovery_candidates(rows, {rows[0]['name']: {'attempt_epoch': 190000}}, 200000), rows[2:])
        self.assertEqual(c.discovery_candidates(rows, {rows[0]['name']: {'attempt_epoch': 1}}, 200000), candidates)
        self.assertEqual(rows[0]['name'], '示例保险股份有限公司山东分公司')

    def test_attribution_requires_explicit_target_and_quarantines_transitions(self):
        self.assertEqual(c.attribution_for('体验', '我在示例科技工作了两年。', ['示例科技']), 'target')
        for text in ['我在这里工作了两年。', '示例科技不错，我在其他企业工作了两年。', '从前公司离职后入职慢脚了。', '相比前公司，示例科技福利很好。']:
            self.assertEqual(c.attribution_for('体验', text, ['示例科技']), 'uncertain')
        row=c.parse_page(document(),1,'discussion',AT)['records'][0]
        self.assertEqual(row['attribution'],'uncertain'); self.assertEqual(row['signals'],[])

    def test_repeated_pagination_does_not_manufacture_extra_records(self):
        with TemporaryDirectory() as tmp, patch.object(c,'PublicClient',FakePublicClient):
            state,report=c.collect(dict(CONFIG,max_pages=2),{},Path(tmp)/'state.json',30,1)
            page=state['enterprises']['1']['channels']['discussion']
            self.assertEqual(page['pagination_status'],'repeated_or_empty')
            self.assertEqual(len(page['records']),1)

    def test_discovery_validates_exact_names_and_does_not_accept_search_titles_as_identity(self):
        rss=b'<rss><channel><item><link>https://www.nowcoder.com/enterprise/999/discussion</link></item><item><link>https://evil.example/enterprise/2/discussion</link></item></channel></rss>'
        config=dict(CONFIG, enterprises=[],discovery_limit=1,_needs_mapping=[dict(name='示例科技')])
        client=FakePublicClient(config,time.monotonic()+60)
        state={}
        response=io.BytesIO(rss); response.url='https://www.bing.com/search'
        with patch.object(c.urllib.request,'urlopen',return_value=response):
            result=c.discover_enterprises(config,state,client)
        self.assertEqual(result[0]['status'],'verified')
        self.assertEqual(config['enterprises'][0]['id'],999)
        self.assertEqual(set(state['discovered_enterprises']),{'999'})

    def test_legacy_excerpts_are_retained_without_recertifying_employer_or_dates(self):
        old=c.parse_page(document(),1,'discussion',AT)
        old['records'][0].update(kind='experience',signals=[dict(dimension='pay',polarity=1,quote='福利很好')])
        state=dict(normalizer_version=2,enterprises={'1':dict(channels={'discussion':old})})
        with TemporaryDirectory() as tmp,patch.object(c,'PublicClient',FakePublicClient):
            migrated,_=c.collect(CONFIG,state,Path(tmp)/'state.json',30,0)
        row=migrated['enterprises']['1']['channels']['discussion']['records'][0]
        self.assertEqual(row['attribution'],'uncertain');self.assertEqual(row['signals'],[])
        self.assertEqual(row['collected_at'],AT)

    def test_p1_untitled_moment_synthesis_expanded_attribution_and_platform_score(self):
        # 1. Untitled momentData synthesizes title from content and attributes explicit target firsthand experience
        untitled_doc = self.moment_document(
            title='',
            content='入职示例科技两年了，工作地点：青岛，双休不怎么加班，薪资待遇不错！',
        )
        page = c.parse_page(untitled_doc, 1, 'discussion', AT)
        self.assertEqual(len(page['records']), 1)
        rec = page['records'][0]
        self.assertTrue(rec['title'].startswith('入职示例科技两年了'))
        self.assertEqual(rec['kind'], 'experience')
        self.assertEqual(rec['attribution'], 'target')
        self.assertEqual(rec['city'], '青岛')
        self.assertTrue(len(rec['signals']) >= 1)

        # 2. Expanded attribution_for covers employee self-identification & experience titles while blocking transitions
        self.assertEqual(c.attribution_for('综合评价', '作为示例科技在职员工，整体氛围很好。', ['示例科技']), 'target')
        self.assertEqual(c.attribution_for('示例科技工作强度真实体验', '平时很少加班，双休稳定。', ['示例科技']), 'target')
        self.assertEqual(c.attribution_for('想入职示例科技', '听说入职示例科技两年了涨薪快吗？', ['示例科技']), 'uncertain')
        # Safe brand stem stripping recovers group short names (e.g. 牧原集团 -> 牧原) while blocking generic stems
        self.assertEqual(c.attribution_for('牧原入职体验', '最近入职了牧原，整体管理规范。', ['牧原食品股份有限公司', '牧原集团']), 'target')
        self.assertEqual(c.attribution_for('小米工作感受', '我在小米工作了两年，团队氛围不错。', ['小米集团']), 'target')
        self.assertEqual(c.attribution_for('中国入职体验', '我在中国工作了两年。', ['中国集团']), 'uncertain')

        # 3. extract_platform_score extracts numeric platform score when present in SSR state
        state = c.extract_state(document())
        state['store']['enterprise']['enterpriseInfoNP']['avgScore'] = 4.6
        state['store']['enterprise']['enterpriseInfoNP']['evaluateCount'] = 128
        scored_doc = '<script>window.__INITIAL_STATE__=' + json.dumps(state) + '</script>'
        scored_page = c.parse_page(scored_doc, 1, 'discussion', AT)
        self.assertEqual(scored_page['platform_score']['value'], 4.6)
        self.assertEqual(scored_page['platform_score']['scale'], 5)
        self.assertEqual(scored_page['platform_score']['samples'], 128)

    def test_page_scoped_aliases_interview_reclassification_and_firsthand_avoid_rules(self):
        self.assertTrue(c.is_interview_title('零跑汽车面试体验'))
        self.assertFalse(c.is_experience('零跑汽车面试体验', '9.6投简历10.8笔试10.13一面'))
        self.assertEqual(c.attribution_for('B站入职体验', '踏入大楼就被惊艳。', ['哔哩哔哩']), 'target')
        self.assertEqual(c.attribution_for('以前PwC年审体验分享', '在普华的体验很大程度上取决于项目。', ['普华永道']), 'target')
        self.assertEqual(c.attribution_for('避雷理想汽车', '25届校招生，入职时间一年零一个月。', ['理想汽车']), 'target')
        self.assertEqual(c.attribution_for('避雷理想汽车', '听说加班很多。', ['理想汽车']), 'uncertain')
        self.assertEqual(c.attribution_for('满帮与孩子王工作体验分享', '先说说满帮吧，我在那儿干了两年。', ['满帮集团']), 'uncertain')

    def test_v8_firsthand_duration_and_arrival_attribution_keeps_negatives_uncertain(self):
        self.assertEqual(c.attribution_for('万兴科技入职三个月', '三个月已经能够把公司的架构了解清楚了。', ['万兴科技集团股份有限公司', '万兴科技']), 'target')
        self.assertEqual(c.attribution_for('国家电网上岸一年了，说点小道消息', '入职电网行业已经满一年了。', ['中国电力科学研究院有限公司', '国家电网']), 'target')
        self.assertEqual(c.attribution_for('B站，夯到爆的实习体验', '来到b站实习，到目前还是感觉很幸福。', ['上海宽娱数码科技有限公司', '哔哩哔哩']), 'target')
        self.assertEqual(c.attribution_for('联影医疗工作讲究效率，讨论很有氛围', '来心心念念的联影医疗实习了。', ['上海联影医疗科技股份有限公司', '联影医疗']), 'target')
        for title, text, names in [
            ('想入职万兴科技三个月吗？', '准备入职万兴科技。', ['万兴科技']),
            ('对比万兴科技和腾讯入职三个月', '我在万兴科技工作了三个月。', ['万兴科技']),
            ('老铁的待遇确实不错', '从前公司离职后，顺利入职慢脚了。', ['小米', '小米集团']),
            ('打工人保险行业工作体验|职场体验', '保险公司内勤还算比较容易进去。', ['中国人寿保险股份有限公司', '中国人寿']),
            ('如果来到b站实习怎么样？', '听说来到b站实习不错。', ['哔哩哔哩']),
        ]:
            self.assertEqual(c.attribution_for(title, text, names), 'uncertain', title)

if __name__=='__main__': unittest.main()
