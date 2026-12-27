import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect as c
import ci_collect as ci
from collection_plan import scan_plan, defer_detail, retry_due, prioritize_details
from audit_freshness import audit


class FreshnessTests(unittest.TestCase):
    def test_backfill_rotates_across_rounds_without_changing_head_coverage(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stamp = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            ids = ['lyu-positions', 'ujn-positions']
            ci.atomic_json(directory / 'state.json', {'jobs': {}, 'sources': {}, 'pending': {}, 'last_run_at': stamp})
            args = SimpleNamespace(data_dir=directory, sources=','.join(ids), source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False)
            backfills, head_rounds = [], []
            for _ in range(2):
                clock, heads = [0.0], []
                def worker(source, prior, args, budget):
                    if args.head_only:
                        heads.append(source['id'])
                    else:
                        backfills.append(source['id'])
                        clock[0] = 294.0
                    status = dict(source, status='ok', pages=1, parsed=1, cached=0,
                        last_attempt_at=stamp, last_success_at=stamp, errors=[], list_complete=False)
                    for field in c.PAGINATION_FIELDS:
                        if field in prior.get('sources', {}).get(source['id'], {}):
                            status[field] = prior['sources'][source['id']][field]
                    if args.head_only:
                        status['head_scan_at'] = stamp
                    return {'jobs': {}, 'sources': {source['id']: status},
                        'pending': {source['id']: []}, 'last_run_at': stamp}
                with patch.object(ci.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(ci, 'run_source', side_effect=worker):
                    ci.collect(args)
                head_rounds.append(heads)
            self.assertEqual(len(backfills), 2)
            self.assertEqual(set(backfills), set(ids))
            self.assertEqual(head_rounds[0], head_rounds[1])
            self.assertEqual(set(head_rounds[0]), set(ids))
            state = ci.read_json(directory / 'state.json')
            self.assertTrue(all(state['sources'][sid].get('last_backfill_attempt_at') for sid in ids))

    def test_historical_head_timestamp_never_masks_two_current_failures(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stamp = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            sid = 'lyu-positions'
            ci.atomic_json(directory / 'state.json', {'jobs': {}, 'sources': {sid: {
                'head_scan_at': '2026-01-01T00:00:00+08:00', 'head_scan_pages': 1}},
                'pending': {}, 'last_run_at': stamp})
            def worker(source, prior, args, budget):
                status = dict(source, status='failed', pages=0, parsed=0, cached=0,
                    last_attempt_at=stamp, errors=[{'reason': '当前列表超时'}], coverage='当前列表超时')
                return {'jobs': {}, 'sources': {sid: status}, 'pending': {sid: []}, 'last_run_at': stamp}
            args = SimpleNamespace(data_dir=directory, sources=sid, source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False)
            with patch.object(ci, 'run_source', side_effect=worker):
                ci.collect(args)
            status = ci.read_json(directory / 'state.json')['sources'][sid]
            self.assertEqual(status['status'], 'failed')
            self.assertTrue(status.get('source_retry_after'))

    def test_failed_backfill_keeps_current_head_evidence_and_does_not_cool_next_head(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stamp = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            sid = 'lyu-positions'
            pending = [{'url': 'https://example.test/pending', 'title': '待补岗位'}]
            ci.atomic_json(directory / 'state.json', {'jobs': {}, 'sources': {},
                'pending': {sid: pending}, 'last_run_at': stamp})
            def worker(source, prior, args, budget):
                status = dict(source, status='ok' if args.head_only else 'failed',
                    pages=1 if args.head_only else 0, parsed=8 if args.head_only else 0,
                    cached=0, last_attempt_at=stamp, last_success_at=stamp,
                    errors=[] if args.head_only else [{'reason': '历史回补超时'}],
                    coverage='最新页已读取' if args.head_only else '预算耗尽',
                    list_complete=False)
                if args.head_only:
                    status['head_scan_at'] = stamp
                return {'jobs': {}, 'sources': {sid: status}, 'pending': {sid: pending}, 'last_run_at': stamp}
            args = SimpleNamespace(data_dir=directory, sources=sid, source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False)
            with patch.object(ci, 'run_source', side_effect=worker):
                ci.collect(args)
            state = ci.read_json(directory / 'state.json')
            status = state['sources'][sid]
            self.assertEqual(status['status'], 'partial')
            self.assertEqual(status['backfill_status'], 'failed')
            self.assertEqual(status['head_scan_pages'], 1)
            self.assertEqual(status['head_scan_parsed'], 8)
            self.assertEqual(status['head_scan_at'], stamp)
            self.assertIn('历史回补超时', str(status['errors']))
            self.assertFalse(status.get('source_retry_after'))
            self.assertEqual(state['pending'][sid], pending)

    def test_final_six_seconds_do_not_start_backfill_or_erase_head_and_queue(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stamp = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            sid = 'lyu-positions'
            pending = [{'url': 'https://example.test/pending', 'title': '待补岗位'}]
            ci.atomic_json(directory / 'state.json', {'jobs': {}, 'sources': {},
                'pending': {sid: pending}, 'last_run_at': stamp})
            clock = [0.0]
            def worker(source, prior, args, budget):
                self.assertTrue(args.head_only)
                clock[0] = 294.0
                status = dict(source, status='ok', pages=1, parsed=2, cached=0,
                    last_attempt_at=stamp, last_success_at=stamp, errors=[],
                    head_scan_at=stamp, coverage='最新页已读取', list_complete=False)
                return {'jobs': {}, 'sources': {sid: status}, 'pending': {sid: pending}, 'last_run_at': stamp}
            args = SimpleNamespace(data_dir=directory, sources=sid, source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False)
            with patch.object(ci.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(ci, 'run_source', side_effect=worker) as run:
                ci.collect(args)
            self.assertEqual(run.call_count, 1)
            state = ci.read_json(directory / 'state.json')
            self.assertEqual(state['sources'][sid]['status'], 'ok')
            self.assertEqual(state['sources'][sid]['backfill_status'], 'deferred')
            self.assertEqual(state['sources'][sid]['head_scan_parsed'], 2)
            self.assertEqual(state['pending'][sid], pending)

    def test_nas_nankai_has_one_early_bounded_turn_without_dropping_school_scans(self):
        schools = [{'id': f'school-{i}', 'adapter': 'sdei', 'channel': 'announcements'} for i in range(6)]
        nankai = {'id': 'nankai'}
        plan = scan_plan(schools + [nankai], lambda source: source['id'], True)
        self.assertEqual(plan[4], (nankai, False))
        self.assertEqual(sum(source['id'] == 'nankai' for source, _ in plan), 1)
        self.assertEqual(sum(head for _, head in plan), 6)
        self.assertEqual(len(plan), 13)
    def test_nankai_reserves_detail_time_instead_of_reading_five_list_pages(self):
        self.assertIn('nankai', c.SOURCE_PACKS['universities-b'])
        self.assertNotIn('nankai', c.SOURCE_PACKS['universities-a'])
        self.assertIn('nankai-talks', c.SOURCE_PACKS['universities-a'])
        calls = []
        source = next(s for s in c.SOURCES if s['id'] == 'nankai')
        def fetch(url, **kwargs):
            if '/index' in url:
                calls.append((url, kwargs))
                return '<html>list</html>'
            return '<div class="zpnr">' + '真实岗位招聘要求与职责。' * 20 + '</div>'
        def listing(html, base):
            return [{'url': f'https://career.nankai.edu.cn/correcruit/content/id/{len(calls)}.html',
                     'title': '示例招聘', 'published_at': c.dt.datetime.now(c.TZ).date().isoformat()}], 50
        with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            args = SimpleNamespace(data_dir=directory, public_dir=directory, sources='nankai', pages=5,
                days=30, refresh_hours=72, nankai_area=0, target_city='', offerjack_pages=1, probe_budget=0, state_only=True)
            with patch.object(c, 'fetch', side_effect=fetch), patch.object(c, 'nankai_list', side_effect=listing):
                c.run(args)
            state = json.loads((Path(directory) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(len(calls), 2)
            self.assertTrue(all(k['timeout'] == 6 and k['retries'] == 0 for _, k in calls))
            self.assertGreater(state['sources']['nankai']['parsed'], 0)
            self.assertFalse(state['sources']['nankai']['list_complete'])

    def setUp(self):
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.dict(c.os.environ, {'GITHUB_STEP_SUMMARY': ''}))

    def test_all_school_channels_get_a_head_turn_before_any_backfill(self):
        definitions = [s for s in c.SOURCES if s.get('adapter') == 'sdei']
        plan = scan_plan(definitions, lambda source: source['id'], True)
        heads = [s['id'] for s, head in plan if head]
        self.assertEqual(set(heads), {s['id'] for s in definitions})
        self.assertEqual(len(heads), len(set(heads)))
        self.assertTrue(all(head for _, head in plan[:len(heads)]))

    def test_head_pass_keeps_history_cursor_and_old_pending_but_parses_new_announcements(self):
        with TemporaryDirectory() as tmp:
            now = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            today = now[:10]
            sid = 'sdut-announcements'
            old_pending = [{'url': f'https://example.test/old/{i}', 'title': f'Old {i}', 'published_at': '2026-01-01'} for i in range(30)]
            c.atomic_json(Path(tmp) / 'state.json', {'jobs': {}, 'sources': {sid: {
                'id': sid, 'resume_page': 37, 'patrol_page': 12, 'list_complete': False,
                'head_scan_at': '2026-09-01T00:00:00+08:00',
                'last_success_at': '2026-09-01T00:00:00+08:00'}}, 'pending': {sid: old_pending}, 'last_run_at': now})
            found = [{'url': f'https://example.test/new/{i}', 'title': f'New {i}', 'published_at': today,
                'inline_html': '<div id="zoom">工作地点：济南。本科招聘，详见原公告。</div>'} for i in range(20)]
            args = SimpleNamespace(data_dir=tmp, public_dir=tmp, sources=sid, pages=5,
                days=30, refresh_hours=72, nankai_area=0, target_city='', offerjack_pages=1,
                probe_budget=10, state_only=True, head_only=True)
            with patch.object(c, 'sdei_list', side_effect=lambda source, page: (found[(page-1)*10:page*10], 100)) as listing, patch.object(c, 'fetch', side_effect=AssertionError('old backlog fetched')):
                c.run(args)
            self.assertEqual(listing.call_count, 2)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertGreaterEqual(state['sources'][sid]['head_scan_at'], now)
            self.assertEqual(state['sources'][sid]['resume_page'], 37)
            self.assertEqual(state['sources'][sid]['patrol_page'], 12)
            self.assertEqual(len(state['jobs']), 12)
            self.assertEqual(len(state['pending'][sid]), 38)
            self.assertTrue(all(item['url'] in {p['url'] for p in state['pending'][sid]} for item in old_pending))

    def test_rotated_backfill_does_not_overwrite_successful_head_scan(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            stamp = c.dt.datetime.now(c.TZ).isoformat(timespec='seconds')
            ids = ['sdut-announcements', 'sdut-talks', 'sdut-positions']
            c.atomic_json(directory / 'state.json', {'jobs': {}, 'sources': {}, 'pending': {}, 'last_run_at': stamp})
            calls = []
            def worker(source, prior, args, budget):
                calls.append((source['id'], args.head_only, budget))
                status = dict(source, status='ok', pages=1, parsed=0, cached=1, errors=[],
                    last_attempt_at=stamp, last_success_at=stamp, list_complete=False)
                if args.head_only:
                    status['head_scan_at'] = stamp
                return {'jobs': {}, 'sources': {source['id']: status}, 'pending': {source['id']: []}, 'last_run_at': stamp}
            args = SimpleNamespace(data_dir=directory, sources=','.join(ids), source_pack='',
                freshness_first=True, shard_budget=300, source_budget=30, deep_scan=False)
            with patch.object(ci, 'run_source', side_effect=worker), patch.object(c, 'get_active_sdei_schools', return_value=(set(), 1)):
                ci.collect(args)
            state = ci.read_json(directory / 'state.json')
            self.assertEqual({sid for sid, head, _ in calls if head}, set(ids))
            self.assertTrue(all(head for _, head, _ in calls[:3]))
            self.assertTrue(all(budget <= 30 for _, _, budget in calls))
            self.assertEqual(state['sources']['sdut-announcements']['status'], 'ok')
            self.assertEqual(state['sources']['sdut-talks']['head_scan_at'], stamp)

    def test_detail_backoff_preserves_work_and_prioritizes_newer_fail_free_items(self):
        now = dt.datetime(2026, 10, 22, 12, tzinfo=c.TZ)
        broken = {'url': 'https://example.test/broken', 'published_at': '2026-09-01'}
        defer_detail(broken, now)
        self.assertFalse(retry_due(broken, now))
        self.assertTrue(retry_due(broken, now + dt.timedelta(hours=3)))
        fresh = {'url': 'https://example.test/fresh', 'published_at': '2026-10-22'}
        prior = {'url': 'https://example.test/prior', 'published_at': '2026-10-20'}
        self.assertEqual(prioritize_details([broken, prior, fresh], {}), [fresh, prior, broken])

    def test_upcoming_talks_precede_past_backlog_and_key_changes_invalidate_signature(self):
        from collection_plan import listing_signature
        today = c.dt.datetime.now(c.TZ).date()
        past = {'url': 'https://example.test/past', 'structured': {'fairDate': (today - dt.timedelta(days=1)).isoformat()}}
        upcoming = {'url': 'https://example.test/next', 'structured': {'fairDate': (today + dt.timedelta(days=1)).isoformat(), 'fairAddress': '报告厅'}}
        self.assertEqual(prioritize_details([past, upcoming], {})[0], upcoming)
        self.assertNotEqual(listing_signature(upcoming), listing_signature(dict(upcoming, structured={**upcoming['structured'], 'fairAddress': '新报告厅'})))

    def test_drain_interleaves_old_failures_without_blocking_untried_details(self):
        now = dt.datetime(2026, 11, 2, 12, tzinfo=c.TZ)
        failed = [dict(url=f'old/{i}', detail_queued_at='2026-10-01T00:00:00+08:00',
                       detail_failures=4) for i in range(6)]
        fresh = [dict(url=f'new/{i}', detail_queued_at='2026-10-20T00:00:00+08:00') for i in range(8)]
        scheduled = prioritize_details(failed + fresh, {}, now, oldest_first=True)
        self.assertEqual(scheduled, fresh[:4] + failed[:1] + fresh[4:] + failed[1:])

    def test_old_due_details_get_bounded_recovery_slots_without_discarding_new_work(self):
        now = dt.datetime(2026, 11, 2, 12, tzinfo=c.TZ)
        fresh = [{'url': f'https://example.test/new/{n}', 'published_at': '2026-11-02',
                  'detail_queued_at': now.isoformat()} for n in range(9)]
        backlog = [{'url': f'https://example.test/old/{n}', 'published_at': '2026-09-01',
                    'detail_queued_at': f'2026-10-{20+n:02}T12:00:00+08:00', 'detail_failures': 2} for n in range(3)]
        scheduled = prioritize_details(fresh + list(reversed(backlog)), {}, now)
        self.assertEqual(scheduled[:4], fresh[:4])
        self.assertEqual(scheduled[4], backlog[0])
        self.assertEqual(scheduled[9], backlog[1])
        self.assertEqual({i['url'] for i in scheduled}, {i['url'] for i in fresh + backlog})
        self.assertEqual(len(scheduled), 12)

    def test_invalid_pages_wait_a_day_but_transient_failures_keep_short_backoff(self):
        now = dt.datetime(2026, 11, 2, 12, tzinfo=c.TZ)
        for error in [ValueError('empty detail'), c.urllib.error.HTTPError('https://example.test', 404, '', {}, None)]:
            item = {'url': 'https://example.test'}
            defer_detail(item, now, error)
            self.assertFalse(retry_due(item, now + dt.timedelta(hours=3)))
            self.assertTrue(retry_due(item, now + dt.timedelta(hours=25)))
        item = {'url': 'https://example.test'}
        defer_detail(item, now, TimeoutError('network'))
        self.assertTrue(retry_due(item, now + dt.timedelta(hours=3)))

    def test_repeated_sdei_system_errors_space_out_rechecks(self):
        now = dt.datetime.now(c.TZ).replace(microsecond=0)
        item = {}
        for hours in (24, 48, 72, 72):
            defer_detail(item, now, c.SdeiDetailSystemError())
            now += dt.timedelta(hours=hours)
            self.assertFalse(retry_due(item, now - dt.timedelta(minutes=1)))
            self.assertTrue(retry_due(item, now))

    def test_route_outages_do_not_increment_content_failures_or_cool_valid_urls_for_days(self):
        now = dt.datetime(2026, 11, 2, 12, tzinfo=c.TZ)
        item = {'url': 'https://example.test', 'detail_failures': 2}
        error = c.urllib.error.URLError(OSError(101, 'Network is unreachable'))
        for _ in range(8):
            defer_detail(item, now, error)
        self.assertEqual(item['detail_failures'], 2)
        self.assertEqual(item['detail_transport_failures'], 8)
        self.assertFalse(retry_due(item, now + dt.timedelta(hours=3)))
        self.assertTrue(retry_due(item, now + dt.timedelta(hours=5)))

    def test_audit_does_not_confuse_new_snapshot_with_fresh_sources_or_future_dates(self):
        now = dt.datetime(2026, 10, 22, 12, tzinfo=c.TZ)
        event = {'id': 'event', 'date': '2026-10-23', 'city': '济南', 'school': '大学', 'venue': '报告厅'}
        report = audit({'generated_at': now.isoformat(), 'jobs': [
            {'published_at': '2026-10-22', 'talk_events': [event]},
            {'published_at': '2027-01-17', 'talk_events': [event]},
            {'published_at': '2026-09-11'}], 'sources': [
            {'id': 'old', 'status': 'failed', 'last_success_at': '2026-09-11T12:00:00+08:00'},
            {'id': 'partial', 'status': 'partial', 'last_list_read_at': '2026-10-22T10:00:00+08:00', 'pending_details': 20}]}, now)
        self.assertEqual(report['latest_publication'], '2026-10-22')
        self.assertEqual(report['sources_checked_last_24_hours'], 1)
        self.assertEqual(report['future_publication_dates'], 1)
        self.assertEqual(report['pending_details'], 20)
        self.assertEqual(report['upcoming_talks'], 1)

    def test_official_bank_url_date_is_a_calendar_date(self):
        html = '<a href="./202610/t20261022_123456.html">2027届校园招聘</a>'
        items, _ = c.official_bank_list(html, 'https://www.psbc.com/cn/gyyc/rczp/xyzp/', {})
        self.assertEqual(items[0]['published_at'], '2026-10-22')

    def test_future_source_publication_is_kept_as_evidence_without_faking_today(self):
        row = c.public_record({'id': 'future', 'title': '招聘公告', 'company': '', 'source_id': 'bzmc-announcements',
            'body': '', 'published_at': '2027-01-17', 'first_seen_at': '2026-10-20T12:00:00+08:00',
            'last_verified_at': '2026-10-22T12:00:00+08:00', 'cities': [], 'location_evidence': []})
        self.assertIsNone(row['published_at'])
        self.assertEqual(row['source_published_at'], '2027-01-17')

    def test_merge_locks_initial_publication_date_and_heals_ats_daily_bump(self):
        initial_job = {
            'id': 'hisense-1',
            'title': '销售经理（全国）',
            'company': '海信集团',
            'source_id': 'hisense-campus',
            'source_name': '海信集团 · 校园招聘',
            'source_url': 'https://hisense.zhiye.com/campus/detail?jobAdId=1234',
            'published_at': '2026-09-15',
            'cities': ['济南'],
            'location_evidence': ['工作地点：济南'],
            'types': ['校招'],
            'graduation_years': ['2027'],
            'education': '本科',
            'deadline': None,
            'application_url': 'https://hisense.zhiye.com/campus/detail?jobAdId=1234',
            'body': '负责销售业务拓展与客户维护。',
        }
        prev, _ = c.merge({}, [initial_job], '2026-09-15T09:20:59+08:00')
        bumped_incoming = dict(initial_job, published_at='2026-11-13')
        merged, _ = c.merge(prev, [bumped_incoming], '2026-11-13T21:00:00+08:00')
        self.assertEqual(merged['hisense-1']['published_at'], '2026-09-15')
        self.assertEqual(merged['hisense-1']['source_published_at'], '2026-11-13')

        # Already-polluted historical state is also healed back on merge and public_record
        polluted_state = dict(prev['hisense-1'], published_at='2026-11-12', last_verified_at='2026-11-12T21:00:00+08:00')
        healed_merge, _ = c.merge({'hisense-1': polluted_state}, [bumped_incoming], '2026-11-13T21:00:00+08:00')
        self.assertEqual(healed_merge['hisense-1']['published_at'], '2026-09-15')
        healed_public = c.public_record(polluted_state)
        self.assertEqual(healed_public['published_at'], '2026-09-15')
        self.assertEqual(healed_public['source_published_at'], '2026-11-12')

    def test_head_only_short_circuits_page_two_when_page_one_all_verified_and_unchanged(self):
        with TemporaryDirectory() as tmp:
            now_dt = c.dt.datetime.now(c.TZ)
            now = now_dt.isoformat(timespec='seconds')
            today = now[:10]
            sid = 'sdut-announcements'
            source = next(s for s in c.SOURCES if s['id'] == sid)
            page1_items = [
                {
                    'url': f'https://example.test/known/{i}',
                    'title': f'已知招聘公告 {i}',
                    'published_at': today,
                    'inline_html': f'<div id="zoom">工作地点：济南。本科招聘岗位 {i}，详见原公告。</div>',
                }
                for i in range(10)
            ]
            seed_jobs = {}
            for it in page1_items:
                parsed = c.parse_detail(it['inline_html'], it, source)
                parsed['inline_announcement_fingerprint'] = c.inline_announcement_fingerprint(it, source)
                parsed['first_seen_at'] = now
                parsed['updated_at'] = now
                parsed['last_verified_at'] = now
                parsed['detail_verified_at'] = now
                seed_jobs[parsed['id']] = parsed

            old_pending = [{'url': 'https://example.test/old/99', 'title': '历史积压', 'published_at': '2026-01-01'}]
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': seed_jobs,
                    'sources': {
                        sid: {
                            'id': sid,
                            'resume_page': 24,
                            'patrol_page': 8,
                            'total_items': 100,
                            'list_complete': False,
                            'head_scan_at': '2026-09-01T00:00:00+08:00',
                            'last_success_at': '2026-09-01T00:00:00+08:00',
                        }
                    },
                    'pending': {sid: old_pending},
                    'last_run_at': now,
                },
            )
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources=sid,
                pages=5,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=10,
                state_only=True,
                head_only=True,
            )
            with patch.object(c, 'sdei_list', side_effect=lambda src, pg: (page1_items if pg == 1 else [], 100)) as listing:
                c.run(args)
            self.assertEqual(listing.call_count, 1)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(state['sources'][sid]['status'], 'ok')
            self.assertEqual(state['sources'][sid]['pages'], 1)
            self.assertTrue(state['sources'][sid].get('early_exit'))
            self.assertGreaterEqual(state['sources'][sid]['head_scan_at'], now)
            self.assertGreaterEqual(state['sources'][sid]['last_success_at'], now)
            self.assertEqual(state['sources'][sid]['resume_page'], 24)
            self.assertEqual(state['sources'][sid]['patrol_page'], 8)
            self.assertEqual([p['url'] for p in state['pending'][sid]], ['https://example.test/old/99'])

    def test_prioritize_details_promotes_near_deadlines_and_demotes_expired_positions(self):
        now = dt.datetime(2026, 12, 1, 12, tzinfo=c.TZ)
        expired_old = {
            'url': 'https://example.test/pos/expired',
            'published_at': '2026-10-01',
            'detail_queued_at': '2026-11-20T12:00:00+08:00',
            'structured': {'endtime': '2026-11-28'},
        }
        urgent_3d = {
            'url': 'https://example.test/pos/urgent-3d',
            'published_at': '2026-11-15',
            'detail_queued_at': '2026-11-25T12:00:00+08:00',
            'structured': {'endtime': '2026-12-04'},
        }
        urgent_10d = {
            'url': 'https://example.test/pos/urgent-10d',
            'published_at': '2026-11-20',
            'detail_queued_at': '2026-12-01T10:00:00+08:00',
            'structured': {'endtime': '2026-12-11'},
        }
        far_new = [
            {
                'url': f'https://example.test/pos/far-{i}',
                'published_at': '2026-12-01',
                'detail_queued_at': '2026-12-01T11:00:00+08:00',
                'structured': {'endtime': '2027-04-30'},
            }
            for i in range(4)
        ]
        old_active = {
            'url': 'https://example.test/pos/old-active',
            'published_at': '2026-10-15',
            'detail_queued_at': '2026-11-22T12:00:00+08:00',
            'structured': {'endtime': '2027-02-28'},
        }
        items = [expired_old, far_new[0], old_active, urgent_10d, far_new[1], far_new[2], urgent_3d, far_new[3]]
        scheduled = prioritize_details(items, {}, now)
        # Soonest near-deadline items run first, then newest active items,
        # slot #5 is guaranteed for overdue active recovery, and expired is last.
        self.assertEqual(scheduled[0]['url'], urgent_3d['url'])
        self.assertEqual(scheduled[1]['url'], urgent_10d['url'])
        self.assertEqual(scheduled[4]['url'], old_active['url'])
        self.assertEqual(scheduled[-1]['url'], expired_old['url'])
        self.assertEqual(prioritize_details(items, {}, now, oldest_first=True)[:3], [old_active, urgent_3d, urgent_10d])

    def test_provincial_backlog_gives_history_a_turn(self):
        sid = 'sdei-news'
        today = dt.datetime.now(c.TZ).date().isoformat()
        pending = [dict(url=f'https://gxjy.sdei.edu.cn/article/{i}', title='招聘公告',
                        published_at=today, kind='招聘公告') for i in range(30)]
        with TemporaryDirectory() as tmp, patch.object(c, 'sdei_news_list', return_value=(pending[:1], 10)) as listing, \
                patch.object(c, 'fetch', return_value='<html></html>'):
            path = Path(tmp) / 'state.json'
            prior = {}
            for pages in ([1], [1, 2]):
                c.atomic_json(path, {'sources': {sid: prior}, 'pending': {sid: pending}, 'jobs': {}})
                c.run(SimpleNamespace(sources=sid, data_dir=tmp, public_dir=tmp, pages=2, days=30,
                    refresh_hours=72, probe_budget=0, detail_retries=0, target_city='', state_only=True))
                self.assertEqual([call.args[0] for call in listing.call_args_list], pages)
                prior = json.loads(path.read_bytes())['sources'][sid]
                listing.reset_mock()

    def test_verified_rechecks_retire_matching_expirations_but_keep_extensions(self):
        sid = 'jobsdufe-positions'
        pending = [{'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/{i}', 'kind': '具体岗位',
                    'title': '测试岗位', 'structured': {'endtime': '2021-01-01'}} for i in range(2)]
        jobs = {c.item_id(row): dict(id=c.item_id(row), source_id=sid, source_url=row['url'],
                kind=row['kind'], title=row['title'], detail_verification='verified', deadline=end)
                for row, end in zip(pending, ['2021-01-01', '2099-01-01'])}
        with TemporaryDirectory() as tmp, patch.object(c, 'sdei_list', return_value=([], 0)):
            state = Path(tmp) / 'state.json'
            c.atomic_json(state, {'jobs': jobs, 'sources': {}, 'pending': {sid: pending}})
            c.run(SimpleNamespace(sources=sid, data_dir=tmp, public_dir=tmp, pages=1, days=30,
                head_only=True, refresh_hours=72, probe_budget=0, target_city='', state_only=True))
            result = json.loads(state.read_bytes())
            self.assertEqual(set(result['jobs']), set(jobs))
            self.assertEqual(result['sources'][sid]['pending_expired_pruned'], 1)
            self.assertEqual([row['url'] for row in result['pending'][sid]], [pending[1]['url']])

    def test_heavy_positions_backlog_caps_list_to_page_one_and_skips_expired_unverified(self):
        with TemporaryDirectory() as tmp:
            now_dt = dt.datetime.now(c.TZ)
            now = now_dt.isoformat(timespec='seconds')
            today = now_dt.date().isoformat()
            past_end = (now_dt.date() - dt.timedelta(days=5)).isoformat()
            future_end = (now_dt.date() + dt.timedelta(days=30)).isoformat()
            sid = 'jobsdufe-positions'
            # Seed 45 due pending items: 40 expired unverified + 5 active unverified
            pending = [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/old-exp-{i}',
                    'title': f'过期企业{i} · 岗位',
                    'published_at': past_end,
                    'kind': '具体岗位',
                    'structured': {'companyName': f'过期企业{i}', 'jobsort2': '岗位', 'endtime': past_end},
                    'detail_queued_at': (now_dt - dt.timedelta(days=10)).isoformat(timespec='seconds'),
                }
                for i in range(40)
            ] + [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/act-{i}',
                    'title': f'活跃企业{i} · 工程师',
                    'published_at': today,
                    'kind': '具体岗位',
                    'structured': {'companyName': f'活跃企业{i}', 'jobsort2': '工程师', 'endtime': future_end},
                    'detail_queued_at': (now_dt - dt.timedelta(days=2)).isoformat(timespec='seconds'),
                }
                for i in range(5)
            ]
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': {},
                    'sources': {
                        sid: {
                            'id': sid,
                            'resume_page': 14,
                            'patrol_page': 2,
                            'total_items': 1200,
                            'list_complete': False,
                        }
                    },
                    'pending': {sid: pending},
                    'last_run_at': now,
                },
            )
            page_calls = []
            detail_calls = []

            def fake_list(src, pg):
                page_calls.append(pg)
                return ([{
                    'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/fresh-1',
                    'title': '最新企业 · 研发工程师',
                    'published_at': today,
                    'kind': '具体岗位',
                    'structured': {'companyName': '最新企业', 'jobsort2': '研发工程师', 'endtime': future_end},
                }], 60)

            def fake_fetch(url, **kwargs):
                detail_calls.append(url)
                return (
                    '<div id="zoom"><p>单位名称：测试企业</p><p>工作地点：山东省济南市</p>'
                    '<p>学历要求：本科及以上</p><p>岗位职责：负责核心系统研发与测试工作。</p></div>'
                )

            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources=sid,
                pages=2,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=True,
                head_only=False,
                deep_scan=False,
            )
            with patch.object(c, 'sdei_list', side_effect=fake_list), patch.object(c, 'fetch', side_effect=fake_fetch):
                c.run(args)

            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            # Capped to page 1 (newest) without advancing resume_page=14
            self.assertEqual(page_calls, [1])
            self.assertEqual(state['sources'][sid]['resume_page'], 14)
            # Only 1 fresh + 5 active items fetched; all 40 expired unverified skipped with 0 HTTP requests!
            self.assertEqual(len(detail_calls), 6)
            self.assertTrue(all('old-exp-' not in u for u in detail_calls))
            self.assertEqual(state['sources'][sid]['pending_details'], 0)
            self.assertEqual(state['sources'][sid]['pending_before'], 45)
            self.assertEqual(state['sources'][sid]['pending_added'], 0)
            self.assertEqual(state['sources'][sid]['pending_completed'], 5)
            self.assertEqual(state['sources'][sid]['pending_expired_pruned'], 40)
            self.assertEqual(state['sources'][sid]['pending_drained'], 45)
            self.assertIsNone(state['sources'][sid]['oldest_pending_at'])

    def test_blocked_and_deferred_sources_preserve_actual_pending_queue_counts(self):
        import ci_collect
        with TemporaryDirectory() as tmp:
            now_dt = dt.datetime.now(c.TZ)
            now = now_dt.isoformat(timespec='seconds')
            future_blocked = (now_dt + dt.timedelta(hours=3)).isoformat(timespec='seconds')
            sid_blocked = 'nankai'
            sid_deferred = 'qust-announcements'
            oldest_blocked = '2026-11-18T08:00:00+08:00'
            oldest_deferred = '2026-11-20T09:00:00+08:00'
            pending_map = {
                sid_blocked: [
                    {'url': 'https://career.nankai.edu.cn/correcruit/content/id/1.html', 'detail_queued_at': oldest_blocked},
                    {'url': 'https://career.nankai.edu.cn/correcruit/content/id/2.html', 'detail_queued_at': '2026-11-25T10:00:00+08:00'},
                ],
                sid_deferred: [
                    {'url': 'https://school.gxjy.sdei.edu.cn/qust/detail/1', 'detail_queued_at': oldest_deferred},
                ],
            }
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': {},
                    'sources': {
                        sid_blocked: {'id': sid_blocked, 'status': 'blocked', 'blocked_until': future_blocked},
                        sid_deferred: {'id': sid_deferred, 'status': 'ok', 'last_success_at': now},
                    },
                    'pending': pending_map,
                    'last_run_at': now,
                },
            )
            # Pick a rotation group that excludes qust (qust is in group 2 -> choose group 1)
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources=f'{sid_blocked},{sid_deferred}',
                pages=1,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=False,
                head_only=False,
                deep_scan=False,
                sdei_group=1,
            )
            with patch.object(c, 'fetch', side_effect=AssertionError('unexpected network')), \
                 patch.object(c, 'sdei_list', side_effect=AssertionError('unexpected list')):
                self.assertEqual(c.run(args), 0)

            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(state['sources'][sid_blocked]['status'], 'blocked')
            self.assertEqual(state['sources'][sid_blocked]['pending_details'], 2)
            self.assertEqual(state['sources'][sid_blocked]['oldest_pending_at'], oldest_blocked)
            self.assertEqual(state['sources'][sid_deferred]['status'], 'deferred')
            self.assertEqual(state['sources'][sid_deferred]['pending_details'], 1)
            self.assertEqual(state['sources'][sid_deferred]['oldest_pending_at'], oldest_deferred)

            snapshot = json.loads((Path(tmp) / 'jobs.json').read_text(encoding='utf-8'))
            report = audit(snapshot, now_dt)
            self.assertEqual(report['pending_details'], 3)
            by_id = {s['id']: s for s in report['sources']}
            self.assertEqual(by_id[sid_blocked]['pending_details'], 2)
            self.assertEqual(by_id[sid_blocked]['oldest_pending_at'], oldest_blocked)
            self.assertEqual(by_id[sid_deferred]['pending_details'], 1)

            # Verify zero-out round is still reported in ci_collect.write_report
            report_path = Path(tmp) / 'summary.md'
            with patch.dict(os.environ, {'GITHUB_STEP_SUMMARY': str(report_path)}):
                ci_collect.write_report(
                    Path(tmp),
                    0,
                    {
                        'sources': {
                            sid_blocked: {
                                'id': sid_blocked,
                                'name': '山财大具体岗位',
                                'status': 'ok',
                                'pending_before': 45,
                                'pending_added': 0,
                                'pending_completed': 5,
                                'pending_expired_pruned': 40,
                                'pending_details': 0,
                                'oldest_pending_at': None,
                                'coverage': 'ok',
                            }
                        },
                        'jobs': {},
                        'last_run_at': now,
                    },
                )
            summary_md = report_path.read_text(encoding='utf-8')
            self.assertIn('山财大具体岗位', summary_md)
            self.assertIn('实抓补齐 -5', summary_md)
            self.assertIn('跨校复用 -0', summary_md)
            self.assertIn('过期移除 -40', summary_md)
            self.assertIn('剩余 0', summary_md)

    def test_worker_stops_before_hard_timeout_and_keeps_detail_for_next_run(self):
        sid = 'jobsdufe-positions'
        item = {'url': 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/1',
                'title': '示例单位 · 工程师', 'kind': '具体岗位', 'published_at': dt.datetime.now(c.TZ).date().isoformat()}
        with TemporaryDirectory() as tmp, patch.object(c, 'fetch') as fetch:
            c.atomic_json(Path(tmp) / 'state.json', {'jobs': {}, 'sources': {}, 'pending': {sid: [item]}})
            c.run(SimpleNamespace(data_dir=tmp, public_dir=tmp, sources=sid, pages=2, days=30,
                refresh_hours=72, probe_budget=0, state_only=True, drain_queue_only=True, worker_budget=5))
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            fetch.assert_not_called()
            self.assertEqual(state['sources'][sid]['status'], 'partial')
            self.assertEqual(state['sources'][sid]['detail_budget_deferred'], 1)
            self.assertEqual([r['url'] for r in state['pending'][sid]], [item['url']])

    def test_drain_queue_only_skips_list_pagination_and_prunes_expired_separately(self):
        with TemporaryDirectory() as tmp:
            now_dt = dt.datetime.now(c.TZ)
            now = now_dt.isoformat(timespec='seconds')
            today = now_dt.date().isoformat()
            past_end = (now_dt.date() - dt.timedelta(days=5)).isoformat()
            future_end = (now_dt.date() + dt.timedelta(days=30)).isoformat()
            sid = 'jobsdufe-positions'
            pending = [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/exp-{i}',
                    'title': f'过期企业{i} · 岗位',
                    'published_at': past_end,
                    'kind': '具体岗位',
                    'structured': {'companyName': f'过期企业{i}', 'jobsort2': '岗位', 'endtime': past_end},
                    'detail_queued_at': (now_dt - dt.timedelta(days=10)).isoformat(timespec='seconds'),
                }
                for i in range(3)
            ] + [
                {
                    'url': f'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/act-{i}',
                    'title': f'活跃企业{i} · 研发工程师',
                    'published_at': today,
                    'kind': '具体岗位',
                    'structured': {'companyName': f'活跃企业{i}', 'jobsort2': '研发工程师', 'endtime': future_end},
                    'detail_queued_at': (now_dt - dt.timedelta(days=2)).isoformat(timespec='seconds'),
                }
                for i in range(4)
            ]
            stub_id = c.item_id(pending[0])
            stub = {
                'id': stub_id,
                'source_id': sid,
                'title': pending[0]['title'],
                'source_url': pending[0]['url'],
                'classification_note': '仅核实列表标题和发布日期；详情与资格待核对。',
                'last_verified_at': now,
            }
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': {stub_id: stub},
                    'sources': {
                        sid: {
                            'id': sid,
                            'resume_page': 14,
                            'patrol_page': 2,
                            'total_items': 1238,
                            'list_complete': False,
                        }
                    },
                    'pending': {sid: pending},
                    'last_run_at': now,
                },
            )
            detail_calls = []

            def fake_fetch(url, **kwargs):
                detail_calls.append(url)
                return (
                    '<div id="zoom"><p>单位名称：活跃企业</p><p>工作地点：山东省济南市</p>'
                    '<p>学历要求：本科及以上</p><p>岗位职责：负责核心系统研发与测试工作。</p></div>'
                )

            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources=sid,
                pages=2,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=10,
                state_only=True,
                head_only=False,
                drain_queue_only=True,
                deep_scan=False,
            )
            with patch.object(c, 'sdei_list', side_effect=AssertionError('must not read list pages in drain-queue-only mode')), \
                 patch.object(c, 'fetch', side_effect=fake_fetch):
                code = c.run(args)

            self.assertEqual(code, 0)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertIn(stub_id, state['jobs'])
            st = state['sources'][sid]
            self.assertEqual(st['status'], 'ok')
            self.assertEqual(st['pages'], 0)
            self.assertEqual(st['resume_page'], 14)
            self.assertTrue(st.get('drain_queue_only'))
            self.assertEqual(len(detail_calls), 4)
            self.assertTrue(all('exp-' not in u for u in detail_calls))
            self.assertEqual(st['pending_before'], 7)
            self.assertEqual(st['pending_added'], 0)
            self.assertEqual(st['pending_completed'], 4)
            self.assertEqual(st['pending_completed_fetched'], 4)
            self.assertEqual(st['pending_completed_reused'], 0)
            self.assertEqual(st['pending_cache_dequeued'], 0)
            self.assertEqual(st['pending_expired_pruned'], 3)
            self.assertEqual(st['pending_drained'], 7)
            self.assertEqual(st['pending_details'], 0)

    def test_same_school_cache_dequeue_is_counted_separately_from_fetched(self):
        with TemporaryDirectory() as tmp:
            now_dt = dt.datetime.now(c.TZ)
            now = now_dt.isoformat(timespec='seconds')
            today = now_dt.date().isoformat()
            future_end = (now_dt.date() + dt.timedelta(days=30)).isoformat()
            sid = 'jobsdufe-positions'
            url = 'https://school.gxjy.sdei.edu.cn/jobsdufe/school/companyissueinfo/edit1/cached-1'
            queued_item = {
                'url': url,
                'title': '本校已核实企业 · 算法工程师',
                'published_at': today,
                'kind': '具体岗位',
                'structured': {'companyName': '本校已核实企业', 'jobsort2': '算法工程师', 'endtime': future_end},
                'detail_queued_at': (now_dt - dt.timedelta(days=1)).isoformat(timespec='seconds'),
            }
            from collection_plan import listing_signature
            existing_job = {
                'id': c.item_id(queued_item),
                'source_id': sid,
                'source_url': url,
                'title': queued_item['title'],
                'company': '本校已核实企业',
                'kind': '具体岗位',
                'published_at': today,
                'first_seen_at': now,
                'last_verified_at': now,
                'detail_verified_at': now,
                'detail_verification': 'verified',
                'cities': ['济南'],
                'deadline': future_end,
                'body': '已核实详情内容。',
                'listing_signature': listing_signature(queued_item),
            }
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': {existing_job['id']: existing_job},
                    'sources': {sid: {'id': sid, 'status': 'ok'}},
                    'pending': {sid: [queued_item]},
                    'last_run_at': now,
                },
            )
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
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
            with patch.object(c, 'fetch', side_effect=AssertionError('must not fetch fresh same-school cached detail')):
                code = c.run(args)
            self.assertEqual(code, 0)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            st = state['sources'][sid]
            self.assertEqual(st['parsed'], 0)
            self.assertEqual(st['cached'], 1)
            self.assertEqual(st['pending_before'], 1)
            self.assertEqual(st['pending_added'], 0)
            self.assertEqual(st['pending_completed'], 0)
            self.assertEqual(st['pending_completed_fetched'], 0)
            self.assertEqual(st['pending_completed_reused'], 0)
            self.assertEqual(st['pending_cache_dequeued'], 1)
            self.assertEqual(st['pending_expired_pruned'], 0)
            self.assertEqual(st['pending_drained'], 1)
            self.assertEqual(st['pending_details'], 0)

    def test_scan_plan_interleaves_high_backlog_3_to_1_with_runnable_normal_and_rotates(self):
        schools = [
            {'id': 's1-positions', 'adapter': 'sdei', 'channel': 'positions', 'school': 's1'},
            {'id': 's2-positions', 'adapter': 'sdei', 'channel': 'positions', 'school': 's2'},
            {'id': 's3-positions', 'adapter': 'sdei', 'channel': 'positions', 'school': 's3'},
            {'id': 's4-positions', 'adapter': 'sdei', 'channel': 'positions', 'school': 's4'},
            {'id': 's1-announcements', 'adapter': 'sdei', 'channel': 'announcements', 'school': 's1'},
            {'id': 's2-announcements', 'adapter': 'sdei', 'channel': 'announcements', 'school': 's2'},
            {'id': 's3-announcements', 'adapter': 'sdei', 'channel': 'announcements', 'school': 's3'},
        ]
        pending_counts = {
            's1-positions': 479,
            's2-positions': 305,
            's3-positions': 255,
            's4-positions': 120,
            's1-announcements': 2,
            's2-announcements': 0,
            's3-announcements': 0,
        }
        last_bf = {
            's1-positions': '2026-12-01T00:45:00+08:00',
            's2-positions': '2026-11-30T10:00:00+08:00',
            's3-positions': '2026-12-01T00:45:00+08:00',
            's4-positions': '2026-12-02T17:00:00+08:00',
            's1-announcements': '2026-11-29T00:00:00+08:00',
            's2-announcements': '2026-11-28T00:00:00+08:00',
            's3-announcements': '2026-11-30T00:00:00+08:00',
        }
        plan = scan_plan(
            schools,
            lambda s: s['id'],
            freshness_first=True,
            backfill_priority=lambda s: (last_bf[s['id']], s['id']),
            pending_counts=pending_counts,
            active_sdei_schools={'s1', 's3'},  # s2-announcements is rotation-deferred
        )
        backfills = [s['id'] for s, head in plan if not head]
        # High backlog ordered by (last_bf, -pending): s2(Nov30), s1(Dec1, 479), s3(Dec1, 255), s4(Dec2)
        # Runnable normal ordered ahead of inactive s2-announcements: s1-ann, s3-ann, then s2-ann
        # Interleaved 3:1 -> [s2-pos, s1-pos, s3-pos, s1-ann, s4-pos, s3-ann, s2-ann]
        self.assertEqual(
            backfills,
            ['s2-positions', 's1-positions', 's3-positions', 's1-announcements', 's4-positions', 's3-announcements', 's2-announcements'],
        )


if __name__ == '__main__':
    unittest.main()
