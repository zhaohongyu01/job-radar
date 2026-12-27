import datetime as dt
from pathlib import Path
import sys
import contextlib
import io
import json
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import diagnose_sdnu_calendar as probe
import sdnu_calendar as calendar


class DiagnosticTests(unittest.TestCase):
    def test_offline_calendar_only_clears_matched_queue_and_keeps_backoff(self):
        sid = calendar.SOURCE['id']
        now = dt.datetime.now(probe.collector.TZ).replace(microsecond=0)
        url = 'http://www.yjsjy.sdnu.edu.cn/info/1031/98471.htm'
        item = {'url': url, 'title': '示例单位宣讲会'}
        queue = [item, dict(item, url=url.replace('98471', '90000'))]
        state = dict(jobs={}, sources={sid: {'status': 'backoff'}}, pending={sid: queue})
        event = dict(article='98471', title=item['title'], published=now.date().isoformat(),
                     date=(now.date() + dt.timedelta(days=1)).isoformat(), start='14:00', venue='千佛山校区报告厅')
        def apply(stamp):
            calendar.supplement(state, json.dumps(dict(observed_at=stamp.isoformat(), events=[event])))
        apply(now - dt.timedelta(days=2))
        self.assertFalse(state['jobs'])
        apply(now)
        self.assertEqual(state['pending'][sid], queue[1:])
        self.assertEqual(state['sources'][sid]['status'], 'backoff')
        self.assertEqual(state['sources'][sid]['pending_completed_reused'], 1)
        job = state['jobs'][probe.collector.item_id(item)]
        self.assertEqual(job['talk_event']['venue'], event['venue'])
        self.assertEqual(job['last_verified_at'], now.isoformat())
        event['venue'] = '不应覆盖'
        apply(now - dt.timedelta(minutes=1))
        self.assertEqual(state['jobs'][job['id']]['talk_event']['venue'], '千佛山校区报告厅')

    def test_production_first_list_timeout_stops_without_spending_detail_requests(self):
        with TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            args = SimpleNamespace(data_dir=tmp, public_dir=tmp, sources='sdnu-graduate-talks',
                pages=1, days=30, refresh_hours=72, nankai_area=0, target_city='',
                offerjack_pages=1, probe_budget=0, state_only=True)
            with patch.object(probe.collector, 'fetch', side_effect=TimeoutError('list timeout')) as fetch:
                probe.collector.run(args)
            source = json.loads((Path(tmp)/'state.json').read_text(encoding='utf-8'))['sources']['sdnu-graduate-talks']
        self.assertEqual(source['status'], 'failed')
        self.assertEqual(source['pages'], 0)
        self.assertEqual(source['detail_attempted'], 0)
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs, {'timeout': 6, 'retries': 0})

    def test_persisted_host_cooldown_makes_no_request(self):
        until = (dt.datetime.now(probe.collector.TZ) + dt.timedelta(hours=1)).isoformat()
        with patch.object(probe.collector, 'fetch') as fetch:
            result = probe.diagnose({'sources': {'sdnu-graduate-talks': {'blocked_until': until}}})
        self.assertEqual(result['result'], 'cooldown')
        fetch.assert_not_called()

    def test_single_list_read_cannot_fetch_details_or_invent_events(self):
        with patch.object(probe.collector, 'fetch', return_value='list') as fetch, patch.object(
            probe.collector, 'sdnu_graduate_list', return_value=[{'published_at': '2026-10-21'}]):
            result = probe.diagnose({'sources': {}})
        self.assertEqual(result['result'], 'list_verified')
        self.assertEqual(result['rows'], 1)
        self.assertEqual(result['latest_publication'], '2026-10-21')
        fetch.assert_called_once()
        self.assertEqual(fetch.call_args.kwargs, {'timeout': 6, 'retries': 0})

    def test_invalid_baseline_fails_closed(self):
        with patch.object(probe.collector, 'fetch') as fetch:
            with self.assertRaises(ValueError):
                probe.diagnose({})
        fetch.assert_not_called()
