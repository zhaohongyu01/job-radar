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


if __name__ == '__main__':
    unittest.main()

