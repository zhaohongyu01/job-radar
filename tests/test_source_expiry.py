import contextlib
import datetime as dt
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect as c
import ci_collect as ci

NOTICE = '<html><title>跳转提示</title><body>操作失败！ 该信息已过期！</body></html>'
SOURCE = next(s for s in c.SOURCES if s['id'] == 'nankai')
ITEM = {'url': 'https://career.nankai.edu.cn/correcruit/content/id/119975.html', 'title': '历史招聘', 'published_at': '2026-10-01'}


class SourceExpiryTests(unittest.TestCase):
    def test_only_official_expiry_notice_is_terminal_not_blank_or_login(self):
        with self.assertRaises(c.SourceDetailExpired):
            c.parse_detail(NOTICE, ITEM, SOURCE)
        for html in ['<title>跳转提示</title>请登录', '<title>招聘公告</title>操作失败！该信息已过期！', '<html></html>']:
            with self.assertRaises(ValueError) as error:
                c.parse_detail(html, ITEM, SOURCE)
            self.assertNotIsInstance(error.exception, c.SourceDetailExpired)

    def test_official_expiry_keeps_history_and_removes_pending_without_false_parse_success(self):
        recent_item = dict(ITEM, published_at=(c.dt.datetime.now(c.TZ).date() - c.dt.timedelta(days=2)).isoformat())
        with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            args = SimpleNamespace(data_dir=directory, public_dir=directory, sources='nankai', pages=1, days=180,
                refresh_hours=72, nankai_area=0, target_city='', offerjack_pages=1, probe_budget=0, state_only=True)
            with patch.object(c, 'fetch', return_value=NOTICE), patch.object(c, 'nankai_list', return_value=([recent_item], 1)):
                c.run(args)
            state = json.loads((Path(directory) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(state['pending']['nankai'], [])
            self.assertEqual(state['sources']['nankai']['parsed'], 0)
            self.assertEqual(state['sources']['nankai']['detail_expired'], 2)  # includes the fixed discovery seed
            self.assertTrue(all(j['listing_status'] == 'withdrawn' for j in state['jobs'].values()))
            with patch.object(c, 'fetch', return_value=NOTICE), patch.object(c, 'nankai_list', return_value=([recent_item], 1)):
                c.run(args)
            refreshed = json.loads((Path(directory) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(refreshed['sources']['nankai']['cached'], 2)
            self.assertEqual(refreshed['sources']['nankai']['detail_attempted'], 0)
            self.assertEqual(refreshed['pending']['nankai'], [])

    def test_jinan_rechecks_persistent_404_and_retires_only_confirmed_missing_link(self):
        url = 'https://www.jinan.gov.cn/art/missing.html'
        item = dict(url=url, title='历史招聘公告', published_at='2026-07-21', detail_failures=10,
                    detail_retry_after='2099-12-31T00:00:00+08:00')
        prior = dict(errors=[dict(url=url, reason='HTTP Error 404: Not Found')])
        with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            args = SimpleNamespace(data_dir=directory, public_dir=directory, sources='jinan', pages=1,
                days=180, refresh_hours=72, target_city='', drain_queue_only=True, probe_budget=0, state_only=True)
            for error, remaining in [(c.urllib.error.HTTPError(url, 404, 'Not Found', {}, None), 0),
                                     (TimeoutError('temporary outage'), 1)]:
                c.atomic_json(root / 'state.json', dict(jobs={}, sources={'jinan': prior}, pending={'jinan': [item]}))
                with patch.object(c, 'fetch', side_effect=error) as fetch:
                    c.run(args)
                fetch.assert_called_once()
                state = ci.read_json(root / 'state.json')
                self.assertEqual(len(state['pending']['jinan']), remaining)
                self.assertFalse(any(c.publishable_job(job) for job in state['jobs'].values()))

    def test_hrss_jinan_cms_retires_persistent_external_404_but_keeps_transient_400(self):
        url = 'https://www.jndsyy.cn/Public/Open/Content/11687/55'
        published = (dt.datetime.now(c.TZ) - dt.timedelta(days=5)).date().isoformat()
        item = dict(url=url, title='济南医院公开招聘公告', published_at=published, detail_failures=3,
                    detail_retry_after='2099-12-31T00:00:00+08:00')
        prior = dict(errors=[dict(url=url, reason='HTTP Error 404: Not Found')])
        with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            args = SimpleNamespace(data_dir=directory, public_dir=directory, sources='hrss', pages=1,
                days=180, refresh_hours=72, target_city='', drain_queue_only=True, probe_budget=0, state_only=True)
            for error, remaining in [
                (c.urllib.error.HTTPError(url, 404, 'Not Found', {}, None), 0),
                (c.urllib.error.HTTPError(url, 400, 'Bad Request', {}, None), 1),
            ]:
                c.atomic_json(root / 'state.json', dict(jobs={}, sources={'hrss': prior}, pending={'hrss': [dict(item)]}))
                with patch.object(c, 'fetch', side_effect=error) as fetch:
                    c.run(args)
                fetch.assert_called_once()
                state = ci.read_json(root / 'state.json')
                self.assertEqual(len(state['pending']['hrss']), remaining)

    def test_missing_historical_pages_do_not_block_or_outlive_a_readable_announcement(self):
        items = [dict(ITEM, url=ITEM['url'].replace('119975', str(n)), title=f'招聘公告 {n}')
                 for n in (119051, 118584, 119975)]
        html = '<div class="zpnr">招聘岗位：软件工程师，工作地点：济南市。请到原单位网站投递简历。</div>'
        stamp = '2026-10-02T10:00:00+08:00'
        jobs, _ = c.merge({}, [c.parse_detail(html, i, SOURCE) for i in items], stamp)
        ids = [c.item_id(i) for i in items]
        codes = {items[0]['url']: 404, items[1]['url']: 410}

        def fetch(url, **kwargs):
            if url in codes:
                raise c.urllib.error.HTTPError(url, codes[url], 'missing', {}, None)
            return html

        with TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            root = Path(directory)
            c.atomic_json(root / 'state.json', {'jobs': jobs, 'sources': {}, 'pending': {'nankai': items}})
            args = SimpleNamespace(data_dir=directory, public_dir=directory, sources='nankai', pages=1,
                days=180, refresh_hours=0, nankai_area=0, target_city='', offerjack_pages=1,
                drain_queue_only=True, detail_failure_limit=2)
            with patch.object(c, 'fetch', side_effect=fetch):
                c.run(args)
            state = ci.read_json(root / 'state.json')
            stats = state['sources']['nankai']
            self.assertEqual((stats['status'], stats['detail_failed'], stats['parsed'], stats['detail_skipped']),
                             ('partial', 2, 1, 0))
            self.assertEqual({i['url'] for i in state['pending']['nankai']}, set(codes))
            self.assertEqual({j['id'] for j in ci.read_json(root / 'jobs.json')['jobs']}, {ids[2]})
            for key in ids[:2]:
                self.assertEqual(state['jobs'][key]['last_verified_at'], stamp)
                self.assertEqual(state['jobs'][key]['body'], jobs[key]['body'])
            with patch.object(c, 'fetch', return_value=html):
                c.run(args)
            self.assertEqual({j['id'] for j in ci.read_json(root / 'jobs.json')['jobs']}, set(ids))
            self.assertFalse(ci.read_json(root / 'state.json')['pending']['nankai'])

    def test_timeout_recovery_does_not_requeue_or_count_terminal_notice_as_parsed_detail(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            prior = {'jobs': {}, 'sources': {}, 'pending': {'nankai': [ITEM]}}
            (root / 'state.json').write_text(json.dumps(prior), encoding='utf-8')
            (root / 'checkpoint.json').write_text(json.dumps({'source': SOURCE, 'pending': [ITEM], 'run_at': '2026-11-02T12:00:00+08:00'}), encoding='utf-8')
            job = c.parse_detail('<div id="zoom">来源明确提示信息过期。</div>', ITEM, {'id': 'fallback', 'name': SOURCE['name']})
            job.update(source_id='nankai', listing_status='withdrawn')
            (root / 'progress.jsonl').write_text(json.dumps({'job': job, 'url': ITEM['url'], 'verified': False, 'terminal': True}) + '\n', encoding='utf-8')
            recovered = ci.recover_source(root, SOURCE, prior, '2026-11-02T12:00:00+08:00', -1, True)
            self.assertEqual(recovered['pending']['nankai'], [])
            self.assertEqual(recovered['sources']['nankai']['parsed'], 0)
            self.assertEqual(recovered['sources']['nankai']['detail_expired'], 1)
            self.assertEqual(recovered['jobs'][job['id']]['listing_status'], 'withdrawn')


if __name__ == '__main__':
    unittest.main()
