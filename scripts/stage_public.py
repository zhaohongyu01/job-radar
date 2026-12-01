"""Bind the validated current snapshot to a separately built Cloudflare worker."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

try:
    from snapshot_assets import ASSET, EXAM_ASSET, EXAM_DETAIL_ASSET, asset_paths, exam_asset_paths, MAX_ASSET_BYTES
except ImportError:
    from scripts.snapshot_assets import ASSET, EXAM_ASSET, EXAM_DETAIL_ASSET, asset_paths, exam_asset_paths, MAX_ASSET_BYTES


def stage(public, dist):
    public, dist = Path(public).resolve(), Path(dist).resolve()
    config = json.loads((dist/'server/wrangler.json').read_text(encoding='utf-8'))
    destination = (dist/'server'/config['assets']['directory']).resolve()
    if not destination.is_relative_to(dist) or destination == dist:
        raise ValueError('Worker asset directory must stay inside dist')
    snapshot = json.loads((public/'jobs.json').read_text(encoding='utf-8'))
    metadata = json.loads((public/'snapshot-manifest.json').read_text(encoding='utf-8'))
    if hashlib.sha256((public/'jobs.json').read_bytes()).hexdigest() != metadata['index_sha256']:
        raise ValueError('Snapshot manifest mismatch')
    paths = asset_paths(snapshot)
    for path in ['jobs.json', 'snapshot-manifest.json', *paths]:
        source = public/path.lstrip('/')
        if not source.resolve().is_relative_to(public):
            raise ValueError('Asset path escaped public directory')
        if source.stat().st_size > MAX_ASSET_BYTES:
            raise ValueError(f'Asset exceeds 25 MiB: {path}')
    for path in paths:
        match = ASSET.fullmatch(path)
        if not match:
            raise ValueError('Unexpected snapshot asset path')
        source = public/path.lstrip('/')
        if not source.resolve().is_relative_to(public) or hashlib.sha256(source.read_bytes()).hexdigest()[:20] != match[1]:
            raise ValueError('Snapshot asset is missing or corrupt: ' + path)
    assets = destination/'job-assets'
    assets.mkdir(parents=True, exist_ok=True)
    # Remove only generated obsolete JSON files, after checking their resolved
    # targets. Frontend bundles, logos and other public assets are untouched.
    for old in assets.glob('*.json'):
        if not old.resolve().is_relative_to(destination):
            raise ValueError('Asset path escaped the built client directory')
        if ASSET.fullmatch('/job-assets/'+old.name) and '/job-assets/'+old.name not in paths:
            old.unlink()
    for path in paths:
        shutil.copy2(public/path.lstrip('/'), destination/path.lstrip('/'))
    for name in ('jobs.json', 'snapshot-manifest.json'):
        shutil.copy2(public/name, destination/name)
    first_screen_src = public/'first-screen.json'
    first_screen_dst = destination/'first-screen.json'
    if first_screen_src.is_file():
        resolved_fs = first_screen_src.resolve()
        if not resolved_fs.is_relative_to(public) or resolved_fs.stat().st_size > MAX_ASSET_BYTES:
            raise ValueError('Invalid first-screen.json asset')
        fs_obj = json.loads(resolved_fs.read_text(encoding='utf-8'))
        if (
            isinstance(fs_obj, dict)
            and fs_obj.get('ok') is True
            and str(fs_obj.get('generated_at') or '') == str(snapshot.get('generated_at') or '')
        ):
            shutil.copy2(resolved_fs, first_screen_dst)
        elif first_screen_dst.is_file() and first_screen_dst.resolve().is_relative_to(destination):
            first_screen_dst.unlink()
    elif first_screen_dst.is_file() and first_screen_dst.resolve().is_relative_to(destination):
        first_screen_dst.unlink()
    if (public/'exams.json').is_file():
        exam_snapshot = json.loads((public/'exams.json').read_text(encoding='utf-8'))
        exam_paths = exam_asset_paths(exam_snapshot)
        for path in exam_paths:
            match = EXAM_ASSET.fullmatch(path)
            if not match:
                raise ValueError('Unexpected exam asset path: ' + str(path))
            source = public/path.lstrip('/')
            if (
                not source.resolve().is_relative_to(public)
                or not source.is_file()
                or source.stat().st_size > MAX_ASSET_BYTES
                or hashlib.sha256(source.read_bytes()).hexdigest()[:20] != match[1]
            ):
                raise ValueError('Exam asset is missing or corrupt: ' + path)
        if exam_snapshot.get('positions_url'):
            pos_src = public / str(exam_snapshot['positions_url']).lstrip('/')
            pos_payload = json.loads(pos_src.read_text(encoding='utf-8'))
            pos_by_exam = pos_payload.get('positions_by_exam') if isinstance(pos_payload, dict) else None
            if not isinstance(pos_payload, dict) or pos_payload.get('schema_version') != 1 or not isinstance(pos_by_exam, dict):
                raise ValueError('Invalid exam positions asset payload')
            exam_list = exam_snapshot.get('exams') if isinstance(exam_snapshot.get('exams'), list) else []
            exam_ids = {str(e.get('id') or '') for e in exam_list if isinstance(e, dict) and e.get('id')}
            total_pos_actual = 0
            for eid, rows in pos_by_exam.items():
                if str(eid) not in exam_ids or not isinstance(rows, list):
                    raise ValueError(f'Exam positions_by_exam mismatch for exam_id: {eid}')
                for row in rows:
                    if not isinstance(row, dict) or ('exam_id' in row and str(row.get('exam_id') or '') != str(eid)):
                        raise ValueError(f'Corrupt position row in exam {eid}')
                total_pos_actual += len(rows)
            for e in exam_list:
                eid = str(e.get('id') or '')
                if 'parsed_position_count' in e and e.get('parsed_position_count') != len(pos_by_exam.get(eid) or []):
                    raise ValueError(f'parsed_position_count mismatch during staging for exam {eid}')
            if 'total_positions' in exam_snapshot and exam_snapshot.get('total_positions') != total_pos_actual:
                raise ValueError('total_positions mismatch during staging')
        exam_assets = destination/'exam-assets'
        exam_assets.mkdir(parents=True, exist_ok=True)
        for pattern in ('detail-*.json', 'positions-*.json'):
            for old in exam_assets.glob(pattern):
                if not old.resolve().is_relative_to(destination):
                    raise ValueError('Exam asset path escaped the built client directory')
                if '/exam-assets/'+old.name not in exam_paths:
                    old.unlink()
        for path in exam_paths:
            shutil.copy2(public/path.lstrip('/'), destination/path.lstrip('/'))
        shutil.copy2(public/'exams.json', destination/'exams.json')
    feeds_src = public/'feeds'
    if feeds_src.is_dir():
        feeds_dst = destination/'feeds'
        feeds_dst.mkdir(parents=True, exist_ok=True)
        for feed_name in ('exams-shandong.xml', 'jobs-latest.xml', 'exams-shandong.ics'):
            f_src = feeds_src/feed_name
            if f_src.is_file() and f_src.resolve().is_relative_to(public):
                shutil.copy2(f_src, feeds_dst/feed_name)
    for path in destination.rglob('*'):
        if path.is_file() and path.stat().st_size > MAX_ASSET_BYTES:
            raise ValueError(f'Built asset exceeds 25 MiB: {path.relative_to(destination)}')
    print(f'Staged {snapshot.get("index_count", len(snapshot["jobs"]))} announcements and {len(paths)} immutable data assets')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-dir', type=Path, default=Path('public'))
    parser.add_argument('--dist-dir', type=Path, default=Path('dist'))
    args = parser.parse_args()
    stage(args.public_dir, args.dist_dir)
