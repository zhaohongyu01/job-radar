import contextlib
import io
import datetime as dt
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
spec = importlib.util.spec_from_file_location('ci_collect', ROOT / 'scripts/ci_collect.py')
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)
import collect as c


def fixture():
    stamp = '2026-09-01T12:00:00+08:00'
    source = {'id': 'fixture', 'name': 'Fixture', 'url': 'https://example.com', 'status': 'ok',
              'last_attempt_at': stamp, 'last_success_at': stamp, 'parsed': 2, 'errors': []}
    html = '<div id="zoom">工作地点：济南<br>校园招聘2027届毕业生，财务和管理岗位。' + '具体岗位要求请核对。' * 12 + '</div>'
    first = c.parse_detail(html, {'url': 'https://example.com/1', 'title': '甲公司2027届校园招聘',
                                  'published_at': '2026-09-01', 'structured': {'companyName': '甲公司'}}, source)
    second = dict(first, id='abcdef01234567890123', source_url='https://example.com/2')
    jobs, _ = c.merge({}, [first, second], stamp)
    return {'jobs': jobs, 'sources': {'fixture': source}, 'last_run_at': stamp}


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.output = io.StringIO()
        self.enterContext(contextlib.redirect_stdout(self.output))
        self.enterContext(contextlib.redirect_stderr(self.output))
        summary_patch = patch.dict(c.os.environ, {'GITHUB_STEP_SUMMARY':''})
        summary_patch.start()
        self.addCleanup(summary_patch.stop)

    def test_merge_shards_keeps_baseline_and_requires_fresh_pack_sources(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            public, data, shards = root / 'public', root / 'data', root / 'shards'
            public.mkdir()
            data.mkdir()
            baseline = fixture()
            c.export_snapshot(baseline, public)
            ci.atomic_json(data / 'state.json', baseline)
            stamp = '2026-09-14T12:00:00+08:00'
            shard = json.loads(json.dumps(baseline))
            shard['last_run_at'] = stamp
            for source_id in c.source_pack_ids('finance'):
                shard['sources'][source_id] = {
                    'id': source_id, 'name': source_id, 'status': 'ok',
                    'last_attempt_at': stamp, 'last_success_at': stamp,
                    'parsed': 0, 'cached': 1, 'errors': [],
                }
            shard_dir = shards / 'collector-shard-finance'
            shard_dir.mkdir(parents=True)
            ci.atomic_json(shard_dir / 'state.json', shard)

            result = ci.merge_shards(public, data, shards, days=30, expected_shards=['finance'])
            self.assertEqual(result, 0)
            merged = ci.read_json(data / 'state.json')
            self.assertEqual(set(baseline['jobs']), set(merged['jobs']))
            self.assertTrue(all(source_id in merged['sources'] for source_id in c.source_pack_ids('finance')))
            self.assertTrue((data / 'ci-report.json').exists())

    def test_merge_shards_handles_nested_data_directory_artifact(self):
        """GitHub Actions v4 downloads artifact with preserved relative directory: collector-shard-pack/data/state.json"""
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            public, data, shards = root / 'public', root / 'data', root / 'shards'
            public.mkdir()
            data.mkdir()
            baseline = fixture()
            c.export_snapshot(baseline, public)
            ci.atomic_json(data / 'state.json', baseline)
            stamp = '2026-09-14T12:00:00+08:00'
            shard = json.loads(json.dumps(baseline))
            shard['last_run_at'] = stamp
            for source_id in c.source_pack_ids('finance'):
                shard['sources'][source_id] = {
                    'id': source_id, 'name': source_id, 'status': 'ok',
                    'last_attempt_at': stamp, 'last_success_at': stamp,
                    'parsed': 0, 'cached': 1, 'errors': [],
                }
            # Note the nested 'data' directory created by GitHub download-artifact v4:
            shard_data_dir = shards / 'collector-shard-finance' / 'data'
            shard_data_dir.mkdir(parents=True)
            ci.atomic_json(shard_data_dir / 'state.json', shard)

            result = ci.merge_shards(public, data, shards, days=30, expected_shards=['finance'])
            self.assertEqual(result, 0)
            merged = ci.read_json(data / 'state.json')
            self.assertEqual(set(baseline['jobs']), set(merged['jobs']))
            self.assertTrue(all(source_id in merged['sources'] for source_id in c.source_pack_ids('finance')))


    def test_cold_start_recovers_full_details_reposts_and_history(self):
        with TemporaryDirectory() as tmp:
            public, data = Path(tmp) / 'public', Path(tmp) / 'data'
            public.mkdir()
            state = fixture()
            snapshot = c.export_snapshot(state, public)
            self.assertEqual(len(snapshot['jobs']), 1)
            ci.prepare(public, data, '')
            restored = ci.read_json(data / 'state.json')
            self.assertEqual(set(restored['jobs']), set(state['jobs']))
            self.assertEqual({j['source_url'] for j in restored['jobs'].values()}, {'https://example.com/1', 'https://example.com/2'})
            self.assertEqual(restored['last_run_at'], state['last_run_at'])
            self.assertEqual({j['last_verified_at'] for j in restored['jobs'].values()}, {state['last_run_at']})
            again = c.export_snapshot(restored, public)
            self.assertEqual(again['raw_records'], 2)
            self.assertEqual(len(again['jobs']), 1)

    def test_nested_reposts_keep_all_identities_without_raw_html(self):
        state = fixture()
        template = next(iter(state['jobs'].values()))
        rows = {}
        for i in range(3):
            jid = f'{i:020x}'
            row = dict(template, id=jid, title='甲公司招聘' if not i else '甲公司2027届招聘简章',
                       company='甲公司', graduation_years=[] if not i else ['2027'],
                       source_url=f'https://example.com/{i}', source_id='qdu-announcements',
                       source_name='青岛大学', body='工作地点：济南。校园招聘，财务和管理岗位。' * 8,
                       structured={'gonggaoContent':'<p>重复正文</p>', 'companyname':'甲公司'})
            if i == 2:
                row.update(source_id='jobsdufe-announcements', source_name='山东财经大学')
            rows[jid] = row
        state['jobs'] = rows
        with TemporaryDirectory() as tmp:
            public = Path(tmp)
            snapshot = c.export_snapshot(state, public)
            self.assertEqual(len(snapshot['jobs']), 1)
            self.assertEqual(len(snapshot['jobs'][0]['duplicate_ids']), 2)
            raw = (public / snapshot['detail_shards']['00'].lstrip('/')).read_text(encoding='utf-8')
            self.assertNotIn('gonggaoContent', raw)
            self.assertIn('gonggaoContent', rows['0'*20]['structured'])
            restored = ci.snapshot_state(snapshot, lambda path: ci.read_json(public / path.lstrip('/')))
        self.assertEqual(rows.keys(), restored['jobs'].keys())
        for jid, row in rows.items():
            recovered = restored['jobs'][jid]
            self.assertEqual(recovered['source_url'], row['source_url'])
            self.assertEqual(recovered['body'], row['body'])
            self.assertEqual(recovered['structured']['companyname'], '甲公司')

    def test_only_oversized_detail_buckets_split_and_round_trip(self):
        state = fixture()
        template = next(iter(state['jobs'].values()))
        ids = ['aa12', 'aa13', 'bb01']
        state['jobs'] = {key: dict(template, id=key, title=key, company=key, kind='具体岗位',
                                  body='岗位要求' * 800, source_url=f'https://example.com/{key}')
                         for key in ids}
        with TemporaryDirectory() as tmp, patch('snapshot_assets.DETAIL_TARGET_BYTES', 30000):
            public = Path(tmp)
            snapshot = c.export_snapshot(state, public)
            self.assertEqual(set(snapshot['detail_shards']), {'aa12', 'aa13', 'bb'})
            restored = ci.snapshot_state(snapshot, lambda path: ci.read_json(public / path.lstrip('/')))
            self.assertEqual(set(restored['jobs']), set(ids))

    def test_snapshot_restore_fidelity_preserves_duplicate_facts(self):
        with TemporaryDirectory() as tmp:
            public, data = Path(tmp) / 'public', Path(tmp) / 'data'
            public.mkdir()
            stamp = '2026-09-01T12:00:00+08:00'
            source = {'id': 'fixture', 'name': 'Fixture', 'url': 'https://example.com', 'status': 'ok',
                      'last_attempt_at': stamp, 'last_success_at': stamp, 'parsed': 2, 'errors': []}
            master = {
                'id': '11000000000000000000',
                'title': '某集团2027届校园招聘',
                'company': '某大型集团',
                'kind': '招聘公告',
                'types': ['校招'],
                'graduation_years': ['2027'],
                'published_at': '2026-09-01',
                'cities': ['北京'],
                'location_evidence': ['工作地点：北京'],
                'education': '硕士及以上',
                'deadline': '2026-11-30',
                'source_id': 'fixture',
                'source_name': '总公司招聘网',
                'source_url': 'https://example.com/master',
                'provenance': '公开原始来源',
                'first_seen_at': '2026-09-01T10:00:00+08:00',
                'last_verified_at': stamp,
                'body': '总公司招聘正文' * 20,
            }
            duplicate = {
                'id': '22000000000000000000',
                'title': '某集团山东分部2027校招',
                'company': '某大型集团',
                'kind': '招聘公告',
                'types': ['校招'],
                'graduation_years': ['2027'],
                'published_at': '2026-09-02',
                'cities': ['济南'],
                'location_evidence': ['工作地点：济南'],
                'education': '本科及以上',
                'deadline': '2026-10-15',
                'position_count': 5,
                'source_id': 'fixture',
                'source_name': '山大就业网',
                'source_url': 'https://example.com/sdu',
                'provenance': '公开原始来源',
                'first_seen_at': '2026-09-02T10:00:00+08:00',
                'last_verified_at': stamp,
                'body': '分部招聘正文' * 20,
            }
            state = {'jobs': {master['id']: master, duplicate['id']: duplicate},
                     'sources': {'fixture': source}, 'last_run_at': stamp}
            snapshot = c.export_snapshot(state, public)
            self.assertEqual(len(snapshot['jobs']), 1)
            self.assertIn(duplicate['id'], snapshot['jobs'][0]['duplicate_ids'])

            ci.prepare(public, data, '')
            restored = ci.read_json(data / 'state.json')
            self.assertEqual(len(restored['jobs']), 2)

            restored_dup = restored['jobs'][duplicate['id']]
            self.assertEqual(restored_dup['title'], '某集团山东分部2027校招')
            self.assertEqual(restored_dup['cities'], ['济南'])
            self.assertEqual(restored_dup['education'], '本科及以上')
            self.assertEqual(restored_dup['deadline'], '2026-10-15')
            self.assertEqual(restored_dup['position_count'], 5)
            self.assertEqual(restored_dup['source_url'], 'https://example.com/sdu')

    def test_cache_union_keeps_newer_facts_and_additional_jobs(self):
        before = fixture()
        newer = json.loads(json.dumps(before))
        identifier = next(iter(newer['jobs']))
        newer['jobs'][identifier].update(last_verified_at='2026-09-02T12:00:00+08:00', title='延期公告')
        newer['jobs']['extra'] = dict(newer['jobs'][identifier], id='extra')
        combined = ci.combine_states(before, newer)
        self.assertEqual(len(combined['jobs']), 3)
        self.assertEqual(combined['jobs'][identifier]['title'], '延期公告')

    def test_bad_asset_path_and_missing_repost_are_rejected(self):
        snapshot = {'schema_version': 2, 'jobs': [{'id': 'aa'}], 'sources': [],
                    'detail_shards': {'aa': '/../data/state.json'}}
        with self.assertRaisesRegex(ValueError, 'asset path'):
            ci.snapshot_state(snapshot, lambda _: self.fail('unsafe read'))
        with TemporaryDirectory() as tmp:
            public = Path(tmp)
            snapshot = c.export_snapshot(fixture(), public)
            def missing_repost(path):
                payload = ci.read_json(public / path.lstrip('/'))
                next(iter(payload['jobs'].values()))['duplicate_ids'] = []
                return payload
            with self.assertRaisesRegex(ValueError, 'Repost'):
                ci.snapshot_state(snapshot, missing_repost)

    def test_partial_is_allowed_only_after_fresh_complete_publication(self):
        state = fixture()
        started = dt.datetime.fromisoformat(state['last_run_at'])
        with TemporaryDirectory() as tmp:
            snapshot = c.export_snapshot(state, Path(tmp))
            self.assertEqual(len(ci.validate_result(2, state, snapshot, state['jobs'], started)), 1)
            with self.assertRaisesRegex(ValueError, 'crashed'):
                ci.validate_result(1, state, snapshot, state['jobs'], started)
            with self.assertRaisesRegex(ValueError, 'fresh snapshot'):
                ci.validate_result(2, state, snapshot, state['jobs'], started + dt.timedelta(seconds=1))
            with self.assertRaisesRegex(ValueError, 'Historical'):
                ci.validate_result(2, state, snapshot, ['lost-job'], started)
            bad = dict(snapshot, jobs=[dict(snapshot['jobs'][0], duplicate_ids=[])])
            with self.assertRaisesRegex(ValueError, 'Historical'):
                ci.validate_result(2, state, bad, state['jobs'], started)
            state['sources']['fixture'].update(status='failed', parsed=0, cached=0)
            with self.assertRaisesRegex(ValueError, 'No source'):
                ci.validate_result(2, state, snapshot, state['jobs'], started)

    @patch.dict(c.os.environ, {'GITHUB_STEP_SUMMARY': ''})
    def test_wrapper_converts_partial_to_success_and_writes_diagnostics(self):
        with TemporaryDirectory() as tmp:
            public, data = Path(tmp) / 'public', Path(tmp) / 'data'
            public.mkdir()
            state = fixture()
            c.export_snapshot(state, public)
            ci.prepare(public, data, '')
            args = SimpleNamespace(public_dir=public, data_dir=data, pages=5, days=14, refresh_hours=72, sources='fixture')
            def partial_run(definition, prior, args, budget):
                stamp = dt.datetime.now(c.TZ).replace(microsecond=0).isoformat()
                state['last_run_at'] = stamp
                state['sources']['fixture'].update(last_attempt_at=stamp, status='partial', errors=[{'reason': 'public pagination limit', 'url': 'https://example.com'}])
                for job in state['jobs'].values():
                    job['last_verified_at'] = stamp
                return state
            original_snapshot = (public/'jobs.json').read_bytes()
            with patch.object(ci, 'SOURCES', [state['sources']['fixture']]), patch.object(ci, 'run_source', side_effect=partial_run):
                ci.collect(args)
            report = ci.read_json(data / 'ci-report.json')
            self.assertFalse(report['deployment_blocked'])
            self.assertEqual(report['records'], 2)
            self.assertEqual((public/'jobs.json').read_bytes(), original_snapshot)
            self.assertEqual(ci.read_json(data/'state.json')['delta_version'], 1)


    def test_combine_states_prioritizes_raw_cache_over_online_snapshot_on_equal_timestamp(self):
        timestamp = '2026-09-14T12:00:00+08:00'
        git_state = {'jobs': {'j1': {'id': 'j1', 'title': 'Git版本', 'fingerprint': 'fp1', 'last_verified_at': timestamp}}, 'sources': {}, 'last_run_at': timestamp, 'priority': 1}
        raw_cache = {'jobs': {'j1': {'id': 'j1', 'title': '真实缓存版本', 'fingerprint': 'fp2', 'last_verified_at': timestamp}}, 'sources': {}, 'last_run_at': timestamp, 'priority': 2}
        online_snapshot = {'jobs': {'j1': {'id': 'j1', 'title': '线上有损快照', 'fingerprint': 'fp3', 'last_verified_at': timestamp}}, 'sources': {}, 'last_run_at': timestamp, 'priority': 1}
        
        combined = ci.combine_states(git_state, raw_cache, online_snapshot)
        self.assertEqual(combined['jobs']['j1']['title'], '真实缓存版本')
        self.assertEqual(combined['jobs']['j1']['fingerprint'], 'fp2')

    def test_snapshot_state_restores_primary_facts_and_copy_identities(self):
        with TemporaryDirectory() as tmp:
            public = Path(tmp)
            id1 = 'a1' + '0' * 18
            id2 = 'b2' + '0' * 18
            primary_job = {
                'id': id1, 'identity': 'offerjack:101', 'title': '科技公司校招',
                'company': '某科技集团', 'source_id': 'offerjack', 'source_name': 'OfferJack',
                'source_url': 'https://offerjack.example.com/1',
                'published_at': '2026-09-01', 'cities': ['北京'],
                'location_evidence': ['北京'], 'education': '硕士',
                'deadline': None, 'deadline_evidence': None, 'deadline_precision': None,
                'types': ['校招'], 'graduation_years': ['2026'],
                'positions': [{'name': '算法研发', 'city': '北京'}], 'position_count': 1,
                'sample_positions': ['算法研发'], 'majors': ['计算机'],
                'application_url': None,
                'body': '科技公司校招，工作地点北京。', 'excerpt': '科技公司校招',
                'last_verified_at': '2026-09-14T10:00:00+08:00',
                'fingerprint': 'fp_primary',
            }
            duplicate_job = {
                'id': id2, 'identity': 'upc:202', 'title': '科技公司校招（海大站）',
                'company': '某科技集团', 'source_id': 'upc', 'source_name': '中国石油大学',
                'source_url': 'https://upc.example.com/2',
                'published_at': '2026-09-02', 'cities': ['青岛'],
                'location_evidence': ['青岛'], 'education': '本科',
                'deadline': '2026-10-05', 'deadline_evidence': '10月5日截止', 'deadline_precision': 'day',
                'types': ['校招'], 'graduation_years': ['2026'],
                'positions': [{'name': '测试开发', 'city': '青岛'}], 'position_count': 1,
                'sample_positions': ['测试开发'], 'majors': ['自动化'],
                'application_url': 'https://apply2.example.com',
                'body': '科技公司校招，工作地点青岛。', 'excerpt': '科技公司校招',
                'last_verified_at': '2026-09-14T10:00:00+08:00',
                'fingerprint': 'fp_dup',
            }
            state = {
                'jobs': {id1: primary_job, id2: duplicate_job},
                'sources': {
                    'offerjack': {'id': 'offerjack', 'name': 'OfferJack', 'last_attempt_at': '2026-09-14T10:00:00+08:00'},
                    'upc': {'id': 'upc', 'name': '中国石油大学', 'last_attempt_at': '2026-09-14T10:00:00+08:00'}
                },
                'last_run_at': '2026-09-14T10:00:00+08:00'
            }
            snapshot = c.export_snapshot(state, public)
            self.assertEqual(len(snapshot['jobs']), 1)
            
            def load_asset(path):
                return ci.read_json(public / path.lstrip('/'))
            restored = ci.snapshot_state(snapshot, load_asset)
            self.assertEqual(len(restored['jobs']), 2)
            
            restored_p1 = restored['jobs'][id1]
            self.assertEqual(restored_p1['identity'], 'offerjack:101')
            self.assertEqual(restored_p1['cities'], ['北京'])
            self.assertEqual(len(restored_p1['positions']), 1)
            self.assertEqual(restored_p1['positions'][0]['name'], '算法研发')
            self.assertIsNone(restored_p1['deadline'])
            self.assertIsNone(restored_p1['application_url'])
            
            restored_p2 = restored['jobs'][id2]
            self.assertEqual(restored_p2['identity'], 'upc:202')
            self.assertEqual(restored_p2['cities'], ['青岛'])
            self.assertEqual(len(restored_p2['positions']), 1)
            self.assertEqual(restored_p2['positions'][0]['name'], '测试开发')

    def test_collect_script_accepts_all_ci_collect_arguments(self):
        cmd = [
            sys.executable,
            str(ci.ROOT / 'scripts/collect.py'),
            '--help',
        ]
        out = ci.subprocess.check_output(cmd, text=True)
        self.assertIn('--detail-timeout', out)
        self.assertIn('--detail-retries', out)
        self.assertIn('--detail-failure-limit', out)
        self.assertIn('--sdei-group', out)
        self.assertIn('--deep-scan', out)
        self.assertIn('--force-positions', out)
        self.assertIn('--drain-queue-only', out)
        self.assertIn('--sdei-session-dir', out)

    def test_validate_result_accepts_deferred_and_blocked_sources(self):
        started = dt.datetime(2026, 9, 15, 10, 0, 0, tzinfo=c.TZ)
        stamp = started.isoformat()
        state = {
            'jobs': {'job1': {'id': 'job1', 'source_id': 'sdut-announcements'}},
            'sources': {
                'sdut-announcements': {
                    'id': 'sdut-announcements', 'name': '山东理工大学', 'status': 'deferred',
                    'last_attempt_at': stamp, 'parsed': 0, 'cached': 0, 'errors': []
                },
                'ujn-announcements': {
                    'id': 'ujn-announcements', 'name': '济南大学', 'status': 'blocked',
                    'last_attempt_at': stamp, 'parsed': 0, 'cached': 0, 'errors': []
                }
            },
            'last_run_at': stamp
        }
        snapshot = {
            'jobs': [{'id': 'job1'}],
            'generated_at': stamp
        }
        baseline_ids = ['job1']
        # Should not raise ValueError
        attempted = ci.validate_result(0, state, snapshot, baseline_ids, started)
        self.assertEqual(len(attempted), 2)

    def test_write_report_isolates_shard_sources_when_source_filter_specified(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            state = {
                'jobs': {'j1': {'id': 'j1'}},
                'sources': {
                    's1': {'id': 's1', 'name': '源1', 'status': 'ok'},
                    's2': {'id': 's2', 'name': '源2', 'status': 'failed'},
                },
            }
            ci.write_report(data, 0, state, source_filter={'s1'}, pack_name='test-pack')
            report = ci.read_json(data / 'ci-report.json')
            self.assertEqual(len(report['sources']), 1)
            self.assertEqual(report['sources'][0]['id'], 's1')

    def test_ci_collect_shared_host_cooling(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            blocked_time = (dt.datetime.now(c.TZ) + dt.timedelta(hours=2)).isoformat(timespec='seconds')
            baseline = {
                'jobs': {},
                'sources': {
                    'jobsdufe-announcements': {'id': 'jobsdufe-announcements', 'status': 'blocked', 'blocked_until': blocked_time}
                },
                'pending': {},
                'last_run_at': '2026-09-14T12:00:00+08:00'
            }
            ci.atomic_json(data / 'state.json', baseline)
            args = SimpleNamespace(
                data_dir=data, sources='ujn-announcements', source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=100, source_budget=10
            )
            with patch.object(ci, 'run_source') as mock_run:
                ci.collect(args)
                mock_run.assert_not_called()
            state = ci.read_json(data / 'state.json')
            self.assertEqual(state['sources']['ujn-announcements']['status'], 'blocked')
            self.assertEqual(state['sources']['ujn-announcements']['blocked_until'], blocked_time)

    def test_ci_collect_positions_fallback_when_stale(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            now = dt.datetime.now(c.TZ)
            recent_time = now.isoformat(timespec='seconds')
            stale_time = (now - dt.timedelta(days=5)).isoformat(timespec='seconds')
            baseline = {
                'jobs': {},
                'sources': {
                    'jobsdufe-announcements': {'id': 'jobsdufe-announcements', 'status': 'ok', 'last_success_at': recent_time},
                    'jobsdufe-positions': {'id': 'jobsdufe-positions', 'status': 'ok', 'last_success_at': stale_time}
                },
                'pending': {},
                'last_run_at': recent_time
            }
            ci.atomic_json(data / 'state.json', baseline)
            args = SimpleNamespace(
                data_dir=data, sources='jobsdufe-announcements,jobsdufe-positions', source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=100, source_budget=10,
                deep_scan=False, force_positions=False
            )
            run_called = []
            def fake_run_source(defn, prior, a, budget):
                run_called.append(defn['id'])
                return {'jobs': {}, 'sources': {defn['id']: {'id': defn['id'], 'name': defn['name'], 'status': 'ok', 'last_success_at': recent_time,
                                                             'last_attempt_at': recent_time, 'pages': 1, 'discovered': 0,
                                                             'parsed': 0, 'cached': 0, 'probed': 0, 'detail_attempted': 0,
                                                             'detail_failed': 0, 'detail_skipped': 0, 'errors': [],
                                                             'coverage': 'ok'}},
                        'pending': {}, 'last_run_at': recent_time}
            with patch.object(ci, 'run_source', side_effect=fake_run_source), \
                 patch.object(c, 'get_active_sdei_schools', return_value=({'jobsdufe'}, 1)):
                ci.collect(args)
            # jobsdufe-positions should have been called because its last_success_at is stale (>72h)
            self.assertIn('jobsdufe-positions', run_called)

    def test_ci_collect_source_priority_and_last_list_read_at(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            now = dt.datetime.now(c.TZ)
            past_iso = (now - dt.timedelta(days=2)).isoformat(timespec='seconds')
            baseline = {
                'jobs': {},
                'sources': {
                    'sdei-news': {'id': 'sdei-news', 'status': 'ok', 'last_list_read_at': past_iso},
                    'upc': {'id': 'upc', 'status': 'ok'}  # No last_list_read_at, should be prioritized!
                },
                'pending': {},
                'last_run_at': past_iso
            }
            ci.atomic_json(data / 'state.json', baseline)
            args = SimpleNamespace(
                data_dir=data, sources='sdei-news,upc', source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=100, source_budget=10,
                deep_scan=False, force_positions=False
            )
            order = []
            def fake_run_source(defn, prior, a, budget):
                order.append(defn['id'])
                pages = 1 if defn['id'] == 'upc' else 0
                return {'jobs': {}, 'sources': {defn['id']: {'id': defn['id'], 'name': defn['name'], 'status': 'ok',
                                                             'pages': pages, 'errors': []}},
                        'pending': {}, 'last_run_at': past_iso}
            with patch.object(ci, 'run_source', side_effect=fake_run_source):
                ci.collect(args)

            # upc had no last_list_read_at, so it was prioritized over sdei-news
            self.assertEqual(order, ['upc', 'sdei-news'])
            state = ci.read_json(data / 'state.json')
            # upc read pages=1, so last_list_read_at is updated to now
            self.assertIn('last_list_read_at', state['sources']['upc'])
            # sdei-news had pages=0, so its last_list_read_at remains past_iso
            self.assertEqual(state['sources']['sdei-news']['last_list_read_at'], past_iso)

    def test_failed_list_backoff_preserves_execution_and_read_times(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            stamp = (dt.datetime.now(c.TZ) - dt.timedelta(days=2)).isoformat(timespec='seconds')
            ci.atomic_json(data / 'state.json', {
                'jobs': {}, 'pending': {}, 'last_run_at': stamp,
                'sources': {'jobsdufe-announcements': {
                    'id': 'jobsdufe-announcements', 'last_list_read_at': stamp}}})
            args = SimpleNamespace(data_dir=data, sources='jobsdufe-announcements', source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=100, source_budget=10,
                deep_scan=False, force_positions=False)
            def fail(defn, prior, a, budget):
                return dict(prior, sources={defn['id']: {
                    **defn, 'status': 'failed', 'pages': 0, 'errors': [{'reason': 'mock timeout'}]}})
            with patch.object(ci, 'run_source', side_effect=fail) as worker:
                ci.collect(args)
                ci.collect(args)
                failed = ci.read_json(data / 'state.json')['sources']['jobsdufe-announcements']
                self.assertEqual(failed['consecutive_list_failures'], 2)
                self.assertGreater(dt.datetime.fromisoformat(failed['source_retry_after']), dt.datetime.now(c.TZ))
                ci.collect(args)
                self.assertEqual(worker.call_count, 2)
            skipped = ci.read_json(data / 'state.json')['sources']['jobsdufe-announcements']
            self.assertEqual(skipped['status'], 'backoff')
            self.assertEqual(skipped['last_list_read_at'], stamp)
            self.assertEqual(skipped['last_execution_at'], failed['last_execution_at'])
            self.assertEqual(skipped['consecutive_list_failures'], 2)
            self.assertTrue(skipped.get('errors'))
            self.assertIn('退避', skipped.get('coverage_warning') or '')

    def test_failed_source_rotates_behind_unexecuted_sources(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            now = dt.datetime.now(c.TZ)
            old_time = (now - dt.timedelta(days=3)).isoformat(timespec='seconds')
            recent_exec = (now - dt.timedelta(minutes=10)).isoformat(timespec='seconds')
            mid_read = (now - dt.timedelta(days=1)).isoformat(timespec='seconds')
            baseline = {
                'jobs': {},
                'sources': {
                    'sdei-news': {
                        'id': 'sdei-news', 'last_list_read_at': old_time,
                        'last_execution_at': recent_exec, 'consecutive_list_failures': 1
                    },
                    'upc': {
                        'id': 'upc', 'last_list_read_at': mid_read, 'consecutive_list_failures': 0
                    }
                },
                'pending': {},
                'last_run_at': recent_exec
            }
            ci.atomic_json(data / 'state.json', baseline)
            args = SimpleNamespace(
                data_dir=data, sources='sdei-news,upc', source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=100, source_budget=10,
                deep_scan=False, force_positions=False
            )
            order = []
            def fake_run(defn, prior, a, budget):
                order.append(defn['id'])
                return dict(prior, sources={defn['id']: {**defn, 'status': 'ok', 'pages': 1, 'errors': []}})
            with patch.object(ci, 'run_source', side_effect=fake_run):
                ci.collect(args)
            self.assertEqual(order, ['upc', 'sdei-news'])

    def test_ci_collect_talks_priority_and_180s_budget_deferral(self):
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            now = dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            baseline = {
                'jobs': {},
                'sources': {},
                'pending': {},
                'last_run_at': now
            }
            ci.atomic_json(data / 'state.json', baseline)
            talk_sources = [s for s in ci.SOURCES if s.get('adapter') == 'sdei' and s.get('channel') == 'talks'][:7]
            sources_str = ','.join(s['id'] for s in talk_sources) + ',jobsdufe-announcements'
            args = SimpleNamespace(
                data_dir=data, sources=sources_str, source_pack='',
                pages=1, days=30, refresh_hours=24, shard_budget=1500, source_budget=120,
                deep_scan=False, force_positions=False
            )
            executed = []
            fake_clock = [1000.0]
            def fake_time():
                return fake_clock[0]

            def fake_run_source(defn, prior, a, budget):
                executed.append(defn['id'])
                if defn.get('channel') == 'talks':
                    self.assertEqual(budget, 30.0)
                    fake_clock[0] += budget
                else:
                    self.assertEqual(budget, 120.0)
                return {'jobs': {}, 'sources': {defn['id']: {'id': defn['id'], 'name': defn['name'], 'status': 'ok',
                                                             'pages': 1, 'errors': []}},
                        'pending': {}, 'last_run_at': now}

            with patch.object(ci.time, 'monotonic', side_effect=fake_time), \
                 patch.object(ci.collector, 'get_active_sdei_schools', return_value=({s['school'] for s in talk_sources}, 0)), \
                 patch.object(ci, 'run_source', side_effect=fake_run_source):
                ci.collect(args)

            self.assertEqual(len(executed), 7)
            self.assertTrue(all(identifier.endswith('-talks') for identifier in executed[:6]))
            self.assertEqual(executed[-1], 'jobsdufe-announcements')
            self.assertEqual(fake_clock[0], 1180.0)

            state = ci.read_json(data / 'state.json')
            skipped = {s['id'] for s in talk_sources} - set(executed)
            self.assertEqual(len(skipped), 1)
            ujn_status = state['sources'][skipped.pop()]
            self.assertEqual(ujn_status['status'], 'deferred')
            self.assertIn('180秒预算', ujn_status['coverage'])
            self.assertEqual(ujn_status['errors'], [])


    def test_recover_source_records_queue_deltas_and_oldest_pending(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sid = 'jobsdufe-positions'
            source = next(s for s in ci.SOURCES if s['id'] == sid)
            prior_pending = [
                {'url': 'https://example.test/p/1', 'title': '岗位1', 'detail_queued_at': '2026-11-20T08:00:00+08:00'},
                {'url': 'https://example.test/p/2', 'title': '岗位2', 'detail_queued_at': '2026-11-25T08:00:00+08:00'},
            ]
            checkpoint_pending = prior_pending + [
                {'url': 'https://example.test/p/3', 'title': '岗位3', 'detail_queued_at': '2026-12-01T08:00:00+08:00'},
            ]
            ci.atomic_json(directory / 'checkpoint.json', {
                'run_at': '2026-12-01T10:00:00+08:00',
                'source': dict(source, pages=1),
                'pending': checkpoint_pending,
            })
            done_job = {'id': 'j1', 'source_id': sid, 'source_url': 'https://example.test/p/1', 'title': '岗位1'}
            (directory / 'progress.jsonl').write_text(
                json.dumps({'url': 'https://example.test/p/1', 'job': done_job, 'verified': True}, ensure_ascii=False) + '\n',
                encoding='utf-8',
            )
            prior = {'jobs': {}, 'sources': {}, 'pending': {sid: prior_pending}, 'last_run_at': '2026-12-01T09:00:00+08:00'}
            ci.atomic_json(directory / 'state.json', prior)
            recovered = ci.recover_source(directory, source, prior, '2026-12-01T10:00:00+08:00', -1, True)
            st = recovered['sources'][sid]
            self.assertEqual(st['pending_before'], 2)
            self.assertEqual(st['pending_added'], 1)
            self.assertEqual(st['pending_drained'], 1)
            self.assertEqual(st['pending_details'], 2)
            self.assertEqual(st['oldest_pending_at'], '2026-11-25T08:00:00+08:00')

    def test_ci_collect_nas_ignores_stale_cloud_cooldown_on_scu_talks(self):
        import os
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            future_blocked = (dt.datetime.now(ci.TZ) + dt.timedelta(hours=3)).isoformat(timespec='seconds')
            now = dt.datetime.now(ci.TZ).isoformat(timespec='seconds')
            ci.atomic_json(directory / 'state.json', {
                'jobs': {},
                'sources': {
                    'scu-talks': {
                        'id': 'scu-talks',
                        'status': 'blocked',
                        'blocked_until': future_blocked,
                    },
                },
                'pending': {},
                'last_run_at': now,
            })
            called = []

            def fake_run_source(source, prior, args, budget):
                called.append(source['id'])
                return {
                    'jobs': {},
                    'sources': {source['id']: dict(source, status='ok', pages=1, parsed=0, cached=0, errors=[], list_complete=True, last_attempt_at=now, last_success_at=now)},
                    'pending': {source['id']: []},
                    'last_run_at': now,
                }

            args = SimpleNamespace(
                data_dir=directory, sources='scu-talks', source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False,
            )
            with patch.dict(os.environ, {'JOB_RADAR_RUNNER': 'nas'}), patch.object(ci, 'run_source', side_effect=fake_run_source):
                ci.collect(args)
            self.assertEqual(called, ['scu-talks'])
            saved = ci.read_json(directory / 'state.json')
            self.assertEqual(saved['sources']['scu-talks']['status'], 'ok')

    def test_recover_source_preserves_expired_pruned_from_checkpoint(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sid = 'jobsdufe-positions'
            source = next(s for s in ci.SOURCES if s['id'] == sid)
            prior_pending = [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/{i}',
                    'title': f'测试岗位{i}',
                    'published_at': '2026-11-20',
                    'detail_queued_at': '2026-11-20T08:00:00+08:00',
                }
                for i in range(1, 6)
            ]
            # Items 1 & 2 pruned as expired before detail fetches; item 3 verified; items 4 & 5 still pending at timeout
            ci.atomic_json(directory / 'checkpoint.json', {
                'run_at': '2026-12-03T09:00:00+08:00',
                'source': dict(source, pages=0, drain_queue_only=True),
                'pending': prior_pending[2:],
                'expired_pruned_urls': [prior_pending[0]['url'], prior_pending[1]['url']],
            })
            done_job = {'id': 'j3', 'source_id': sid, 'source_url': prior_pending[2]['url'], 'title': '岗位3'}
            (directory / 'progress.jsonl').write_text(
                json.dumps({'url': prior_pending[2]['url'], 'job': done_job, 'verified': True}, ensure_ascii=False) + '\n',
                encoding='utf-8',
            )
            prior = {'jobs': {}, 'sources': {}, 'pending': {sid: prior_pending}, 'last_run_at': '2026-12-03T08:00:00+08:00'}
            ci.atomic_json(directory / 'state.json', prior)
            recovered = ci.recover_source(directory, source, prior, '2026-12-03T09:00:00+08:00', -1, True)
            st = recovered['sources'][sid]
            self.assertEqual(st['status'], 'partial')
            self.assertEqual(st['pending_before'], 5)
            self.assertEqual(st['pending_completed'], 1)
            self.assertEqual(st['pending_completed_fetched'], 1)
            self.assertEqual(st['pending_completed_reused'], 0)
            self.assertEqual(st['pending_expired_pruned'], 2)
            self.assertEqual(st['pending_drained'], 3)
            self.assertEqual(st['pending_details'], 2)

    def test_ci_collect_drain_queue_only_caps_budget_at_60s_and_combines_round_deltas(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sid = 'jobsdufe-positions'
            now = dt.datetime.now(ci.TZ).isoformat(timespec='seconds')
            prior_pending = [
                {'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/{i}', 'detail_queued_at': '2026-11-20T08:00:00+08:00'}
                for i in range(45)
            ]
            ci.atomic_json(directory / 'state.json', {
                'jobs': {},
                'sources': {},
                'pending': {sid: prior_pending},
                'last_run_at': now,
            })
            invocations = []

            def fake_run_source(source, prior, args, budget):
                invocations.append((args.head_only, getattr(args, 'drain_queue_only', False), budget, bool(getattr(args, 'sdei_session_dir', ''))))
                if args.head_only:
                    added = prior_pending + [
                        {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/new-1', 'detail_queued_at': now},
                        {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/new-2', 'detail_queued_at': now},
                    ]
                    return {
                        'jobs': {},
                        'sources': {sid: dict(source, status='ok', pages=1, parsed=1, cached=0, errors=[], last_attempt_at=now, last_success_at=now, head_scan_at=now, pending_before=45, pending_added=2, pending_completed=0, pending_completed_fetched=0, pending_completed_reused=0, pending_expired_pruned=0, pending_drained=0, pending_details=47)},
                        'pending': {sid: added},
                        'last_run_at': now,
                    }
                # Backfill drain turn: completes 10, prunes 5 expired -> 32 left
                left = prior['pending'][sid][15:]
                return {
                    'jobs': {},
                    'sources': {sid: dict(source, status='partial', pages=0, parsed=10, cached=0, errors=[], last_attempt_at=now, last_success_at=now, pending_before=47, pending_added=0, pending_completed=10, pending_completed_fetched=10, pending_completed_reused=0, pending_expired_pruned=5, pending_drained=15, pending_details=len(left))},
                    'pending': {sid: left},
                    'last_run_at': now,
                }

            args = SimpleNamespace(
                data_dir=directory, sources=sid, source_pack='',
                freshness_first=True, shard_budget=1200, source_budget=90, deep_scan=False, refresh_hours=72,
            )
            with patch.object(ci, 'run_source', side_effect=fake_run_source):
                ci.collect(args)

            self.assertEqual(len(invocations), 2)
            # 1st call: head_only=True, drain_queue_only=False, shared session dir passed
            self.assertEqual(invocations[0][0], True)
            self.assertEqual(invocations[0][1], False)
            self.assertEqual(invocations[0][3], True)
            # 2nd call: head_only=False, drain_queue_only=True, budget capped to <= 60s
            self.assertEqual(invocations[1][0], False)
            self.assertEqual(invocations[1][1], True)
            self.assertLessEqual(invocations[1][2], 60.0)

            saved = ci.read_json(directory / 'state.json')
            st = saved['sources'][sid]
            self.assertEqual(st['backfill_mode'], 'drain_queue_only')
            self.assertEqual(st['pending_before'], 45)
            self.assertEqual(st['pending_added'], 2)
            self.assertEqual(st['pending_completed'], 10)
            self.assertEqual(st['pending_completed_fetched'], 10)
            self.assertEqual(st['pending_completed_reused'], 0)
            self.assertEqual(st['pending_expired_pruned'], 5)
            self.assertEqual(st['pending_details'], 32)
            # Temp session directory must be cleaned up after collect() finishes
            self.assertFalse(any(p.name.startswith('sdei-session-') for p in directory.iterdir()))

    def test_estimate_sdei_comid_reuse_preview_reports_hits_and_skips_conflicts(self):
        now = dt.datetime(2026, 12, 3, 9, 0, 0, tzinfo=ci.TZ)
        fresh_ts = '2026-12-02T12:00:00+08:00'
        stale_ts = '2026-11-28T12:00:00+08:00'
        baseline = {
            'jobs': {
                # Fresh real-fetched comid 55893 at sdfmu -> valid cross-school match for jobsdufe & qlu
                'v1': {
                    'id': 'v1', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/55893',
                    'company': '测试科技', 'title': '测试科技 · 研发工程师',
                    'cities': ['济南'], 'deadline': '2027-02-28',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '测试科技', 'jobsort2': '研发工程师', 'endtime': '2027-02-28'},
                },
                # Stale (>72h) comid 55894 -> must NOT hit
                'v2': {
                    'id': 'v2', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/55894',
                    'company': '旧企业', 'title': '旧企业 · 会计',
                    'cities': ['济南'], 'deadline': '2027-02-28',
                    'detail_verification': 'verified', 'detail_verified_at': stale_ts,
                    'structured': {'companyName': '旧企业', 'jobsort2': '会计', 'endtime': '2027-02-28'},
                },
                # Already-reused record comid 55895 -> must NOT chain-reuse
                'v3': {
                    'id': 'v3', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/55895',
                    'company': '链式企业', 'title': '链式企业 · 销售',
                    'cities': ['青岛'], 'deadline': '2027-02-28',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'detail_source_mode': 'reused',
                    'structured': {'companyName': '链式企业', 'jobsort2': '销售', 'endtime': '2027-02-28'},
                },
            },
            'pending': {
                'jobsdufe-positions': [
                    # Hit!
                    {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/55893', 'structured': {'companyName': '测试科技', 'jobsort2': '研发工程师', 'areaString': '山东省济南市', 'endtime': '2027-02-28'}},
                    # Stale miss
                    {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/55894', 'structured': {'companyName': '旧企业', 'jobsort2': '会计'}},
                    # Chained-reuse miss
                    {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/55895', 'structured': {'companyName': '链式企业', 'jobsort2': '销售'}},
                ],
                'qlu-positions': [
                    # Conflict (city Qingdao vs Jinan) -> skipped as conflict!
                    {'url': 'https://school.gxjy.sdei.edu.cn/qlu/school/companyissueinfo/edit1/55893', 'structured': {'companyName': '测试科技', 'jobsort2': '研发工程师', 'areaString': '山东省青岛市', 'endtime': '2027-02-28'}},
                ],
                'sdfmu-positions': [
                    # Same school -> not a cross-school hit
                    {'url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/55893', 'structured': {'companyName': '测试科技', 'jobsort2': '研发工程师'}},
                ],
            },
        }
        preview = ci.estimate_sdei_comid_reuse({'jobs': {}, 'pending': {}}, baseline=baseline, refresh_hours=72, now=now)
        self.assertEqual(preview['total_pending_positions'], 5)
        self.assertEqual(preview['unique_pending_comids'], 3)
        self.assertEqual(preview['reusable_pending_items'], 1)
        self.assertEqual(preview['reusable_unique_comids'], 1)
        self.assertEqual(preview['conflict_skipped'], 1)
        self.assertEqual(preview['reusable_by_source']['jobsdufe-positions'], {'reusable': 1, 'total': 3})

    def test_medium_position_queue_drains_after_head_unless_retries_are_on_hold(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = dt.datetime.now(ci.TZ).isoformat(timespec='seconds')
            due = [dict(url=f'https://example.test/{i}') for i in range(8)]
            held = [dict(item, detail_retry_after='2099-01-01T00:00:00+08:00') for item in due]
            ci.atomic_json(root / 'state.json', dict(jobs={}, sources={}, last_run_at=now,
                           pending={'sdnu-positions': due, 'bzmc-positions': held}))
            calls = []
            def run(source, prior, args, budget):
                sid = source['id']
                calls.append((sid, args.head_only, args.drain_queue_only))
                prior['sources'][sid] = dict(source, status='ok', pages=int(args.head_only), errors=[],
                                            last_attempt_at=now, last_success_at=now, parsed=0)
                return prior
            args = SimpleNamespace(data_dir=root, sources='sdnu-positions,bzmc-positions', source_pack='',
                                   freshness_first=True, shard_budget=300, source_budget=90, deep_scan=False)
            with patch.object(ci, 'run_source', side_effect=run):
                ci.collect(args)
            self.assertIn(('sdnu-positions', False, True), calls)
            self.assertNotIn(('bzmc-positions', False, True), calls)
            self.assertTrue(all(head for _, head, _ in calls[:2]))

    def test_high_backlog_drain_runs_even_when_school_not_in_active_sdei_group(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            now = dt.datetime.now(ci.TZ).isoformat(timespec='seconds')
            prior_pending = [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/{i}',
                    'title': f'积压岗位{i}',
                    'published_at': '2026-11-20',
                    'detail_queued_at': '2026-11-20T08:00:00+08:00',
                }
                for i in range(45)
            ]
            # Two selected sources so is_single_explicit_source=False, and jobsdufe is NOT in active_sdei_schools,
            # while prior status is 'ok' with list_complete=True (so pos_needs_catchup is False).
            ci.atomic_json(directory / 'state.json', {
                'jobs': {},
                'sources': {
                    'jobsdufe-positions': {'status': 'ok', 'list_complete': True, 'last_success_at': now, 'errors': []},
                    'qlu-positions': {'status': 'ok', 'list_complete': True, 'last_success_at': now, 'errors': []},
                },
                'pending': {'jobsdufe-positions': prior_pending, 'qlu-positions': []},
                'last_run_at': now,
            })
            backfill_calls = []

            def fake_run_source(source, prior, args, budget):
                sid = source['id']
                if args.head_only:
                    return {
                        'jobs': {},
                        'sources': {sid: {
                            'id': sid, 'name': source['name'], 'status': 'ok', 'pages': 1, 'parsed': 0,
                            'head_scan_at': now, 'pending_before': len(prior['pending'].get(sid, [])),
                            'pending_added': 0, 'pending_completed': 0, 'pending_completed_fetched': 0,
                            'pending_completed_reused': 0, 'pending_expired_pruned': 0,
                            'pending_drained': 0, 'pending_details': len(prior['pending'].get(sid, [])),
                            'list_complete': True, 'last_success_at': now, 'errors': [],
                        }},
                        'pending': {sid: prior['pending'].get(sid, [])},
                        'last_run_at': now,
                    }
                backfill_calls.append((sid, getattr(args, 'drain_queue_only', False), budget))
                remaining = prior['pending'].get(sid, [])[5:]
                return {
                    'jobs': {},
                    'sources': {sid: {
                        'id': sid, 'name': source['name'], 'status': 'ok', 'pages': 0, 'parsed': 5,
                        'pending_before': len(prior['pending'].get(sid, [])), 'pending_added': 0,
                        'pending_completed': 5, 'pending_completed_fetched': 5, 'pending_completed_reused': 0,
                        'pending_expired_pruned': 0, 'pending_drained': 5, 'pending_details': len(remaining),
                        'list_complete': True, 'last_success_at': now, 'errors': [],
                    }},
                    'pending': {sid: remaining},
                    'last_run_at': now,
                }

            args = SimpleNamespace(
                data_dir=directory, sources='jobsdufe-positions,qlu-positions', source_pack='',
                freshness_first=True, shard_budget=300, source_budget=180, deep_scan=False,
            )
            with patch.object(ci.collector, 'get_active_sdei_schools', return_value=({'qlu'}, 1)), \
                 patch.object(ci, 'run_source', side_effect=fake_run_source):
                ci.collect(args)
            self.assertIn(('jobsdufe-positions', True, 60.0), backfill_calls)
            saved = ci.read_json(directory / 'state.json')
            self.assertEqual(saved['sources']['jobsdufe-positions']['backfill_mode'], 'drain_queue_only')
            self.assertEqual(saved['sources']['jobsdufe-positions']['pending_completed_fetched'], 5)

    def test_periodic_checkpoint_preserves_expired_pruned_and_cache_dequeued_on_timeout(self):
        class _SimulatedWorkerTimeout(BaseException):
            pass

        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            now_dt = dt.datetime.now(ci.TZ)
            now = now_dt.isoformat(timespec='seconds')
            today = now_dt.date().isoformat()
            past_end = (now_dt.date() - dt.timedelta(days=5)).isoformat()
            future_end = (now_dt.date() + dt.timedelta(days=30)).isoformat()
            sid = 'jobsdufe-positions'
            source = next(s for s in ci.SOURCES if s['id'] == sid)

            expired_item = {
                'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/exp-0',
                'title': '过期企业 · 会计',
                'published_at': past_end,
                'kind': '具体岗位',
                'structured': {'companyName': '过期企业', 'jobsort2': '会计', 'endtime': past_end},
                'detail_queued_at': (now_dt - dt.timedelta(days=10)).isoformat(timespec='seconds'),
            }
            cached_item = {
                'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/cache-0',
                'title': '缓存企业 · 财务',
                'published_at': today,
                'kind': '具体岗位',
                'structured': {'companyName': '缓存企业', 'jobsort2': '财务', 'endtime': future_end},
                'detail_queued_at': (now_dt - dt.timedelta(days=3)).isoformat(timespec='seconds'),
            }
            from collection_plan import listing_signature
            cached_job = {
                'id': ci.collector.item_id(cached_item),
                'source_id': sid,
                'source_url': cached_item['url'],
                'title': cached_item['title'],
                'company': '缓存企业',
                'kind': '具体岗位',
                'published_at': today,
                'first_seen_at': now,
                'last_verified_at': now,
                'detail_verified_at': now,
                'detail_verification': 'verified',
                'cities': ['济南'],
                'deadline': future_end,
                'body': '已核实内容。',
                'listing_signature': listing_signature(cached_item),
            }
            active_items = [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/act-{i}',
                    'title': f'活跃企业{i} · 研发工程师',
                    'published_at': today,
                    'kind': '具体岗位',
                    'structured': {'companyName': f'活跃企业{i}', 'jobsort2': '研发工程师', 'endtime': future_end},
                    'detail_queued_at': (now_dt - dt.timedelta(days=2)).isoformat(timespec='seconds'),
                }
                for i in range(1, 12)  # 11 active: 10 succeed -> triggers checkpoint_progress(), 11th times out
            ]
            prior_pending = [expired_item, cached_item] + active_items  # 13 total
            prior = {
                'jobs': {cached_job['id']: cached_job},
                'sources': {sid: {'id': sid, 'status': 'ok'}},
                'pending': {sid: prior_pending},
                'last_run_at': now,
            }
            ci.atomic_json(directory / 'state.json', prior)

            fetch_count = 0

            def fake_fetch(url, **kwargs):
                nonlocal fetch_count
                fetch_count += 1
                if fetch_count > 10:
                    raise _SimulatedWorkerTimeout('simulated 60s NAS timeout after 10 fetches')
                return (
                    '<div id="zoom"><p>单位名称：测试科技</p><p>工作地点：山东省济南市</p>'
                    f'<p>学历要求：本科及以上</p><p>截止时间：{future_end}</p>'
                    '<p>岗位职责：负责核心系统研发与测试工作。</p></div>'
                )

            args = SimpleNamespace(
                data_dir=directory,
                public_dir=directory / 'public',
                sources=sid,
                pages=1,
                days=30,
                history_days=180,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=True,
                head_only=False,
                drain_queue_only=True,
                deep_scan=False,
            )
            with patch.object(ci.collector, 'fetch', side_effect=fake_fetch):
                with self.assertRaises(_SimulatedWorkerTimeout):
                    ci.collector.run(args)

            # Periodic checkpoint at 10 MUST still contain both expired_pruned_urls and cache_dequeued_urls
            ckpt = ci.read_json(directory / 'checkpoint.json')
            self.assertEqual(ckpt['expired_pruned_urls'], [expired_item['url']])
            self.assertEqual(ckpt['cache_dequeued_urls'], [cached_item['url']])

            recovered = ci.recover_source(directory, source, prior, now, -1, True)
            st = recovered['sources'][sid]
            self.assertEqual(st['status'], 'partial')
            self.assertEqual(st['pending_before'], 13)
            self.assertEqual(st['pending_completed'], 10)
            self.assertEqual(st['pending_completed_fetched'], 10)
            self.assertEqual(st['pending_completed_reused'], 0)
            self.assertEqual(st['pending_cache_dequeued'], 1)
            self.assertEqual(st['pending_expired_pruned'], 1)
            self.assertEqual(st['pending_drained'], 12)
            self.assertEqual(st['pending_details'], 1)

    def test_estimate_sdei_comid_reuse_reads_companyname_and_requires_both_company_and_role(self):
        now = dt.datetime(2026, 12, 3, 9, 0, 0, tzinfo=ci.TZ)
        fresh_ts = '2026-12-02T12:00:00+08:00'
        baseline = {
            'jobs': {
                # Lowercase companyname='甲公司'
                'v1': {
                    'id': 'v1', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/60001',
                    'title': '甲公司 · 研发工程师',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyname': '甲公司', 'jobsort2': '研发工程师'},
                },
                # Lowercase companyname='丙科技' matching pending unitName='丙科技'
                'v2': {
                    'id': 'v2', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/60002',
                    'title': '丙科技 · 算法工程师',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyname': '丙科技', 'jobsort2': '算法工程师'},
                },
                # Valid verified job for missing-field checks
                'v3': {
                    'id': 'v3', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/60003',
                    'title': '丁科技 · 运维工程师',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '丁科技', 'jobsort2': '运维工程师'},
                },
                'v4': {
                    'id': 'v4', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/60004',
                    'title': '戊科技 · 财务专员',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '戊科技', 'jobsort2': '财务专员'},
                },
            },
            'pending': {
                'jobsdufe-positions': [
                    # Different company via lowercase companyname -> MUST conflict, NOT reuse
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/60001',
                        'title': '乙公司 · 研发工程师',
                        'structured': {'companyname': '乙公司', 'jobsort2': '研发工程师'},
                    },
                    # Matching company across companyname/unitName variants -> MUST reuse
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/60002',
                        'title': '丙科技 · 算法工程师',
                        'structured': {'unitName': '丙科技', 'jobsort2': '算法工程师'},
                    },
                    # Missing company on pending side -> MUST NOT reuse
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/60003',
                        'title': '运维工程师',
                        'structured': {'jobsort2': '运维工程师'},
                    },
                    # Missing role on pending side (no jobsort2/jobName and title has no '·') -> MUST NOT reuse
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/60004',
                        'title': '戊科技',
                        'structured': {'companyName': '戊科技'},
                    },
                ],
            },
        }
        preview = ci.estimate_sdei_comid_reuse({'jobs': {}, 'pending': {}}, baseline=baseline, refresh_hours=72, now=now)
        self.assertEqual(preview['total_pending_positions'], 4)
        self.assertEqual(preview['reusable_pending_items'], 1)
        self.assertEqual(preview['reusable_unique_comids'], 1)
        self.assertEqual(preview['conflict_skipped'], 1)
        self.assertEqual(preview['missing_field_skipped'], 2)
        self.assertEqual(preview['reusable_by_source']['jobsdufe-positions'], {'reusable': 1, 'total': 4})

    def test_estimate_sdei_comid_reuse_conflict_overrides_match_and_detects_donor_disagreement(self):
        now = dt.datetime(2026, 12, 3, 9, 0, 0, tzinfo=ci.TZ)
        fresh_ts = '2026-12-02T12:00:00+08:00'
        baseline = {
            'jobs': {
                # comid 70001: 1 matching donor (sdfmu) + 1 conflicting donor (ujn, different city)
                'd1': {
                    'id': 'd1', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/70001',
                    'company': '鲁商科技', 'title': '鲁商科技 · 数据分析',
                    'cities': ['济南'], 'deadline': '2027-03-01',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '鲁商科技', 'jobsort2': '数据分析', 'endtime': '2027-03-01'},
                },
                'd2': {
                    'id': 'd2', 'source_id': 'ujn-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/ujn/school/companyissueinfo/edit1/70001',
                    'company': '鲁商科技', 'title': '鲁商科技 · 数据分析',
                    'cities': ['青岛'], 'deadline': '2027-03-01',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '鲁商科技', 'jobsort2': '数据分析', 'endtime': '2027-03-01'},
                },
                # comid 70002: item only has company+role (no deadline), while donors disagree on deadline!
                'd3': {
                    'id': 'd3', 'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/70002',
                    'company': '海川生物', 'title': '海川生物 · 质量工程师',
                    'cities': ['烟台'], 'deadline': '2027-02-15',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '海川生物', 'jobsort2': '质量工程师', 'endtime': '2027-02-15'},
                },
                'd4': {
                    'id': 'd4', 'source_id': 'ujn-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/ujn/school/companyissueinfo/edit1/70002',
                    'company': '海川生物', 'title': '海川生物 · 质量工程师',
                    'cities': ['烟台'], 'deadline': '2027-04-01',
                    'detail_verification': 'verified', 'detail_verified_at': fresh_ts,
                    'structured': {'companyName': '海川生物', 'jobsort2': '质量工程师', 'endtime': '2027-04-01'},
                },
            },
            'pending': {
                'jobsdufe-positions': [
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/70001',
                        'title': '鲁商科技 · 数据分析',
                        'structured': {'companyName': '鲁商科技', 'jobsort2': '数据分析', 'areaString': '山东省济南市'},
                    },
                    {
                        'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/70002',
                        'title': '海川生物 · 质量工程师',
                        'structured': {'companyName': '海川生物', 'jobsort2': '质量工程师'},
                    },
                ],
            },
        }
        preview = ci.estimate_sdei_comid_reuse({'jobs': {}, 'pending': {}}, baseline=baseline, refresh_hours=72, now=now)
        self.assertEqual(preview['reusable_pending_items'], 0)
        self.assertEqual(preview['conflict_skipped'], 2)

    def test_jobsdufe_positions_pilot_reuse_preserves_target_identity_and_non_pilot_fetches(self):
        now_dt = dt.datetime.now(ci.TZ)
        orig_verified_at = (now_dt - dt.timedelta(hours=10)).isoformat(timespec='seconds')
        recent_str = orig_verified_at
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_path = root / 'sdei_comid_cache.json'
            donor_jobs = {
                'donor_clean': {
                    'id': 'donor_clean',
                    'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/88001',
                    'title': '青云智能 · 算法工程师',
                    'company': '青云智能有限公司',
                    'kind': '具体岗位',
                    'detail_verification': 'verified',
                    'detail_verified_at': orig_verified_at,
                    'last_verified_at': orig_verified_at,
                    'structured': {'companyName': '青云智能有限公司', 'jobsort2': '算法工程师', 'endtime': '2027-05-01'},
                    'body': '真实详情正文：负责机器学习模型研发。',
                    'positions': [{'name': '算法工程师', 'city': '济南', 'majors': ['计算机科学与技术'], 'education': '硕士'}],
                    'position_count': 1,
                    'cities': ['济南'],
                    'location_evidence': ['工作地点：济南市高新区'],
                    'education': '硕士',
                    'deadline': '2027-05-01T23:59:59+08:00',
                    'deadline_evidence': '报名截止：2027-05-01',
                    'deadline_precision': 'day',
                    'application_url': 'https://apply.qingyun.example/algo',
                    'emails': ['hr@qingyun.example'],
                    'graduation_years': ['2027'],
                },
                # Already-reused donor must NEVER be chained
                'donor_reused': {
                    'id': 'donor_reused',
                    'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/88002',
                    'title': '禁止链式复用 · 财务岗',
                    'company': '禁止链式复用',
                    'kind': '具体岗位',
                    'detail_verification': 'verified',
                    'detail_source_mode': 'reused',
                    'detail_verified_at': orig_verified_at,
                    'structured': {'companyName': '禁止链式复用', 'jobsort2': '财务岗'},
                    'body': '不应被复用',
                },
                # Cross-candidate conflict (88003 has two donors with disagreeing deadlines)
                'donor_c1': {
                    'id': 'donor_c1',
                    'source_id': 'sdfmu-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/88003',
                    'title': '双子星 · 审计岗',
                    'company': '双子星集团',
                    'kind': '具体岗位',
                    'detail_verification': 'verified',
                    'detail_verified_at': orig_verified_at,
                    'structured': {'companyName': '双子星集团', 'jobsort2': '审计岗', 'endtime': '2027-03-01'},
                    'deadline': '2027-03-01',
                    'body': '审计详情1',
                },
                'donor_c2': {
                    'id': 'donor_c2',
                    'source_id': 'ujn-positions',
                    'source_url': 'https://school.gxjy.sdei.edu.cn/ujn/school/companyissueinfo/edit1/88003',
                    'title': '双子星 · 审计岗',
                    'company': '双子星集团',
                    'kind': '具体岗位',
                    'detail_verification': 'verified',
                    'detail_verified_at': orig_verified_at,
                    'structured': {'companyName': '双子星集团', 'jobsort2': '审计岗', 'endtime': '2027-04-01'},
                    'deadline': '2027-04-01',
                    'body': '审计详情2',
                },
            }
            cache_payload = {'schema_version': 1, 'by_comid': c.build_sdei_comid_cache(donor_jobs.values(), refresh_hours=72, now=now_dt)}
            self.assertNotIn('88002', cache_payload['by_comid'])
            c.atomic_json(cache_path, cache_payload, pretty=False)

            # 1) Pilot source jobsdufe-positions: 88001 hits cache (0 HTTP fetches); 88002 & 88003 fall back to real fetch
            pilot_dir = root / 'pilot'
            pilot_dir.mkdir()
            jobsdufe_pending = [
                {
                    'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88001',
                    'title': '青云智能有限公司 · 算法工程师',
                    'published_at': '2026-12-01',
                    'detail_queued_at': recent_str,
                    'structured': {'companyName': '青云智能有限公司', 'jobsort2': '算法工程师', 'areaString': '山东省济南市'},
                },
                {
                    'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88002',
                    'title': '禁止链式复用 · 财务岗',
                    'published_at': '2026-12-01',
                    'detail_queued_at': recent_str,
                    'structured': {'companyName': '禁止链式复用', 'jobsort2': '财务岗'},
                },
                {
                    'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88003',
                    'title': '双子星集团 · 审计岗',
                    'published_at': '2026-12-01',
                    'detail_queued_at': recent_str,
                    'structured': {'companyName': '双子星集团', 'jobsort2': '审计岗'},
                },
            ]
            c.atomic_json(pilot_dir / 'state.json', {
                'jobs': {},
                'sources': {},
                'pending': {'jobsdufe-positions': jobsdufe_pending},
                'last_run_at': recent_str,
            })

            fetched_urls = []
            def fake_fetch(url, **kw):
                fetched_urls.append(url)
                if url.endswith('/88001'):
                    raise AssertionError('88001 must be reused without HTTP fetch!')
                return '<div class="info-item"><strong>单位名称</strong>测试单位</div><div class="info-item"><strong>工作地点</strong>济南</div>'

            pace_urls = []
            def fake_pace(url):
                pace_urls.append(url)

            args = SimpleNamespace(
                data_dir=str(pilot_dir), public_dir=str(pilot_dir),
                sources='jobsdufe-positions', pages=1, days=30,
                refresh_hours=72, nankai_area=0, target_city='',
                offerjack_pages=1, probe_budget=0, state_only=True,
                drain_queue_only=True, sdei_reuse_cache=str(cache_path),
            )
            with patch.object(c, 'fetch', side_effect=fake_fetch), \
                 patch.object(c.collector_runtime, 'pace', side_effect=fake_pace):
                self.assertEqual(c.run(args), 0)

            self.assertNotIn('https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88001', fetched_urls)
            self.assertEqual(sorted(fetched_urls), [
                'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88002',
                'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/88003',
            ])
            self.assertFalse(any('/88001' in u for u in pace_urls))

            pilot_state = json.loads((pilot_dir / 'state.json').read_text(encoding='utf-8'))
            reused_id = c.item_id(jobsdufe_pending[0])
            reused_job = pilot_state['jobs'][reused_id]
            self.assertEqual(reused_job['id'], reused_id)
            self.assertEqual(reused_job['source_id'], 'jobsdufe-positions')
            self.assertEqual(reused_job['source_url'], jobsdufe_pending[0]['url'])
            self.assertEqual(reused_job['published_at'], '2026-12-01')
            self.assertEqual(reused_job['title'], '青云智能有限公司 · 算法工程师')
            self.assertEqual(reused_job['structured'], jobsdufe_pending[0]['structured'])
            self.assertEqual(reused_job['detail_verified_at'], orig_verified_at)
            self.assertEqual(reused_job['detail_verification'], 'verified')
            self.assertEqual(reused_job['detail_source_mode'], 'reused')
            self.assertEqual(reused_job['detail_reused_from'], donor_jobs['donor_clean']['source_url'])
            self.assertTrue(reused_job.get('detail_reused_at'))
            self.assertEqual(reused_job['body'], donor_jobs['donor_clean']['body'])
            self.assertEqual(reused_job['positions'], donor_jobs['donor_clean']['positions'])
            self.assertEqual(reused_job['application_url'], donor_jobs['donor_clean']['application_url'])

            pilot_st = pilot_state['sources']['jobsdufe-positions']
            self.assertEqual(pilot_st['pending_completed_reused'], 1)
            self.assertEqual(pilot_st['pending_completed_fetched'], 2)
            self.assertEqual(pilot_st['pending_completed'], 3)

            progress_lines = [json.loads(line) for line in (pilot_dir / 'progress.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
            reused_events = [ev for ev in progress_lines if ev['url'] == jobsdufe_pending[0]['url']]
            self.assertEqual(len(reused_events), 1)
            self.assertTrue(reused_events[0]['verified'])
            self.assertTrue(reused_events[0]['reused'])

            # 2) All 24 SDEI -positions sources (including qlu-positions) now enable cross-school reuse when cache is passed
            self.assertEqual(len(c.SDEI_REUSE_ENABLED_SOURCES), len(c.SDEI_SCHOOLS))
            self.assertIn('qlu-positions', c.SDEI_REUSE_ENABLED_SOURCES)
            qlu_dir = root / 'qlu'
            qlu_dir.mkdir()
            qlu_pending = [{
                'url': 'https://school.gxjy.sdei.edu.cn/qlu/school/companyissueinfo/edit1/88001',
                'title': '青云智能有限公司 · 算法工程师',
                'published_at': '2026-12-01',
                'detail_queued_at': recent_str,
                'structured': {'companyName': '青云智能有限公司', 'jobsort2': '算法工程师', 'areaString': '山东省济南市'},
            }]
            c.atomic_json(qlu_dir / 'state.json', {
                'jobs': {}, 'sources': {}, 'pending': {'qlu-positions': qlu_pending}, 'last_run_at': recent_str,
            })
            qlu_fetched = []
            qlu_args = SimpleNamespace(
                data_dir=str(qlu_dir), public_dir=str(qlu_dir),
                sources='qlu-positions', pages=1, days=30,
                refresh_hours=72, nankai_area=0, target_city='',
                offerjack_pages=1, probe_budget=0, state_only=True,
                drain_queue_only=True, sdei_reuse_cache=str(cache_path),
            )
            with patch.object(c, 'fetch', side_effect=lambda url, **kw: (qlu_fetched.append(url) or '<div class="info-item"><strong>单位名称</strong>青云智能有限公司</div><div class="info-item"><strong>工作地点</strong>山东省济南市高新区</div>')):
                self.assertEqual(c.run(qlu_args), 0)
            self.assertEqual(qlu_fetched, [])
            qlu_state = json.loads((qlu_dir / 'state.json').read_text(encoding='utf-8'))
            qlu_job = qlu_state['jobs'][c.item_id(qlu_pending[0])]
            self.assertEqual(qlu_job.get('detail_source_mode'), 'reused')
            self.assertEqual(qlu_job['source_url'], qlu_pending[0]['url'])
            self.assertEqual(qlu_job['detail_verified_at'], orig_verified_at)
            self.assertEqual(qlu_state['sources']['qlu-positions']['pending_completed_reused'], 1)

            # 3) Without --sdei-reuse-cache, qlu-positions still performs a real HTTP fetch
            qlu_nocache_dir = root / 'qlu-nocache'
            qlu_nocache_dir.mkdir()
            c.atomic_json(qlu_nocache_dir / 'state.json', {
                'jobs': {}, 'sources': {}, 'pending': {'qlu-positions': qlu_pending}, 'last_run_at': recent_str,
            })
            qlu_nocache_fetched = []
            qlu_nocache_args = SimpleNamespace(
                data_dir=str(qlu_nocache_dir), public_dir=str(qlu_nocache_dir),
                sources='qlu-positions', pages=1, days=30,
                refresh_hours=72, nankai_area=0, target_city='',
                offerjack_pages=1, probe_budget=0, state_only=True,
                drain_queue_only=True, sdei_reuse_cache='',
            )
            with patch.object(c, 'fetch', side_effect=lambda url, **kw: (qlu_nocache_fetched.append(url) or '<div class="info-item"><strong>单位名称</strong>青云智能有限公司</div><div class="info-item"><strong>工作地点</strong>山东省济南市高新区</div>')):
                self.assertEqual(c.run(qlu_nocache_args), 0)
            self.assertEqual(qlu_nocache_fetched, [qlu_pending[0]['url']])
            qlu_nocache_state = json.loads((qlu_nocache_dir / 'state.json').read_text(encoding='utf-8'))
            self.assertNotEqual(qlu_nocache_state['jobs'][c.item_id(qlu_pending[0])].get('detail_source_mode'), 'reused')

    def test_recover_source_splits_reused_and_fetched_counts_on_timeout(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            sid = 'jobsdufe-positions'
            source = next(s for s in c.SOURCES if s['id'] == sid)
            now = '2026-12-08T10:00:00+08:00'
            u1 = 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/91001'
            u2 = 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/91002'
            u3 = 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/91003'
            pending_items = [
                {'url': u1, 'title': '企业A · 岗1', 'published_at': '2026-12-01', 'detail_queued_at': '2026-12-01T08:00:00+08:00'},
                {'url': u2, 'title': '企业B · 岗2', 'published_at': '2026-12-01', 'detail_queued_at': '2026-12-01T08:00:00+08:00'},
                {'url': u3, 'title': '企业C · 岗3', 'published_at': '2026-12-01', 'detail_queued_at': '2026-12-01T08:00:00+08:00'},
            ]
            prior = {
                'jobs': {},
                'sources': {sid: {'id': sid, 'last_success_at': '2026-12-07T08:00:00+08:00'}},
                'pending': {sid: pending_items},
                'last_run_at': '2026-12-07T08:00:00+08:00',
            }
            ci.atomic_json(directory / 'state.json', prior)
            ci.atomic_json(directory / 'checkpoint.json', {
                'run_at': now,
                'source': dict(source, pages=1),
                'pending': pending_items,
            })
            j1 = {'id': c.item_id(pending_items[0]), 'source_id': sid, 'source_url': u1, 'title': '企业A · 岗1',
                  'body': '详情1', 'detail_verification': 'verified', 'detail_source_mode': 'reused'}
            j2 = {'id': c.item_id(pending_items[1]), 'source_id': sid, 'source_url': u2, 'title': '企业B · 岗2',
                  'body': '详情2', 'detail_verification': 'verified'}
            lines = [
                json.dumps({'job': j1, 'url': u1, 'verified': True, 'terminal': False, 'reused': True}, ensure_ascii=False),
                json.dumps({'job': j2, 'url': u2, 'verified': True, 'terminal': False, 'reused': False}, ensure_ascii=False),
            ]
            (directory / 'progress.jsonl').write_text('\n'.join(lines) + '\n', encoding='utf-8')

            recovered = ci.recover_source(directory, source, prior, now, -1, True)
            st = recovered['sources'][sid]
            self.assertEqual(st['status'], 'partial')
            self.assertEqual(st['pending_before'], 3)
            self.assertEqual(st['pending_completed'], 2)
            self.assertEqual(st['pending_completed_reused'], 1)
            self.assertEqual(st['pending_completed_fetched'], 1)
            self.assertEqual(st['pending_details'], 1)

    def test_ci_collect_session_materializes_and_gates_sdei_reuse_cache(self):
        now_dt = dt.datetime.now(ci.TZ)
        fresh_ts = (now_dt - dt.timedelta(hours=5)).isoformat(timespec='seconds')
        with TemporaryDirectory() as tmp:
            data = Path(tmp)
            baseline = {
                'last_run_at': fresh_ts,
                'jobs': {
                    'sdfmu1': {
                        'id': 'sdfmu1',
                        'source_id': 'sdfmu-positions',
                        'source_url': 'https://school.gxjy.sdei.edu.cn/sdfmu/school/companyissueinfo/edit1/92001',
                        'title': '种子企业 · 研发岗',
                        'company': '种子企业',
                        'kind': '具体岗位',
                        'detail_verification': 'verified',
                        'detail_verified_at': fresh_ts,
                        'last_verified_at': fresh_ts,
                        'structured': {'companyName': '种子企业', 'jobsort2': '研发岗'},
                        'body': '种子详情',
                    }
                },
                'sources': {
                    'ujn-positions': {'id': 'ujn-positions', 'last_list_read_at': '2026-12-01T08:00:00+08:00'},
                    'jobsdufe-positions': {'id': 'jobsdufe-positions', 'last_list_read_at': fresh_ts},
                },
                'pending': {},
            }
            ci.atomic_json(data / 'state.json', baseline)
            observed = {}

            def fake_run_source(defn, prior, wargs, budget):
                observed[defn['id']] = getattr(wargs, 'sdei_reuse_cache', None)
                if defn['id'] == 'ujn-positions':
                    # Verify cache exists at worker launch time and contains sdfmu1
                    cache_data = json.loads(Path(wargs.sdei_session_dir, 'sdei_comid_cache.json').read_text(encoding='utf-8'))
                    self.assertIn('92001', cache_data['by_comid'])
                    return {
                        'jobs': {
                            'ujn_new': {
                                'id': 'ujn_new',
                                'source_id': 'ujn-positions',
                                'source_url': 'https://school.gxjy.sdei.edu.cn/ujn/school/companyissueinfo/edit1/92002',
                                'title': '新增企业 · 产品岗',
                                'company': '新增企业',
                                'kind': '具体岗位',
                                'detail_verification': 'verified',
                                'detail_verified_at': fresh_ts,
                                'last_verified_at': fresh_ts,
                                'structured': {'companyName': '新增企业', 'jobsort2': '产品岗'},
                                'body': '新增详情',
                                'fingerprint': 'fp-ujn-new',
                            }
                        },
                        'sources': {defn['id']: dict(defn, status='ok', pages=1, parsed=1, cached=0, errors=[], last_attempt_at=fresh_ts, last_success_at=fresh_ts)},
                        'pending': {defn['id']: []},
                        'last_run_at': fresh_ts,
                    }
                if defn['id'] == 'jobsdufe-positions':
                    # Must see both seeded 92001 and freshly fetched 92002 updated mid-run!
                    cache_data = json.loads(Path(observed[defn['id']]).read_text(encoding='utf-8'))
                    self.assertIn('92001', cache_data['by_comid'])
                    self.assertIn('92002', cache_data['by_comid'])
                return {
                    'jobs': {},
                    'sources': {defn['id']: dict(defn, status='ok', pages=1, parsed=0, cached=0, errors=[], last_attempt_at=fresh_ts, last_success_at=fresh_ts)},
                    'pending': {defn['id']: []},
                    'last_run_at': fresh_ts,
                }

            args = SimpleNamespace(
                data_dir=data, public_dir=data,
                sources='ujn-announcements,ujn-positions,jobsdufe-positions',
                source_pack='', pages=1, days=30, refresh_hours=72,
                probe_budget=0, detail_timeout=5, detail_retries=0, detail_failure_limit=3,
                source_budget=60, shard_budget=180,
            )
            with patch.object(ci, 'run_source', side_effect=fake_run_source), \
                 patch.object(ci.collector, 'get_active_sdei_schools', return_value=({'ujn', 'jobsdufe'}, 0)):
                ci.collect(args)

            self.assertIsNone(observed['ujn-announcements'])
            self.assertTrue(observed['ujn-positions'])
            self.assertTrue(observed['ujn-positions'].endswith('sdei_comid_cache.json'))
            self.assertTrue(observed['jobsdufe-positions'])
            self.assertTrue(observed['jobsdufe-positions'].endswith('sdei_comid_cache.json'))

    def test_post_head_due_queue_and_small_queue_catchup_drain_without_re_reading_head(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            now_dt = dt.datetime.now(ci.TZ)
            now = now_dt.isoformat(timespec='seconds')
            aged = (now_dt - dt.timedelta(hours=4)).isoformat(timespec='seconds')
            cool_until = (now_dt + dt.timedelta(hours=24)).isoformat(timespec='seconds')
            qlu_cool = [{'url': 'https://school.gxjy.sdei.edu.cn/qlu/school/companyissueinfo/edit1/1',
                         'detail_queued_at': aged, 'detail_retry_after': cool_until}]
            ouc_small = [
                {'url': 'https://school.gxjy.sdei.edu.cn/ouc/school/companyissueinfo/edit1/10', 'detail_queued_at': aged},
                {'url': 'https://school.gxjy.sdei.edu.cn/ouc/school/companyissueinfo/edit1/11', 'detail_queued_at': aged},
            ]
            wfu_cooling = [
                {'url': f'https://school.gxjy.sdei.edu.cn/wfu/school/companyissueinfo/edit1/{i}',
                 'detail_queued_at': aged, 'detail_retry_after': cool_until}
                for i in range(9)
            ]
            ci.atomic_json(root / 'state.json', {
                'jobs': {},
                'sources': {
                    'qlu-positions': {'status': 'ok', 'list_complete': True, 'last_success_at': now, 'errors': []},
                    'ouc-positions': {'status': 'ok', 'list_complete': True, 'last_success_at': now, 'backfill_status': 'deferred', 'errors': []},
                    'wfu-positions': {'status': 'ok', 'list_complete': True, 'last_success_at': now, 'errors': []},
                },
                'pending': {'qlu-positions': qlu_cool, 'ouc-positions': ouc_small, 'wfu-positions': wfu_cooling},
                'last_run_at': now,
            })
            calls = []

            def fake_run(source, prior, args, budget):
                sid = source['id']
                calls.append((sid, bool(args.head_only), bool(args.drain_queue_only), round(budget, 1)))
                pending = list(prior['pending'].get(sid, []))
                if args.head_only and sid == 'qlu-positions':
                    # Head pass discovers 9 new due items (total due = 9 >= 8).
                    pending.extend(
                        {'url': f'https://school.gxjy.sdei.edu.cn/qlu/school/companyissueinfo/edit1/{100+i}',
                         'detail_queued_at': now}
                        for i in range(9)
                    )
                elif args.drain_queue_only:
                    pending = [i for i in pending if i.get('detail_retry_after')]
                status = dict(source, status='ok', pages=int(args.head_only), parsed=0, errors=[],
                              last_attempt_at=now, last_success_at=now, head_scan_at=now if args.head_only else None)
                ci.collector._attach_queue_stats(status, {i['url'] for i in prior['pending'].get(sid, [])}, pending)
                return {'jobs': {}, 'sources': {sid: status}, 'pending': {sid: pending}, 'last_run_at': now}

            args = SimpleNamespace(
                data_dir=root, sources='qlu-positions,ouc-positions,wfu-positions', source_pack='',
                freshness_first=True, shard_budget=300, source_budget=90, deep_scan=False,
            )
            with patch.object(ci, 'run_source', side_effect=fake_run), \
                 patch.object(ci.collector, 'get_active_sdei_schools', return_value=({'sdu'}, 0)):
                ci.collect(args)

            bf_calls = [(sid, drain, b) for sid, head, drain, b in calls if not head]
            self.assertIn(('qlu-positions', True), [(sid, drain) for sid, drain, _ in bf_calls])
            self.assertIn(('ouc-positions', True), [(sid, drain) for sid, drain, _ in bf_calls])
            ouc_budget = next(b for sid, _, b in bf_calls if sid == 'ouc-positions')
            self.assertLessEqual(ouc_budget, 25.0)
            self.assertNotIn('wfu-positions', [sid for sid, _, _ in bf_calls])

            report = json.loads((root / 'ci-report.json').read_text(encoding='utf-8'))
            qlu_rep = next(s for s in report['sources'] if s['id'] == 'qlu-positions')
            self.assertEqual(qlu_rep['pending_due'], 0)
            self.assertEqual(qlu_rep['pending_cooling'], 1)
            self.assertEqual(qlu_rep['pending_details'], 1)

    def test_code_only_sdei_role_never_matches_cross_school_reuse(self):
        item = {
            'url': 'https://school.gxjy.sdei.edu.cn/qlu/school/companyissueinfo/edit1/88888',
            'title': '示例企业 · B023',
            'structured': {'companyName': '示例企业', 'jobsort2': 'B023'},
        }
        donor = {
            'school': 'sdut',
            'comid': '88888',
            'source_url': 'https://school.gxjy.sdei.edu.cn/sdut/school/companyissueinfo/edit1/88888',
            'title': '示例企业 · B023',
            'company': '示例企业',
            'structured': {'companyName': '示例企业', 'jobsort2': 'B023'},
            'detail_verification': 'verified',
            'detail_verified_at': '2026-12-28T10:00:00+08:00',
        }
        outcome, matched = ci.collector.evaluate_sdei_reuse_candidates(item, [donor])
        self.assertEqual(outcome, 'missing')
        self.assertIsNone(matched)


if __name__ == '__main__':
    unittest.main()

