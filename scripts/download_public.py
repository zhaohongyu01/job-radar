"""Download the exact published snapshot for a deployment without collection."""
import argparse
import gzip
import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zlib

try:
    from stage_public import ASSET, EXAM_ASSET, asset_paths, exam_asset_paths
    from employer_identity import employer_identity, refine_company_facts
except ImportError:
    from scripts.stage_public import ASSET, EXAM_ASSET, asset_paths, exam_asset_paths
    from scripts.employer_identity import employer_identity, refine_company_facts

USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36'
RETRY_ATTEMPTS = 4
RETRY_BASE_DELAY = 1.0
MAX_MANIFEST_ATTEMPTS = 3
MANIFEST_RETRY_DELAYS = (2.0, 4.0)
MAX_WORKERS = 6
RETRYABLE_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
TRANSIENT_FETCH_ERRORS = (
    http.client.HTTPException,
    URLError,
    TimeoutError,
    ConnectionError,
    ssl.SSLError,
    EOFError,
    gzip.BadGzipFile,
    zlib.error,
)


def fetch_bytes(site, path, *, max_attempts=None, base_delay=None, timeout=30):
    attempts = max(1, int(RETRY_ATTEMPTS if max_attempts is None else max_attempts))
    delay = float(RETRY_BASE_DELAY if base_delay is None else base_delay)
    headers = {
        'User-Agent': USER_AGENT,
        'Cache-Control': 'no-cache',
        'Accept-Encoding': 'gzip',
    }
    for attempt in range(1, attempts + 1):
        try:
            request = Request(site + path, headers=headers)
            with urlopen(request, timeout=timeout) as response:
                raw = response.read()
                resp_headers = getattr(response, 'headers', None)
                content_encoding = ''
                if resp_headers is not None:
                    content_encoding = str(resp_headers.get('Content-Encoding') or '').lower()
                if 'gzip' in content_encoding:
                    raw = gzip.decompress(raw)
                return raw
        except HTTPError as exc:
            if exc.code not in RETRYABLE_HTTP_CODES or attempt >= attempts:
                raise
            try:
                exc.close()
            except Exception:
                pass
            wait = delay * (2 ** (attempt - 1))
            print(f'Retry {attempt}/{attempts - 1} for {path} after HTTP {exc.code} (sleep {wait:.1f}s)')
            if wait > 0:
                time.sleep(wait)
        except TRANSIENT_FETCH_ERRORS as exc:
            if attempt >= attempts:
                raise
            wait = delay * (2 ** (attempt - 1))
            print(f'Retry {attempt}/{attempts - 1} for {path} after {type(exc).__name__}: {exc} (sleep {wait:.1f}s)')
            if wait > 0:
                time.sleep(wait)


def repair_snapshot_zhiye_urls(public, snapshot, metadata):
    repaired_urls = {}
    detail_shards = snapshot.get('detail_shards') or {}
    for prefix, rel_path in list(detail_shards.items()):
        shard_file = public / rel_path.lstrip('/')
        if not shard_file.exists():
            continue
        detail_data = json.loads(shard_file.read_bytes())
        shard_changed = False
        for job_id, job in (detail_data.get('jobs') or {}).items():
            structured_uuid = str((job.get('structured') or {}).get('Id') or '').strip()
            if re.fullmatch(r'[0-9a-fA-F-]{36}', structured_uuid):
                for url_field in ('source_url', 'application_url'):
                    url_value = str(job.get(url_field) or '')
                    if re.search(r'/(?:campus|social)/detail\?jobAdId=\d+$', url_value):
                        new_url = re.sub(r'jobAdId=\d+$', f'jobAdId={structured_uuid}', url_value)
                        job[url_field] = new_url
                        if isinstance(job.get('primary_facts'), dict) and job['primary_facts'].get(url_field):
                            job['primary_facts'][url_field] = new_url
                        repaired_urls.setdefault(job_id, {})[url_field] = new_url
                        shard_changed = True
            emp_id = employer_identity(job)
            for k in ('employer_brand', 'company_department'):
                if emp_id.get(k) and job.get(k) != emp_id[k]:
                    job[k] = emp_id[k]
                    repaired_urls.setdefault(job_id, {})[k] = emp_id[k]
                    shard_changed = True
            if job.get('kind') != '宣讲会':
                refined = refine_company_facts(job)
                for k in ('company', 'company_conflict', 'company_note'):
                    old_val = job.get(k)
                    new_val = refined.get(k)
                    if old_val != new_val:
                        if new_val is None:
                            job.pop(k, None)
                        else:
                            job[k] = new_val
                        if isinstance(job.get('primary_facts'), dict) and k in job['primary_facts'] and k == 'company' and new_val:
                            job['primary_facts'][k] = new_val
                        repaired_urls.setdefault(job_id, {})[k] = new_val
                        shard_changed = True
        if shard_changed:
            raw_detail = json.dumps(detail_data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            new_hash = hashlib.sha256(raw_detail).hexdigest()[:20]
            new_rel_path = re.sub(r'[0-9a-f]{20}\.json$', f'{new_hash}.json', rel_path)
            target_file = public / new_rel_path.lstrip('/')
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_bytes(raw_detail)
            detail_shards[prefix] = new_rel_path

    if not repaired_urls:
        return None, None, 0

    def apply_summary_updates(target_job, updates):
        for k, v in updates.items():
            if v is None:
                target_job.pop(k, None)
            else:
                target_job[k] = v

    for job in snapshot.get('jobs') or []:
        updates = repaired_urls.get(job.get('id'))
        if updates:
            apply_summary_updates(job, updates)

    index_shards = snapshot.get('index_shards') or []
    for idx, rel_path in enumerate(list(index_shards)):
        shard_file = public / rel_path.lstrip('/')
        if not shard_file.exists():
            continue
        idx_data = json.loads(shard_file.read_bytes())
        shard_changed = False
        for job in idx_data.get('jobs') or []:
            updates = repaired_urls.get(job.get('id'))
            if updates:
                apply_summary_updates(job, updates)
                shard_changed = True
        if shard_changed:
            raw_idx = json.dumps(idx_data, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            new_hash = hashlib.sha256(raw_idx).hexdigest()[:20]
            new_rel_path = re.sub(r'[0-9a-f]{20}\.json$', f'{new_hash}.json', rel_path)
            target_file = public / new_rel_path.lstrip('/')
            target_file.parent.mkdir(parents=True, exist_ok=True)
            target_file.write_bytes(raw_idx)
            index_shards[idx] = new_rel_path

    index = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    metadata['index_sha256'] = hashlib.sha256(index).hexdigest()
    metadata_raw = json.dumps(metadata, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return index, metadata_raw, len(repaired_urls)


def fetch_verified_snapshot_pair(
    fetch,
    *,
    max_manifest_attempts=MAX_MANIFEST_ATTEMPTS,
    manifest_retry_delays=MANIFEST_RETRY_DELAYS,
):
    """Fetch /snapshot-manifest.json and /jobs.json as a pair, retrying transient hash mismatches."""
    attempts = max(1, int(max_manifest_attempts))
    delays = tuple(float(d) for d in manifest_retry_delays)
    for attempt in range(1, attempts + 1):
        metadata_raw = fetch('/snapshot-manifest.json')
        metadata = json.loads(metadata_raw)
        index = fetch('/jobs.json')
        if not isinstance(metadata, dict) or metadata.get('schema_version') != 1:
            raise ValueError('Published snapshot manifest mismatch; deployment stopped')
        if hashlib.sha256(index).hexdigest() == metadata.get('index_sha256'):
            return metadata_raw, metadata, index
        if attempt >= attempts:
            raise ValueError('Published snapshot manifest mismatch; deployment stopped')
        wait = delays[min(attempt - 1, len(delays) - 1)] if delays else 0.0
        print(
            f'Snapshot manifest mismatch on attempt {attempt}/{attempts}; '
            f're-reading paired manifest and jobs.json (sleep {wait:.1f}s)'
        )
        if wait > 0:
            time.sleep(wait)


def download(site, public, repair_zhiye_urls=False, prefer_newer_exams_dir=None):
    if not re.fullmatch(r'https://[a-zA-Z0-9.-]+', site):
        raise ValueError('Expected a plain HTTPS origin')
    public = Path(public)

    def fetch(path):
        return fetch_bytes(site, path)

    metadata_raw, metadata, index = fetch_verified_snapshot_pair(fetch)
    snapshot = json.loads(index)
    paths = asset_paths(snapshot)
    from concurrent.futures import ThreadPoolExecutor

    def fetch_asset(path):
        match = ASSET.fullmatch(path)
        if not match:
            raise ValueError('Invalid published asset path')
        raw = fetch(path)
        if hashlib.sha256(raw).hexdigest()[:20] != match[1]:
            raise ValueError('Published asset hash mismatch')
        target = public / path.lstrip('/')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)

    # Never fall back to the older files checked into the repository.
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        list(pool.map(fetch_asset, sorted(paths)))
    public.mkdir(parents=True, exist_ok=True)
    if repair_zhiye_urls:
        repaired_index, repaired_meta, repaired_count = repair_snapshot_zhiye_urls(public, snapshot, metadata)
        if repaired_count:
            index = repaired_index
            metadata_raw = repaired_meta
            print(f'Repaired {repaired_count} snapshot records (URLs, brand departments, and employer names)')
    (public / 'jobs.json').write_bytes(index)
    (public / 'snapshot-manifest.json').write_bytes(metadata_raw)
    try:
        exams_raw = fetch('/exams.json')
        exam_snapshot = json.loads(exams_raw)
        skip_stale_live_exams = False
        if prefer_newer_exams_dir is not None:
            repo_exams_file = Path(prefer_newer_exams_dir) / 'exams.json'
            if repo_exams_file.is_file():
                repo_exam = json.loads(repo_exams_file.read_text(encoding='utf-8'))
                repo_has_shards = bool(repo_exam.get('detail_shards')) and bool(repo_exam.get('positions_url'))
                live_has_shards = bool(exam_snapshot.get('detail_shards')) and bool(exam_snapshot.get('positions_url'))
                repo_gen = str(repo_exam.get('generated_at') or '')
                live_gen = str(exam_snapshot.get('generated_at') or '')
                if (repo_has_shards and not live_has_shards) or (repo_gen and live_gen and repo_gen > live_gen):
                    skip_stale_live_exams = True
                    prefer_root = Path(prefer_newer_exams_dir).resolve()
                    if prefer_root != public.resolve():
                        shutil.copy2(repo_exams_file, public / 'exams.json')
                        for rel_path in exam_asset_paths(repo_exam):
                            src_asset = prefer_root / rel_path.lstrip('/')
                            if src_asset.is_file() and src_asset.resolve().is_relative_to(prefer_root):
                                dst_asset = public / rel_path.lstrip('/')
                                dst_asset.parent.mkdir(parents=True, exist_ok=True)
                                shutil.copy2(src_asset, dst_asset)
                    print(f'Kept newer built exams snapshot (repo={repo_gen}, live={live_gen})')
        if not skip_stale_live_exams:
            exam_paths = exam_asset_paths(exam_snapshot)

            def fetch_exam_asset(path):
                match = EXAM_ASSET.fullmatch(path)
                if not match:
                    raise ValueError('Invalid published exam asset path')
                raw = fetch(path)
                if hashlib.sha256(raw).hexdigest()[:20] != match[1]:
                    raise ValueError('Published exam asset hash mismatch')
                target = public / path.lstrip('/')
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)

            exam_assets_dir = (public / 'exam-assets').resolve()
            if exam_assets_dir.is_dir():
                for pattern in ('detail-*.json', 'positions-*.json'):
                    for old in exam_assets_dir.glob(pattern):
                        if old.resolve().is_relative_to(exam_assets_dir) and f'/exam-assets/{old.name}' not in exam_paths:
                            old.unlink()
            if exam_paths:
                with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
                    list(pool.map(fetch_exam_asset, sorted(exam_paths)))
            (public / 'exams.json').write_bytes(exams_raw)
    except Exception as exc:
        if hasattr(exc, 'close'):
            try:
                exc.close()
            except Exception:
                pass
        print(f'Skipped downloading /exams.json: {exc}')
    print(f'Reused published snapshot with {snapshot.get("index_count", len(snapshot["jobs"]))} records; no collection performed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--site', required=True)
    parser.add_argument('--public-dir', type=Path, required=True)
    parser.add_argument('--repair-zhiye-urls', action='store_true')
    parser.add_argument('--prefer-newer-exams-dir', type=Path, default=None)
    args = parser.parse_args()
    download(
        args.site,
        args.public_dir,
        repair_zhiye_urls=args.repair_zhiye_urls,
        prefer_newer_exams_dir=args.prefer_newer_exams_dir,
    )
