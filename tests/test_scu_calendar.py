"""Sichuan University official upcoming campus talk calendar tests."""
import contextlib
import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import collect as c
from external_calendars import scu_calendar, check_scu_robots
from city_registry import resolve_event_city

SOURCE = next(row for row in c.SOURCES if row['id'] == 'scu-talks')


def offline_doc(page=1, total_pages=1):
    pager = (
        f'<a href="/index/index/employ.html?type=1&amp;page={total_pages}">{total_pages}</a>'
        if total_pages > 1
        else ''
    )
    return f"""
    <html><body>
      <div class="nav">
        <a href="/index/index/employ.html?type=1">线下宣讲（未开始）</a>
        <a href="/index/index/employ.html?type=3">线上宣讲（未开始）</a>
      </div>
      <div class="asan-page_con" id="mycontent">
        <ul>
          <li>
            <span class="list1_time">举办日期</span>
            <span class="list1_time">举办地点</span>
            <a href="javascript:;">单位名称</a>
          </li>
          <li>
            <span class="list1_time">2026-12-0{page}【15:20:00-17:20:00】</span>
            <span class="list1_time">望江校区就业指导中心215室</span>
            <a href="/index/index/employdetail.html?data=OFFLINE_TOKEN_{page}_AAAAAA">示例制造集团2027校园宣讲会</a>
          </li>
          <li>
            <span class="list1_time">2026-12-0{page + 1}【09:20:00-11:20:00】</span>
            <span class="list1_time">华西校区临床医学教学楼202</span>
            <a href="/index/index/employdetail.html?data=OFFLINE_TOKEN_{page}_BBBBBB">示例医学中心2027校招</a>
          </li>
        </ul>
      </div>
      {pager}
    </body></html>
    """


def online_doc():
    return """
    <html><body>
      <div class="nav">
        <a href="/index/index/employ.html?type=1">线下宣讲（未开始）</a>
        <a href="/index/index/employ.html?type=3">线上宣讲（未开始）</a>
      </div>
      <div class="asan-page_con" id="mycontent">
        <ul>
          <li>
            <span class="list1_time">举办日期</span>
            <a href="javascript:;">单位名称</a>
          </li>
          <li>
            <span class="list1_time">2026-12-03</span>
            <a href="/index/index/employdetail.html?data=ONLINE_TOKEN_1_CCCCCC">示例公益项目秋招空中宣讲会</a>
          </li>
        </ul>
      </div>
    </body></html>
    """


class ScuCalendarTests(unittest.TestCase):
    def test_parses_offline_and_online_events_with_chengdu_campus_city(self):
        off_items, off_pages = scu_calendar(offline_doc(total_pages=3), SOURCE, mode='offline')
        on_items, on_pages = scu_calendar(online_doc(), SOURCE, mode='online')
        self.assertEqual(off_pages, 3)
        self.assertEqual(on_pages, 1)
        self.assertEqual(len(off_items), 2)
        self.assertEqual(len(on_items), 1)

        ev1 = c.calendar_record(off_items[0], SOURCE)
        ev2 = c.calendar_record(off_items[1], SOURCE)
        ev_online = c.calendar_record(on_items[0], SOURCE)

        self.assertEqual(ev1['talk_event']['city'], '成都')
        self.assertEqual(ev1['talk_event']['school'], '四川大学')
        self.assertEqual(ev1['talk_event']['start_time'], '15:20')
        self.assertEqual(ev1['talk_event']['end_time'], '17:20')
        self.assertEqual(ev1['talk_event']['mode'], 'offline')
        self.assertEqual(ev1['cities'], [])
        self.assertEqual(ev2['talk_event']['city'], '成都')
        self.assertEqual(resolve_event_city('四川大学', '江安校区一教B101')[0], '成都')

        self.assertEqual(ev_online['talk_event']['mode'], 'online')
        self.assertIsNone(ev_online['talk_event']['city'])
        self.assertEqual(ev_online['talk_event']['date'], '2026-12-03')

    def test_fails_closed_on_changed_shell_or_bad_source(self):
        for bad in ('<html><body>请登录</body></html>', '<div>error</div>'):
            with self.assertRaises(ValueError):
                scu_calendar(bad, SOURCE)
        with self.assertRaises(ValueError):
            scu_calendar(offline_doc(), dict(SOURCE, url='https://other.edu.cn/employ.html'))

    def test_robots_enforced(self):
        with self.assertRaises(PermissionError):
            check_scu_robots(lambda *a, **k: 'User-agent: *\nDisallow: /', SOURCE)
        with self.assertRaises(ValueError):
            check_scu_robots(lambda *a, **k: '<html>blocked</html>', SOURCE)
        check_scu_robots(lambda *a, **k: 'User-agent: *\nDisallow:\n', SOURCE)
        check_scu_robots(
            lambda *a, **k: (_ for _ in ()).throw(urllib.error.HTTPError(a[0], 404, '', {}, None)),
            SOURCE,
        )

    def test_orchestration_publishes_upcoming_talks_without_detail_fetches(self):
        calls = []

        def fake_fetch(url, **kwargs):
            calls.append(url)
            if url.endswith('/robots.txt'):
                return 'User-agent: *\nDisallow:\n'
            if 'type=3' in url:
                return online_doc()
            return offline_doc(page=1, total_pages=1)

        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources='scu-talks',
                pages=5,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=True,
            )
            with patch.object(c, 'fetch', side_effect=fake_fetch):
                self.assertEqual(c.run(args), 0)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(len(state['jobs']), 3)
            self.assertEqual(state['pending']['scu-talks'], [])
            self.assertTrue(state['sources']['scu-talks']['list_complete'])
            self.assertFalse(any('employdetail' in u for u in calls))
            self.assertIn('scu-talks', c.SOURCE_PACKS['universities-b'])
            self.assertNotIn('scu-talks', c.SOURCE_PACKS['universities-a'])
            from collection_plan import scan_plan
            schools = [{'id': f'school-{i}', 'adapter': 'sdei', 'channel': 'announcements'} for i in range(6)]
            plan = scan_plan(schools + [SOURCE], lambda s: s['id'], True)
            self.assertEqual(plan[4], (SOURCE, False))

    def test_nav_without_valid_list_container_fails_closed(self):
        broken_list_html = """
        <html><body>
          <div class="nav">
            <a href="/index/index/employ.html?type=1">线下宣讲（未开始）</a>
            <a href="/index/index/employ.html?type=3">线上宣讲（未开始）</a>
          </div>
          <div class="redesigned-cards">
            <article>2026-12-05 某新改版DOM结构</article>
          </div>
        </body></html>
        """
        with self.assertRaises(ValueError):
            scu_calendar(broken_list_html, SOURCE, mode='offline')

        # Explicit empty table with intact header is accepted as legitimate 0 talks.
        empty_valid_html = """
        <html><body>
          <div class="nav">
            <a href="/index/index/employ.html?type=1">线下宣讲（未开始）</a>
          </div>
          <div class="asan-page_con" id="mycontent">
            <ul>
              <li>
                <span class="list1_time">举办日期</span>
                <span class="list1_time">举办地点</span>
                <a href="javascript:;">单位名称</a>
              </li>
            </ul>
          </div>
        </body></html>
        """
        items, pages = scu_calendar(empty_valid_html, SOURCE, mode='offline')
        self.assertEqual(items, [])
        self.assertEqual(pages, 1)

    def test_block_preserves_first_request_diagnostic(self):
        stages = []
        def fake_fetch(url, **kwargs):
            if url.endswith('/robots.txt'):
                return 'User-agent: *\nDisallow:\n'
            stages.append(kwargs['request_stage'])
            error = urllib.error.HTTPError(url, 403, 'Forbidden', {}, None)
            c.request_diagnostic(error, url, kwargs['request_stage'], 'GET', 0)
            raise error

        with TemporaryDirectory() as tmp, patch.object(c, 'fetch', side_effect=fake_fetch), \
                contextlib.redirect_stdout(io.StringIO()):
            c.run(SimpleNamespace(data_dir=tmp, public_dir=tmp, sources='scu-talks', pages=2, days=30,
                refresh_hours=72, nankai_area=0, target_city='', offerjack_pages=1, probe_budget=0, state_only=True))
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
        self.assertEqual(stages, ['scu_offline_list'])
        self.assertEqual(state['sources']['scu-talks']['request_diagnostic']['http_status'], 403)

    def test_online_503_preserves_offline_events_and_marks_partial(self):
        def fake_fetch(url, **kwargs):
            if url.endswith('/robots.txt'):
                return 'User-agent: *\nDisallow:\n'
            if 'type=3' in url:
                raise urllib.error.HTTPError(url, 503, 'Service Unavailable', {}, None)
            return offline_doc(page=1, total_pages=1)

        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            # Seed one pre-existing online event to ensure history is preserved too.
            seed_online = c.calendar_record(scu_calendar(online_doc(), SOURCE, mode='online')[0][0], SOURCE)
            seed_online['first_seen_at'] = '2026-12-01T10:00:00+08:00'
            seed_online['last_verified_at'] = '2026-12-01T10:00:00+08:00'
            c.atomic_json(
                Path(tmp) / 'state.json',
                {'jobs': {seed_online['id']: seed_online}, 'sources': {}, 'pending': {}, 'last_run_at': '2026-12-01T10:00:00+08:00'},
            )
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources='scu-talks',
                pages=2,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=True,
            )
            with patch.object(c, 'fetch', side_effect=fake_fetch):
                code = c.run(args)
            self.assertEqual(code, 2)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            # Both freshly scraped offline events AND the historical online event must be saved.
            self.assertEqual(len(state['jobs']), 3)
            self.assertIn(seed_online['id'], state['jobs'])
            src = state['sources']['scu-talks']
            self.assertEqual(src['status'], 'partial')
            self.assertFalse(src['list_complete'])
            self.assertTrue(any('线上列表采集失败' in e.get('reason', '') for e in src['errors']))

    def test_nas_runner_ignores_stale_cloud_waf_cooldown_on_scu_talks(self):
        import datetime as dt
        import os

        future_blocked = (dt.datetime.now(c.TZ) + dt.timedelta(hours=3)).isoformat(timespec='seconds')

        def fake_fetch(url, **kwargs):
            if url.endswith('/robots.txt'):
                return 'User-agent: *\nDisallow:\n'
            if 'type=3' in url:
                return online_doc()
            return offline_doc(page=1, total_pages=1)

        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            c.atomic_json(
                Path(tmp) / 'state.json',
                {
                    'jobs': {},
                    'sources': {
                        'scu-talks': {
                            'id': 'scu-talks',
                            'status': 'blocked',
                            'blocked_until': future_blocked,
                        }
                    },
                    'pending': {},
                    'last_run_at': '2026-12-02T15:50:00+08:00',
                },
            )
            args = SimpleNamespace(
                data_dir=tmp,
                public_dir=tmp,
                sources='scu-talks',
                pages=2,
                days=30,
                refresh_hours=72,
                nankai_area=0,
                target_city='',
                offerjack_pages=1,
                probe_budget=0,
                state_only=True,
            )
            with patch.dict(os.environ, {'JOB_RADAR_RUNNER': 'nas'}), patch.object(c, 'fetch', side_effect=fake_fetch):
                self.assertEqual(c.run(args), 0)
            state = json.loads((Path(tmp) / 'state.json').read_text(encoding='utf-8'))
            self.assertEqual(state['sources']['scu-talks']['status'], 'ok')
            self.assertEqual(len(state['jobs']), 3)


if __name__ == '__main__':
    unittest.main()
