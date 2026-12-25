import json
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect as c
import ci_collect as ci
import snapshot_assets as assets
import stage_public
import download_public
from test_ci_collect import fixture


class SnapshotShardsTests(unittest.TestCase):
    def test_split_roundtrip_preserves_all_records_and_search(self):
        state = fixture()
        original = next(iter(state['jobs'].values()))
        for i in range(4):
            identifier = f'{i:02x}' + '123456789012345678'
            state['jobs'][identifier] = dict(original, id=identifier, title=f'独立岗位{i}',
                                           company=f'企业{i}', body='全文保留' * 200,
                                           source_url=f'https://example.org/{i}')
        chunker = assets.chunks
        with TemporaryDirectory() as tmp, patch('socket.socket.connect', side_effect=AssertionError('Network forbidden')):
            root = Path(tmp)
            with patch.object(assets, 'chunks', side_effect=lambda rows, **kwargs: chunker(rows, 1200, first_budget=600)):
                full = c.export_snapshot(state, root / 'public')
            disk = ci.read_json(root / 'public/jobs.json')
            self.assertEqual(disk['jobs'], [])
            self.assertEqual(disk['schema_version'], 3)
            load = lambda path: ci.read_json(root / 'public' / path.lstrip('/'))
            hydrated = assets.hydrate_index(disk, load)
            self.assertEqual(hydrated['jobs'], full['jobs'])
            ci._snapshot_checks(disk, root / 'public')
            restored = ci.snapshot_state(disk, load)
            self.assertEqual(set(restored['jobs']), set(state['jobs']))
            ci.prepare(root / 'public', root / 'data', '')
            self.assertEqual(set(ci.read_json(root/'data/state.json')['jobs']), set(state['jobs']))
            search = {}
            for url in [disk['search_url'], *disk.get('search_shards', [])]:
                search.update(load(url)['jobs'])
            self.assertEqual(set(search), {j['id'] for j in full['jobs']})
            c.atomic_json(root / 'dist/server/wrangler.json', {'assets': {'directory': '../client'}})
            stage_public.stage(root / 'public', root / 'dist')
            for path in assets.asset_paths(disk):
                self.assertEqual((root/'public'/path.lstrip('/')).read_bytes(),
                                 (root/'dist/client'/path.lstrip('/')).read_bytes())
            def response(request, **kwargs):
                path = request.full_url.removeprefix('https://example.org/')
                return io.BytesIO((root/'public'/path).read_bytes())
            with patch.object(download_public, 'urlopen', side_effect=response):
                download_public.download('https://example.org', root/'copied')
            for path in assets.asset_paths(disk) | {'jobs.json', 'snapshot-manifest.json'}:
                self.assertEqual((root/'public'/path.lstrip('/')).read_bytes(),
                                 (root/'copied'/path.lstrip('/')).read_bytes())
            broken = dict(disk, index_count=disk['index_count'] + 1)
            with self.assertRaisesRegex(ValueError, 'incomplete'):
                assets.hydrate_index(broken, load)
            with patch.object(stage_public, 'MAX_ASSET_BYTES', 10):
                with self.assertRaisesRegex(ValueError, '25 MiB'):
                    stage_public.stage(root / 'public', root / 'dist')

    def test_export_snapshot_prunes_stale_job_assets_only(self):
        state = fixture()
        with TemporaryDirectory() as tmp:
            public = Path(tmp) / 'public'
            c.export_snapshot(state, public)
            first_disk = ci.read_json(public / 'jobs.json')
            first_assets = assets.asset_paths(first_disk)
            unmanaged = public / 'job-assets' / 'custom-note.json'
            unmanaged.write_text('{"keep":true}', encoding='utf-8')

            only_id = next(iter(state['jobs']))
            state['jobs'][only_id] = dict(state['jobs'][only_id], title='更新后标题-触发新分片哈希')
            c.export_snapshot(state, public)
            second_disk = ci.read_json(public / 'jobs.json')
            second_assets = assets.asset_paths(second_disk)

            stale = first_assets - second_assets
            self.assertTrue(stale)
            for rel in stale:
                self.assertFalse((public / rel.lstrip('/')).exists(), f'stale asset not pruned: {rel}')
            for rel in second_assets:
                self.assertTrue((public / rel.lstrip('/')).exists(), f'active asset missing: {rel}')
            self.assertTrue(unmanaged.exists())
            ci._snapshot_checks(second_disk, public)

    def test_search_shards_separate_active_expired_and_preserve_historical_hashes(self):
        base_state = fixture()
        template = next(iter(base_state['jobs'].values()))

        def make_job(jid, *, source_id, company, published_at, deadline, body, listing_status='active'):
            return dict(
                template,
                id=jid,
                source_id=source_id,
                company=company,
                title=f'{company}岗位-{jid[:6]}',
                published_at=published_at,
                first_seen_at=f'{published_at}T08:00:00+08:00',
                updated_at=f'{published_at}T08:00:00+08:00',
                deadline=deadline,
                listing_status=listing_status,
                body=body,
                source_url=f'https://example.org/{jid}',
            )

        jobs = {
            'aa000000000000000001': make_job(
                'aa000000000000000001',
                source_id='src-b',
                company='乙企业',
                published_at='2026-10-12',
                deadline='2027-06-01',
                body='历史在招正文甲',
            ),
            'aa000000000000000002': make_job(
                'aa000000000000000002',
                source_id='src-a',
                company='甲企业',
                published_at='2026-10-15',
                deadline='2027-06-01',
                body='历史在招正文乙',
            ),
            'aa000000000000000003': make_job(
                'aa000000000000000003',
                source_id='src-c',
                company='丙企业',
                published_at='2026-12-05',
                deadline='2027-06-01',
                body='当月在招正文丙',
            ),
            'bb000000000000000001': make_job(
                'bb000000000000000001',
                source_id='src-a',
                company='已截止甲',
                published_at='2026-09-10',
                deadline='2026-10-01',
                body='历史已截止正文',
            ),
            'bb000000000000000002': make_job(
                'bb000000000000000002',
                source_id='src-b',
                company='已撤回乙',
                published_at='2026-12-01',
                deadline='2027-06-01',
                body='当月已撤回正文',
                listing_status='withdrawn',
            ),
        }
        state1 = dict(base_state, last_run_at='2026-12-10T10:00:00+08:00', jobs=jobs)
        with TemporaryDirectory() as tmp:
            pub = Path(tmp) / 'public'
            c.export_snapshot(state1, pub)
            disk1 = ci.read_json(pub / 'jobs.json')
            ci._snapshot_checks(disk1, pub)
            shards1 = [disk1['search_url'], *disk1.get('search_shards', [])]
            active_ids = {'aa000000000000000001', 'aa000000000000000002', 'aa000000000000000003'}
            expired_ids = {'bb000000000000000001', 'bb000000000000000002'}
            hist_active_shard = None
            hist_expired_shard = None
            for rel in shards1:
                shard_jobs = ci.read_json(pub / rel.lstrip('/'))['jobs']
                keys = set(shard_jobs)
                # Active and expired jobs must NEVER share a shard
                self.assertFalse(keys & active_ids and keys & expired_ids, f'mixed shard: {rel} -> {keys}')
                if 'aa000000000000000001' in keys:
                    hist_active_shard = rel
                    # Source-grouped ordering inside JSON dict puts src-a before src-b
                    self.assertEqual(list(shard_jobs.keys()), ['aa000000000000000002', 'aa000000000000000001'])
                if 'bb000000000000000001' in keys:
                    hist_expired_shard = rel
            self.assertIsNotNone(hist_active_shard)
            self.assertIsNotNone(hist_expired_shard)

            # Round 2: add new current-month active job -> both historical active & expired shards stay hash-identical!
            jobs2 = dict(jobs)
            jobs2['aa000000000000000004'] = make_job(
                'aa000000000000000004',
                source_id='src-d',
                company='新增当月企业',
                published_at='2026-12-11',
                deadline='2027-06-01',
                body='新增当月正文',
            )
            state2 = dict(base_state, last_run_at='2026-12-11T10:00:00+08:00', jobs=jobs2)
            c.export_snapshot(state2, pub)
            disk2 = ci.read_json(pub / 'jobs.json')
            ci._snapshot_checks(disk2, pub)
            shards2 = [disk2['search_url'], *disk2.get('search_shards', [])]
            self.assertIn(hist_active_shard, shards2)
            self.assertIn(hist_expired_shard, shards2)


if __name__ == '__main__':
    unittest.main()
