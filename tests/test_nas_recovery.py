import datetime as dt
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import ci_collect as ci
import deploy_workers
import nas_queue


@patch.dict(os.environ, GITHUB_STEP_SUMMARY='')
class NasRecovery(unittest.TestCase):
    def test_upload_reports_successful_retry_throughput(self):
        steps = [dict(name=name, conclusion=result, started_at='2026-12-18T01:00:00Z',
                      completed_at='2026-12-18T01:00:10Z') for name, result in
                 [('Upload Shard State', 'failure'), ('Retry Shard State upload', 'success')]]
        artifact = dict(name='collector-shard-universities-b', size_in_bytes=1048576)
        with patch.object(nas_queue, 'job_for_attempt', return_value={'steps': steps}), \
                patch.object(nas_queue, 'api', return_value=json.dumps({'artifacts': [artifact]})), \
                patch.object(nas_queue, 'note') as note:
            nas_queue.report_upload()
        self.assertIn('上传 2 次', note.call_args.args[0])
        self.assertIn('102.4 KiB/s', note.call_args.args[0])

    def test_interrupted_shard_survives_clean_checkout_and_new_cloud_generation(self):
        sources = [{'id': sid, 'name': sid, 'url': 'https://example.org'} for sid in ('nankai', 'upc')]
        stamp = '2026-12-18T00:50:00+08:00'
        job = dict(id='new', source_id='nankai', fingerprint='abc', last_verified_at=stamp)
        first = dict(jobs={'new': job}, pending={'nankai': [{'url': 'https://example.org/a'}]},
                     sources={'nankai': dict(sources[0], status='ok', last_attempt_at=stamp)}, last_run_at=stamp)
        with TemporaryDirectory() as tmp, patch.object(ci, 'SOURCES', sources), \
                patch.object(ci, 'source_pack_ids', return_value=['nankai', 'upc']):
            root = Path(tmp)
            args = SimpleNamespace(data_dir=root/'first', source_pack='universities-b',
                                   nas_checkpoint=root/'volume/progress.json', refresh_hours=72)
            baseline = dict(jobs={}, sources={}, pending={}, last_run_at='2026-12-17T12:00:00+08:00')
            ci.atomic_json(args.data_dir/'state.json', baseline)
            with patch.object(ci, 'run_source', side_effect=[first, InterruptedError()]):
                with self.assertRaises(InterruptedError):
                    ci.collect(args)
            args.data_dir = root/'next'
            baseline['last_run_at'] = '2026-12-18T08:00:00+08:00'
            ci.atomic_json(args.data_dir/'state.json', baseline)

            def resume(source, prior, *_):
                if source['id'] == 'nankai':
                    self.assertEqual(prior['jobs']['new'], job)
                    self.assertEqual(prior['pending'], first['pending'])
                return dict(prior, sources={source['id']: dict(source, status='ok', last_attempt_at=stamp)})

            with patch.object(ci, 'run_source', side_effect=resume):
                ci.collect(args)
            staged = ci.read_json(args.nas_checkpoint)
            self.assertEqual(staged['base_generation'], baseline['last_run_at'])
            self.assertEqual(staged['jobs']['new'], job)
            self.assertEqual(ci.read_json(args.data_dir/'state.json'), baseline)
            baseline['sources']['nankai'] = {'last_attempt_at': baseline['last_run_at']}
            delta = dict(jobs={}, sources={}, pending={}, last_run_at=baseline['last_run_at'])
            ci.restore_nas_progress(args.nas_checkpoint, baseline, delta, {'nankai', 'upc'})
            self.assertNotIn('nankai', delta['sources'])
            self.assertIn('upc', delta['sources'])
            self.assertNotIn('nankai', delta['pending'])
            self.assertFalse(delta['jobs'])

    @patch.object(nas_queue, 'note')
    @patch.object(nas_queue, 'api')
    def test_cancel_only_if_still_waiting(self, api, note):
        queued = dict(id=1, name='collect', status='queued', conclusion=None,
                      created_at=(dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=31)).isoformat())
        with patch.dict(nas_queue.os.environ, GITHUB_RUN_ATTEMPT='1'):
            for still_queued in (True, False):
                current = queued if still_queued else dict(queued, status='in_progress', runner_id=1)
                api.reset_mock()
                api.side_effect = [json.dumps({'jobs': [dict(name='baseline-diagnostic', conclusion='skipped'), j]})
                                   for j in (queued, current)] + [b'']
                nas_queue.watch()
                self.assertEqual(any(call.args[0] == 'cancel' for call in api.call_args_list), still_queued)

    @patch.object(deploy_workers.time, 'sleep')
    @patch.object(deploy_workers.subprocess, 'run')
    def test_retry_only_transient_asset_uploads(self, run, sleep):
        bad = subprocess.CompletedProcess([], 1, 'POST /accounts/***/workers/assets/upload?base64=true -> 502 Bad Gateway')
        run.side_effect = [bad, subprocess.CompletedProcess([], 0, 'OK')]
        self.assertEqual(deploy_workers.deploy(), 0)
        sleep.assert_called_once_with(30)
        run.side_effect = [subprocess.CompletedProcess([], 1, 'Asset too large')]
        self.assertEqual(deploy_workers.deploy(), 1)
        run.side_effect = [bad] * 3
        self.assertEqual(deploy_workers.deploy(), 1)
        self.assertEqual(run.call_count, 6)
