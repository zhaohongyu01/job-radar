"""Recover the published baseline and validate partial collection before CI deploys."""
from __future__ import annotations

import argparse
import copy
from collection_plan import _interleave_backfill_schools, retry_due, scan_plan, summarize_pending_queue
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import signal
import time
from tempfile import TemporaryDirectory
import urllib.error
import urllib.parse
import urllib.request

import collect as collector
from collect import ROOT, TZ, SOURCES, SOURCE_PACKS, atomic_json, export_snapshot, source_pack_ids
from collector_runtime import bounded_read, bounded_request, remaining, retry_request

from snapshot_assets import ASSET, detail_path, hydrate_index
HISTORY_FIELDS = {'fingerprint', 'first_seen_at', 'updated_at', 'last_verified_at', 'revision',
                  'duplicate_ids', 'duplicate_sources', 'search_text', 'details_available',
                  'timeline', 'recent_change', 'lifecycle_stage'}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


@bounded_request
def download_json(url, timeout=40, retries=2):
    request = urllib.request.Request(url, headers={'User-Agent': collector.DEFAULT_USER_AGENT, 'Cache-Control': 'no-cache'})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=remaining(timeout)) as response:
                return bounded_read(response, 50_000_000, timeout)
        except Exception as error:
            if not retry_request(url, error, attempt, retries):
                raise


def snapshot_state(snapshot, load_asset):
    """Recreate every record, including reposts, without inventing a newer read time."""
    snapshot = hydrate_index(snapshot, load_asset)
    if snapshot.get('schema_version') not in (2, 3) or not snapshot.get('jobs') or not snapshot.get('detail_shards'):
        raise ValueError('Published snapshot is empty or unsupported')
    shards = snapshot['detail_shards']
    sources = {source['id']: source for source in snapshot['sources']}
    source_ids = {source['name']: source['id'] for source in snapshot['sources']}
    paths = set(shards.values())
    if any(not isinstance(path, str) or not ASSET.fullmatch(path) for path in paths):
        raise ValueError('Invalid detail asset path')
    with ThreadPoolExecutor(max_workers=4) as pool:
        payloads = dict(zip(paths, pool.map(load_asset, paths)))
    jobs = {}
    for summary in snapshot['jobs']:
        identifier = summary['id']
        full = payloads[detail_path(shards, identifier)]['jobs'][identifier]
        if full.get('id') != identifier or not isinstance(full.get('body'), str):
            raise ValueError('Incomplete published detail')
        copies = full.get('duplicate_sources', [])
        copy_ids = full.get('duplicate_ids', [])
        if copies and not copy_ids:
            raise ValueError('Repost identities do not match their sources')
        primary_record = dict(full)
        if 'primary_facts' in full and isinstance(full['primary_facts'], dict):
            # primary_facts is the source-specific snapshot.  Apply explicit
            # nulls as well as values: otherwise an old aggregate deadline,
            # URL, or position table leaks into a source whose current facts
            # explicitly say that field is absent.
            primary_record.update(full['primary_facts'])
            primary_record['id'] = identifier
        rows = [primary_record]
        copies_by_id = {s['id']: s for s in copies if isinstance(s, dict) and s.get('id')}
        # A preferred campus can be displayed first while the card keeps
        # its original ID. Restore each source under its own stable ID.
        preferred_id = (full.get('primary_facts') or {}).get('id')
        if preferred_id in copy_ids and identifier in copies_by_id:
            primary_record['id'] = preferred_id
            copy_ids = [identifier if key == preferred_id else key for key in copy_ids]
        for idx, copy_id in enumerate(copy_ids):
            source = copies_by_id.get(copy_id) or (copies[idx] if idx < len(copies) else (copies[-1] if copies else {}))
            source_name = source.get('source_name') or source.get('title') or full['source_name']
            source_facts = source.get('facts') or {}
            source_title = source_facts.get('title') or source.get('announcement_title') or (source.get('title') if source.get('title') != source_name else '') or full['title']
            source_identity = source.get('identity') or source_facts.get('identity')
            restored = dict(full)
            # Restore the duplicate's complete source snapshot, including
            # null values and verification/history fields.  Reconstructing a
            # copy from the parent aggregate loses per-source deadlines,
            # URLs, and probe timestamps.
            if isinstance(source_facts, dict):
                restored.update(source_facts)
            restored.update(
                id=copy_id,
                title=source_title,
                source_url=source_facts.get('source_url', source.get('url') or full['source_url']),
                source_name=source_name,
                source_id=source_facts.get('source_id') or source_ids.get(source_name, full.get('source_id', '')),
            )
            if source_identity:
                restored['identity'] = source_identity
            if 'published_at' in source and 'published_at' not in source_facts:
                restored['published_at'] = source['published_at']
            rows.append(restored)
        for item in rows:
            row = {k: v for k, v in item.items() if k not in {'duplicate_ids', 'duplicate_sources', 'primary_facts'}}
            for field in collector.job_links.ROUTE_FIELDS:
                row.pop(field, None)
            row.pop('link_check', None)
            if collector.requires_position_detail(row) and not row.get('detail_verification'):
                row['detail_verification'] = 'verified'
            if row['id'] in jobs:
                raise ValueError('Published identities overlap')
            facts = {k: v for k, v in row.items() if k not in HISTORY_FIELDS}
            row['fingerprint'] = hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            jobs[row['id']] = row
    if len(jobs) != snapshot.get('raw_records'):
        raise ValueError(f"Published baseline record count is incomplete: restored {len(jobs)}, expected {snapshot.get('raw_records')}")
    return {'jobs': jobs, 'sources': sources, 'last_run_at': snapshot['generated_at']}


def combine_states(*states):
    result = {'jobs': {}, 'sources': {}, 'pending': {}, 'last_run_at': ''}
    job_priorities = {}
    source_priorities = {}
    for state in states:
        if not isinstance(state.get('jobs'), dict) or not isinstance(state.get('sources'), dict):
            raise ValueError('Invalid collector state')
        state_prio = state.get('priority', 1)
        for identifier, job in state['jobs'].items():
            if job.get('id') != identifier or not job.get('fingerprint'):
                raise ValueError('Invalid retained job identity')
            old = result['jobs'].get(identifier)
            old_prio = job_priorities.get(identifier, 0)
            if not old or job['last_verified_at'] > old['last_verified_at'] or (
                job['last_verified_at'] == old['last_verified_at'] and state_prio >= old_prio
            ):
                result['jobs'][identifier] = job
                job_priorities[identifier] = state_prio
            if old:
                listing = max((old,job), key=lambda value:value.get('listing_checked_at') or '')
                if listing.get('listing_checked_at'):
                    result['jobs'][identifier] = dict(result['jobs'][identifier],
                        **{field:listing.get(field) for field in collector.LISTING_FIELDS})
        for identifier, source in state['sources'].items():
            old = result['sources'].get(identifier)
            old_prio = source_priorities.get(identifier, 0)
            cur_time = source.get('last_attempt_at', '')
            old_time = old.get('last_attempt_at', '') if old else ''
            if not old or cur_time > old_time or (
                cur_time == old_time and state_prio >= old_prio
            ):
                result['sources'][identifier] = source
                source_priorities[identifier] = state_prio
                if identifier in state.get('pending', {}):
                    result['pending'][identifier] = state['pending'][identifier]
        result['last_run_at'] = max(result['last_run_at'], state['last_run_at'])
    return result


def manifest(site):
    try:
        value = json.loads(download_json(site + '/snapshot-manifest.json'))
    except urllib.error.HTTPError as error:
        if error.code == 404:  # First deployment of the manifest-aware collector.
            return None
        raise
    if value.get('schema_version') != 1 or not re.fullmatch(r'[0-9a-f]{64}', value.get('index_sha256', '')):
        raise ValueError('Invalid published manifest')
    return value


def load_live(public_dir, site, metadata=None):
    raw_index = download_json(site + '/jobs.json')
    digest = hashlib.sha256(raw_index).hexdigest()
    if metadata and digest != metadata['index_sha256']:
        raise ValueError('Published index does not match manifest')
    live = json.loads(raw_index)
    def remote_asset(path):
        match = ASSET.fullmatch(path)
        if not match:
            raise ValueError('Invalid remote detail path')
        cached = public_dir / path.lstrip('/')
        raw = cached.read_bytes() if cached.exists() else download_json(site + path)
        if hashlib.sha256(raw).hexdigest()[:20] != match[1]:
            raise ValueError('Detail content hash mismatch')
        return json.loads(raw)
    return snapshot_state(live, remote_asset), digest


def prepare(public_dir, data_dir, site):
    if site and not re.fullmatch(r'https://[a-zA-Z0-9.-]+', site):
        raise ValueError('Site must be a plain HTTPS origin')
    local_snapshot = read_json(public_dir / 'jobs.json')
    def local_asset(path):
        if not ASSET.fullmatch(path):
            raise ValueError('Invalid local detail path')
        return read_json(public_dir / path.lstrip('/'))
    local_snapshot = hydrate_index(local_snapshot, local_asset)
    states = []
    state_path = data_dir / 'state.json'
    raw_state = None
    receipt = {}
    if state_path.exists():
        try:
            candidate_state = read_json(state_path)
            combine_states(candidate_state)  # Validate before considering the cache usable.
        except (OSError, ValueError, KeyError, TypeError) as error:
            # A truncated or incompatible cache must not prevent recovery from
            # the checked-in snapshot or the published baseline.  The merge
            # job will still perform its live-baseline guard before publishing.
            print(f'::warning::缓存状态不可用，回退到本地快照继续：{error}', flush=True)
        else:
            raw_state = candidate_state
            receipt_path = data_dir / 'published-baseline.json'
            if receipt_path.exists():
                try:
                    candidate = read_json(receipt_path)
                    if candidate.get('state_sha256') == hashlib.sha256(state_path.read_bytes()).hexdigest():
                        receipt = candidate
                except (OSError, ValueError, KeyError, TypeError) as error:
                    print(f'::warning::缓存收据不可用，将重新校验线上基线：{error}', flush=True)
            raw_state['priority'] = 2
            states.append(raw_state)
    local_ids = {identifier for job in local_snapshot['jobs'] for identifier in [job['id'], *job.get('duplicate_ids', [])]}
    if not raw_state or not local_ids.issubset(raw_state['jobs']) or local_snapshot['generated_at'] > raw_state['last_run_at']:
        states.append(dict(snapshot_state(local_snapshot, local_asset), priority=1))
    verified = not site
    index_hash = ''
    if site:
        try:
            metadata = manifest(site)
            if metadata and raw_state and receipt.get('index_sha256') == metadata['index_sha256'] and receipt.get('generated_at') == metadata['generated_at']:
                index_hash = metadata['index_sha256']
            else:
                remote_state, index_hash = load_live(public_dir, site, metadata)
                restore_live_queues(remote_state, Path(data_dir) / 'published-queues.json')
                states.append(dict(remote_state, priority=1))
            verified = True
        except OSError as error:
            # Continue useful collection from intact retained data. The final
            # merge must recheck the live baseline before any publication.
            print(f'::warning::线上基线暂不可读，先恢复本地记录继续采集；发布前必须复核：{error}', flush=True)
    state = combine_states(*states)
    if not state['jobs']:
        raise ValueError('No usable historical baseline')
    state['jobs'] = collector.repair_sdu_urls(state['jobs'])
    atomic_json(state_path, state)
    atomic_json(data_dir / 'ci-baseline.json', {'ids': sorted(state['jobs']), 'generated_at': state['last_run_at'],
                'site':site, 'live_verified':verified, 'index_sha256':index_hash})
    print(f"Restored {len(state['jobs'])} retained records from git, cache and published baseline", flush=True)


def validate_result(code, state, snapshot, baseline_ids, started):
    if code not in {0, 2}:
        raise ValueError(f'Collector crashed (exit {code}); deployment blocked')
    if not state.get('jobs') or not snapshot.get('jobs'):
        raise ValueError('Empty collection; deployment blocked')
    if dt.datetime.fromisoformat(state['last_run_at']) < started or snapshot['generated_at'] != state['last_run_at']:
        raise ValueError('Collector did not finish generating a fresh snapshot')
    published = {identifier for job in snapshot['jobs'] for identifier in [job['id'], *job.get('duplicate_ids', [])]}
    expected_public = {identifier for identifier, job in state['jobs'].items() if collector.publishable_job(job)}
    if not set(baseline_ids).issubset(state['jobs']) or published != expected_public:
        raise ValueError('Historical records are missing; deployment blocked')
    attempted = [s for s in state['sources'].values()
                 if dt.datetime.fromisoformat(s['last_attempt_at']) >= started]
    usable = [s for s in attempted if s.get('parsed', 0) or s.get('cached', 0) or s.get('status') in {'ok', 'deferred'}]
    if not usable:
        raise ValueError('No source produced a usable verification; deployment blocked')
    return attempted


_SDEI_POSITION_COMID_RE = collector.SDEI_POSITION_COMID_RE
SDEI_REUSE_PILOT_SOURCES = collector.SDEI_REUSE_PILOT_SOURCES


def _norm_reuse_token(value):
    return collector._norm_reuse_token(value)


def _extract_iso_day(value):
    return collector._extract_reuse_iso_day(value)


def _sdei_reuse_identity(record):
    """Extract normalized identity and consistency fields symmetrically for verified jobs and pending items."""
    return collector.sdei_reuse_identity(record)


def _sdei_reuse_match_status(item_info, cand):
    """Return 'match', 'conflict', or 'missing'. Both company and role must be non-empty and identical."""
    return collector.sdei_reuse_match_status(item_info, cand)


def estimate_sdei_comid_reuse(state, baseline=None, refresh_hours=72, now=None):
    """Read-only preview of cross-school SDEI comid cache hits without mutating any records."""
    now_dt = now or dt.datetime.now(TZ)
    merged_jobs = dict((baseline or {}).get('jobs') or {})
    merged_jobs.update(state.get('jobs') or {})
    merged_pending = dict((baseline or {}).get('pending') or {})
    merged_pending.update(state.get('pending') or {})

    verified_by_comid = collector.build_sdei_comid_cache(
        merged_jobs.values(),
        refresh_hours=refresh_hours,
        now=now_dt,
    )

    total_pending = 0
    unique_pending_comids = set()
    reusable_items = 0
    reusable_comids = set()
    conflict_skipped = 0
    missing_field_skipped = 0
    per_source = {}

    for sid, queue in merged_pending.items():
        if not str(sid).endswith('-positions') or not isinstance(queue, list):
            continue
        src_total = 0
        src_hits = 0
        for item in queue:
            if not isinstance(item, dict):
                continue
            url = str(item.get('url') or '')
            m = _SDEI_POSITION_COMID_RE.match(url)
            if not m:
                continue
            school, comid = m.group(1).lower(), m.group(2)
            total_pending += 1
            src_total += 1
            unique_pending_comids.add(comid)
            all_donors = verified_by_comid.get(comid, [])
            candidates = [c for c in all_donors if c['school'] != school]
            if not candidates:
                continue
            outcome, _ = collector.evaluate_sdei_reuse_candidates(item, candidates, all_donors=all_donors)
            if outcome == 'conflict':
                conflict_skipped += 1
            elif outcome == 'match':
                reusable_items += 1
                src_hits += 1
                reusable_comids.add(comid)
            elif outcome == 'missing':
                missing_field_skipped += 1
        if src_total > 0:
            per_source[sid] = {'reusable': src_hits, 'total': src_total}

    top_sources = dict(
        sorted(per_source.items(), key=lambda kv: (-kv[1]['reusable'], -kv[1]['total'], kv[0]))[:10]
    )
    return {
        'refresh_hours': int(refresh_hours or 72),
        'total_pending_positions': total_pending,
        'unique_pending_comids': len(unique_pending_comids),
        'reusable_pending_items': reusable_items,
        'reusable_unique_comids': len(reusable_comids),
        'conflict_skipped': conflict_skipped,
        'missing_field_skipped': missing_field_skipped,
        'reusable_by_source': top_sources,
    }


def write_report(data_dir, code, state, error='', source_filter=None, pack_name='', emit_summary=True, reuse_preview=None):
    all_sources = list(state.get('sources', {}).values())
    if source_filter:
        sources = [s for s in all_sources if s['id'] in source_filter]
    else:
        sources = all_sources
    report = {'collector_exit_code': code, 'records': len(state.get('jobs', {})),
              'deployment_blocked': bool(error), 'error': error, 'sources': sources}
    if reuse_preview is not None:
        report['sdei_comid_reuse_preview'] = reuse_preview
    atomic_json(data_dir / 'ci-report.json', report)
    if not emit_summary:
        return
    title = f"## 招聘数据采集（分片：{pack_name}）" if pack_name else "## 招聘数据采集"
    record_label = '本分片变更记录' if state.get('delta_version') else '保留记录'
    decision = ('分片已保存；是否发布由最终合并核验决定。' if pack_name else
                '已通过合并核验；部分来源问题见下表。')
    if pack_name and not any(s.get('parsed', 0) or s.get('cached', 0) or s.get('status') == 'ok' for s in sources):
        decision = '本分片没有成功核验的来源，历史记录已保留；是否发布由最终合并核验决定。'
    lines = [title, f"{record_label}：{report['records']}；采集器退出码：{code}。",
             decision if not error else '阻止发布：' + error,
             '', '| 来源 | 状态 | 列表页 | 解析 | 缓存复用 | 老公告复检 | 详情失败 | 详情跳过 | 待续详情 | 耗时/秒 | 问题数 |', '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for source in sources:
        name = source['name'].replace('|', ' ')
        label = source['status']
        if label == 'blocked':
            label = '共享冷却跳过' if not source.get('errors') or source.get('request_diagnostic', {}).get('stage') == 'shared_cooldown' else '请求被拒绝'
        lines.append(f"| {name} | {label} | {source.get('pages', 0)} | {source.get('parsed', 0)} | {source.get('cached', 0)} | {source.get('probed', 0)} | {source.get('detail_failed', 0)} | {source.get('detail_skipped', 0)} | {source.get('pending_details', 0)} | {source.get('elapsed_seconds', 0)} | {len(source.get('errors', []))} |")
    for source in sources:
        if source.get('calendar_without_article'):
            lines.extend(['', f"{source['name']}：{source['calendar_without_article']} 场已有官方日程，暂无可用招聘正文，稍后复核。"])
        if source.get('head_scan_pages'):
            lines.extend(['', f"{source['name']}：最近最新页巡检 {source.get('head_scan_at', '时间未记录')}，"
                          f"{source['head_scan_pages']} 页、该巡检解析 {source.get('head_scan_parsed', 0)} 条；"
                          f"历史回补状态 {source.get('backfill_status', '尚未执行')}。"])
        if (source.get('pending_details', 0) > 0 or source.get('pending_before', 0) > 0) and (
            source.get('pending_added') is not None
            or source.get('pending_drained') is not None
            or source.get('pending_completed') is not None
            or source.get('oldest_pending_at')
        ):
            completed = source.get('pending_completed')
            expired_pruned = source.get('pending_expired_pruned', 0)
            cache_dequeued = int(source.get('pending_cache_dequeued') or 0)
            if completed is None:
                completed = max(0, int(source.get('pending_drained') or 0) - int(expired_pruned or 0) - cache_dequeued)
            drained = source.get('pending_drained')
            if drained is None:
                drained = int(completed or 0) + cache_dequeued + int(expired_pruned or 0)
            due = source.get('pending_due')
            cooling = source.get('pending_cooling')
            due_part = ''
            if due is not None and cooling is not None:
                oldest_due = source.get('oldest_due_at') or '无'
                due_hours = source.get('oldest_due_hours')
                wait_note = f"{oldest_due}（等待 {due_hours}h）" if due_hours is not None else oldest_due
                due_part = f"（可重试 {due} / 冷却中 {cooling}，最老可重试 {wait_note}）"
            lines.append(
                f"- {source['name']} 队列变化：入队前 {source.get('pending_before', 0)}，"
                f"本轮新增 +{source.get('pending_added', 0)} / 实抓补齐 -{source.get('pending_completed_fetched', completed)} / "
                f"跨校复用 -{source.get('pending_completed_reused', 0)} / 本校缓存出队 -{cache_dequeued} / 过期移除 -{expired_pruned}，"
                f"净出队 -{drained}，剩余 {source.get('pending_details', 0)}{due_part}，最老待采 {source.get('oldest_pending_at') or '无'}。"
            )
        if source.get('errors'):
            lines.extend(['', f"### {source['name']}", source.get('coverage', '')])
            for issue in source['errors'][:3]:
                lines.append('- ' + issue['reason'].replace('\n', ' '))
                request = issue.get('request')
                if request:
                    lines.append('- 请求诊断：' + json.dumps(request, ensure_ascii=False))
    if reuse_preview and reuse_preview.get('total_pending_positions', 0) > 0:
        lines.extend([
            '',
            '### 待采岗位的跨校复用预估',
            f"- 待采具体岗位总数：{reuse_preview['total_pending_positions']} 条（对应 {reuse_preview['unique_pending_comids']} 个唯一 comid）",
            f"- 可命中 {reuse_preview['refresh_hours']}h 内跨校实抓缓存：{reuse_preview['reusable_pending_items']} 条"
            f"（对应 {reuse_preview['reusable_unique_comids']} 个唯一 comid；"
            f"因字段冲突跳过 {reuse_preview['conflict_skipped']} 条，因企业/岗位字段缺失跳过 {reuse_preview.get('missing_field_skipped', 0)} 条）",
        ])
        top_items = [
            f"{sid}: {row['reusable']}/{row['total']}"
            for sid, row in (reuse_preview.get('reusable_by_source') or {}).items()
            if row.get('reusable', 0) > 0
        ][:6]
        if top_items:
            lines.append('- 命中居前来源：' + '；'.join(top_items))
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as handle:
            handle.write('\n'.join(lines) + '\n')
    if code == 2 and not error:
        print('::warning::部分来源覆盖不完整；已保留历史记录，通过完整性检查后继续发布。', flush=True)


def _snapshot_checks(snapshot, public_dir):
    """Validate every generated asset before the merge job is allowed to publish."""
    snapshot = hydrate_index(snapshot, lambda path: read_json(public_dir / path.lstrip('/')))
    snapshot_state(snapshot, lambda path: read_json(public_dir / path.lstrip('/')))
    search_path = snapshot.get('search_url', '')
    if not re.fullmatch(r'/job-assets/search-[0-9a-f]{20}\.json', search_path):
        raise ValueError('Invalid full-text search asset')
    search = {}
    for path in [search_path, *snapshot.get('search_shards', [])]:
        if not re.fullmatch(r'/job-assets/search-[0-9a-f]{20}\.json', path):
            raise ValueError('Invalid full-text search shard')
        rows = read_json(public_dir / path.lstrip('/')).get('jobs', {})
        if set(search) & set(rows):
            raise ValueError('Duplicate full-text search identities')
        search.update(rows)
    if set(search) != {job['id'] for job in snapshot['jobs']} or any(not isinstance(body, str) for body in search.values()):
        raise ValueError('Full-text search index is incomplete')


def _state_change_summary(before, after):
    """Return the small top-level change summary used by the public snapshot."""
    before_jobs = before.get('jobs', {})
    after_jobs = after.get('jobs', {})
    before_run = before.get('last_run_at', '')
    new_ids = set(after_jobs) - set(before_jobs)
    changed_ids = {
        identifier for identifier, job in after_jobs.items()
        if identifier in before_jobs and (
            job.get('updated_at', '') > before_jobs[identifier].get('updated_at', '') or
            job.get('last_verified_at', '') > before_run and job.get('content_fingerprint') != before_jobs[identifier].get('content_fingerprint')
        )
    }
    return {
        'new': len(new_ids),
        'changed': len(changed_ids),
        'unchanged': max(0, len(after_jobs) - len(new_ids) - len(changed_ids)),
    }


def _shard_state_paths(shards_dir):
    shards_dir = Path(shards_dir)
    if not shards_dir.exists():
        return {}
    paths = {}
    for path in sorted(shards_dir.rglob('state.json')):
        try:
            rel_parts = path.relative_to(shards_dir).parts
        except ValueError:
            rel_parts = path.parts
        pack_name = None
        for part in rel_parts:
            if part.startswith('collector-shard-'):
                pack_name = part[len('collector-shard-'):]
                break
            if part in SOURCE_PACKS:
                pack_name = part
                break
        if not pack_name:
            pack_name = path.parent.name
            if pack_name.startswith('collector-shard-'):
                pack_name = pack_name[len('collector-shard-'):]
        if pack_name:
            paths[pack_name] = path
    return paths


def restore_live_queues(live, queue_path):
    # The public snapshot has counts, but deliberately omits unpublished URLs.
    # Only pair a queue with the exact source pass that produced the live count.
    queues = {}
    if queue_path.is_file():
        try:
            loaded = read_json(queue_path)
            if not isinstance(loaded, dict):
                raise ValueError('expected JSON object')
            queues = loaded
        except (OSError, ValueError, TypeError) as error:
            print(f'::warning::已发布队列缓存不可用，跳过非空队列恢复：{error}', flush=True)
    for sid, source in live.get('sources', {}).items():
        if not isinstance(source, dict):
            continue
        pending_count = source.get('pending_details')
        if isinstance(pending_count, bool) or not isinstance(pending_count, int):
            continue
        if pending_count == 0:
            live.setdefault('pending', {})[sid] = []
            continue
        source_attempt = source.get('last_attempt_at')
        entry = queues.get(sid)
        if not isinstance(source_attempt, str) or not source_attempt or not isinstance(entry, dict):
            continue
        items = entry.get('items')
        if (entry.get('last_attempt_at') == source_attempt
                and isinstance(items, list)
                and len(items) == pending_count
                and all(isinstance(item, dict) and isinstance(item.get('url'), str) for item in items)):
            live.setdefault('pending', {})[sid] = items


def merge_shards(public_dir, data_dir, shards_dir, days=30, expected_shards=None):
    """Merge independent collector states and produce one guarded publication."""
    baseline_path = Path(data_dir) / 'state.json'
    if not baseline_path.exists():
        raise ValueError('Collector baseline state is missing')
    baseline = read_json(baseline_path)
    shard_paths = _shard_state_paths(shards_dir)
    expected_shards = list(expected_shards or SOURCE_PACKS)
    missing_shards = [pack for pack in expected_shards if pack not in shard_paths]
    if missing_shards:
        print(f"::warning::部分分片产物未找到：{', '.join(missing_shards)}；已发现分片：{list(shard_paths.keys())}", flush=True)
    states = [dict(baseline, priority=1)]
    for pack in expected_shards:
        owned = set(source_pack_ids(pack))
        if pack not in shard_paths:
            continue
        state = read_json(shard_paths[pack])
        if not isinstance(state.get('jobs'), dict) or not isinstance(state.get('sources'), dict):
            raise ValueError(f'Invalid state artifact for source pack: {pack}')
        combine_states(state)
        if state.get('delta_version'):
            if state.get('base_generation') != baseline['last_run_at'] or state.get('source_pack') != pack:
                raise ValueError(f'Shard was collected from a different baseline: {pack}')
            if any(j.get('source_id') not in owned for j in state['jobs'].values()) or set(state['sources']) - owned:
                raise ValueError(f'Shard writes outside its source pack: {pack}')
        # Compatibility with old full-state artifacts: never accept another
        # shard's inherited copies as newer authority for unowned sources.
        state['jobs'] = {k:v for k,v in state['jobs'].items() if v.get('source_id') in owned}
        state['sources'] = {k:v for k,v in state['sources'].items() if k in owned}
        state['pending'] = {k:v for k,v in state.get('pending', {}).items() if k in owned}
        state['priority'] = 2
        states.append(state)
    merged = combine_states(*states)
    merged.pop('priority', None)
    if not set(baseline.get('jobs', {})).issubset(merged.get('jobs', {})):
        raise ValueError('Historical records are missing after shard merge')

    baseline_sources = baseline.get('sources', {})
    fresh_source_ids = {
        identifier for identifier, source in merged.get('sources', {}).items()
        if source.get('last_attempt_at', '') > baseline_sources.get(identifier, {}).get('last_attempt_at', '')
    }
    expected_source_ids = {
        source_id for pack in expected_shards for source_id in source_pack_ids(pack)
    }
    missing_sources = sorted(expected_source_ids - fresh_source_ids)
    usable_ids = {identifier for identifier in fresh_source_ids if
                  merged['sources'][identifier].get('parsed', 0) or merged['sources'][identifier].get('cached', 0) or
                  merged['sources'][identifier].get('status') == 'ok'}
    if not usable_ids:
        diag = f"fresh_source_ids={len(fresh_source_ids)}, found_shards={list(shard_paths.keys())}, expected_shards={expected_shards}"
        write_report(Path(data_dir), 2, merged, f'No source produced a usable verification ({diag}); deployment blocked')
        raise ValueError(f'No source produced a usable verification ({diag}); deployment blocked')
    for identifier in missing_sources:
        old = merged['sources'].get(identifier, {})
        definition = next(s for s in SOURCES if s['id'] == identifier)
        merged['sources'][identifier] = dict(definition, **{k:v for k,v in old.items() if k not in definition})
        merged['sources'][identifier].update(status='failed', parsed=0, cached=0,
            last_attempt_at=old.get('last_attempt_at') or merged['last_run_at'],
            coverage='本轮分片未完成；保留历史记录，下次继续采集',
            errors=[{'url':definition['url'], 'reason':'分片缺失或未完成此来源'}])

    metadata_path = Path(data_dir) / 'ci-baseline.json'
    metadata = read_json(metadata_path) if metadata_path.exists() else {}
    if metadata.get('site'):
        current = manifest(metadata['site'])
        if not metadata.get('live_verified') or not current or current['index_sha256'] != metadata.get('index_sha256'):
            live, _ = load_live(Path(public_dir), metadata['site'], current)
            restore_live_queues(live, Path(data_dir) / 'published-queues.json')
            baseline = combine_states(baseline, live)
            merged = combine_states(dict(baseline, priority=1), dict(merged, priority=2))
    merged['jobs'] = collector.repair_sdu_urls(merged['jobs'])
    calendar = os.environ.get('SDNU_CALENDAR')
    if calendar and 'universities-b' in expected_shards:
        from sdnu_calendar import supplement
        try:
            supplement(merged, calendar)
        except (KeyError, TypeError, ValueError) as error:
            print(f'::warning::山师大日程补录数据无效，保留原始采集结果 ({type(error).__name__})')

    atomic_json(baseline_path, merged)
    atomic_json(Path(data_dir) / 'published-queues.json', {
        sid: {'last_attempt_at': source['last_attempt_at'], 'items': merged['pending'].get(sid, [])}
        for sid, source in merged['sources'].items() if source.get('last_attempt_at')
    })
    previous_snapshot_path = Path(public_dir) / 'jobs.json'
    previous_snapshot = read_json(previous_snapshot_path) if previous_snapshot_path.exists() else None
    snapshot = export_snapshot(
        merged,
        Path(public_dir),
        days,
        _state_change_summary(baseline, merged),
    )
    _snapshot_checks(snapshot, Path(public_dir))
    fresh_attempts = [
        source.get('last_attempt_at') for identifier, source in merged.get('sources', {}).items()
        if identifier in fresh_source_ids and source.get('last_attempt_at')
    ]
    started = min(dt.datetime.fromisoformat(value) for value in fresh_attempts)
    code = 2 if any(
        merged['sources'].get(identifier, {}).get('status') != 'ok'
        for identifier in expected_source_ids
    ) else 0
    try:
        from coverage_report import build_coverage_report
    except ImportError:
        from scripts.coverage_report import build_coverage_report
    atomic_json(Path(data_dir) / 'coverage-changes.json',
                build_coverage_report(baseline, merged, snapshot, previous_snapshot=previous_snapshot))
    atomic_json(Path(data_dir) / 'published-baseline.json', {
        'generated_at':snapshot['generated_at'],
        'index_sha256':hashlib.sha256((Path(public_dir)/'jobs.json').read_bytes()).hexdigest(),
        'state_sha256':hashlib.sha256(baseline_path.read_bytes()).hexdigest(),
    })
    write_report(Path(data_dir), code, merged)
    print(json.dumps({
        'shards': expected_shards,
        'sources': len(expected_source_ids),
        'records': len(merged.get('jobs', {})),
        'changes': snapshot.get('changes', {}),
    }, ensure_ascii=False), flush=True)
    return 0


def run_process(command, timeout):
    """Kill the owned process tree at the source deadline, including PDF workers."""
    options = {'start_new_session':True} if os.name != 'nt' else {'creationflags':subprocess.CREATE_NO_WINDOW}
    process = subprocess.Popen(command, **options)
    try:
        return process.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        if os.name != 'nt':
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        else:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           capture_output=True, timeout=10, check=False)
            if process.poll() is None:
                process.kill()
        process.wait(timeout=10)
        return -1, True


def recover_source(directory, definition, prior, started, code, timed_out):
    """Recover complete journal lines even when a worker never reached export."""
    path = directory / 'state.json'
    state = read_json(path)
    if code in {0, 2} and state.get('last_run_at', '') >= started:
        return state
    checkpoint_path = directory / 'checkpoint.json'
    checkpoint = read_json(checkpoint_path) if checkpoint_path.exists() else {}
    if checkpoint and checkpoint.get('source', {}).get('id') != definition['id']:
        raise ValueError('Checkpoint belongs to another source')
    incoming, verified, terminal, reused = {}, set(), set(), set()
    journal = directory / 'progress.jsonl'
    if journal.exists():
        for line in journal.read_text(encoding='utf-8').splitlines(keepends=True):
            if not line.endswith('\n'):
                break  # Process termination can leave only the final line incomplete.
            event = json.loads(line)
            job = event['job']
            if job.get('source_id') != definition['id']:
                raise ValueError('Journal belongs to another source')
            incoming[job['id']] = job
            if event.get('verified'):
                verified.add(event['url'])
                if event.get('reused'):
                    reused.add(event['url'])
            if event.get('terminal'):
                terminal.add(event['url'])
    pending = [item for item in checkpoint.get('pending', prior.get('pending', {}).get(definition['id'], []))
               if item['url'] not in verified | terminal]
    for item in pending:
        identifier = collector.item_id(item)
        if identifier not in state['jobs'] and identifier not in incoming:
            if definition.get('channel') == 'talks':
                job = collector.calendar_record(item, definition)
                if job:
                    incoming[identifier] = job
                continue
            job = collector.parse_detail('<div id="zoom">详情尚未读取，请打开原公告核对岗位与报名要求。</div>',
                                         item, {'id':'fallback','name':definition['name']})
            job.update(source_id=definition['id'], classification_note='仅核实列表标题和发布日期；详情与资格待核对。')
            incoming[identifier] = job
    now = dt.datetime.now(TZ).isoformat(timespec='seconds')
    jobs, _ = collector.merge(state['jobs'], list(incoming.values()), checkpoint.get('run_at', started))
    if definition.get('adapter') in {'zhiye_jobs','hotjob_jobs','haier_jobs','haier_campus'}:
        jobs = collector.reconcile_listings(jobs, definition['id'], set(checkpoint.get('inventory_ids', [])),
                                            checkpoint.get('inventory_complete', False), now)
    status = dict(checkpoint.get('source') or definition)
    reason = '来源达到总时间预算；已恢复采集进度，剩余详情下次继续' if timed_out else f'来源进程异常退出（{code}）；已恢复采集进度'
    calendar_saved = any(job.get('event_verification') == 'official_list' for job in incoming.values())
    prior_pending_urls = {
        i['url'] for i in prior.get('pending', {}).get(definition['id'], []) if i.get('url')
    }
    final_pending_urls = {i['url'] for i in pending if i.get('url')}
    drained_urls = prior_pending_urls - final_pending_urls
    fetched_set = drained_urls & (verified - reused)
    reused_set = (drained_urls - fetched_set) & reused
    cache_dequeued_set = (drained_urls - fetched_set - reused_set) & set(checkpoint.get('cache_dequeued_urls') or [])
    expired_pruned_set = (drained_urls - fetched_set - reused_set - cache_dequeued_set) & (
        set(checkpoint.get('expired_pruned_urls') or []) | terminal
    )
    fetched = len(fetched_set)
    reused_count = len(reused_set)
    cache_dequeued = len(cache_dequeued_set)
    expired_pruned = len(expired_pruned_set)
    drained_total = len(drained_urls)
    queue_summary = summarize_pending_queue(pending)
    status.update(last_attempt_at=started,
                  status='partial' if (verified or terminal or calendar_saved or expired_pruned or cache_dequeued) else 'failed',
                  last_success_at=prior.get('sources', {}).get(definition['id'], {}).get('last_success_at'),
                  parsed=len(verified),
                  pending_before=len(prior_pending_urls),
                  pending_added=len(final_pending_urls - prior_pending_urls),
                  pending_completed=fetched + reused_count,
                  pending_completed_fetched=fetched,
                  pending_completed_reused=reused_count,
                  pending_cache_dequeued=cache_dequeued,
                  pending_expired_pruned=expired_pruned,
                  pending_drained=drained_total,
                  coverage=reason,
                  **queue_summary)
    status['detail_expired'] = max(status.get('detail_expired', 0), len(terminal))
    status.setdefault('errors', []).append({'url':definition['url'], 'reason':reason})
    return {'jobs':jobs, 'sources':{definition['id']:status}, 'pending':{definition['id']:pending}, 'last_run_at':now}


CCCC_NAS_BUDGET = 30


def run_source(definition, prior, args, budget):
    pages = args.pages
    if definition['id'] in collector.CCCC_SOURCES and getattr(args, 'source_pack', '') == 'universities-b':
        # Keep the enterprise inventory scan independent of the two-page school limit.
        pages = 5
        budget = min(budget, CCCC_NAS_BUDGET)
    with TemporaryDirectory(prefix='source-', dir=args.data_dir) as temp:
        directory = Path(temp).resolve()
        if not directory.is_relative_to(args.data_dir.resolve()):
            raise ValueError('Worker directory escaped its state directory')
        atomic_json(directory / 'state.json', prior)
        started = dt.datetime.now(TZ).isoformat(timespec='seconds')
        command = [sys.executable, '-u', str(ROOT/'scripts/collect.py'), '--data-dir', str(directory),
                   '--public-dir', str(directory/'public'), '--state-only', '--sources', definition['id'],
                   '--pages', str(pages), '--days', str(args.days), '--offerjack-pages', '1',
                   '--history-days', str(getattr(args, 'history_days', 180)),
                   '--refresh-hours', str(args.refresh_hours), '--probe-budget', str(getattr(args,'probe_budget',10)),
                   '--detail-timeout', str(getattr(args,'detail_timeout',8)),
                   '--detail-retries', str(getattr(args,'detail_retries',1)),
                   '--detail-failure-limit', str(getattr(args,'detail_failure_limit',6))]
        command.extend(['--rate-state', str((args.data_dir / 'host-pacing.sqlite').resolve())])
        if definition.get('adapter') == 'sdei' and definition.get('channel') == 'positions' and not getattr(args, 'head_only', False):
            command.extend(['--worker-budget', str(budget)])
        if getattr(args, 'sdei_session_dir', ''):
            command.extend(['--sdei-session-dir', str(args.sdei_session_dir)])
        if getattr(args, 'sdei_reuse_cache', '') and definition['id'] in SDEI_REUSE_PILOT_SOURCES:
            command.extend(['--sdei-reuse-cache', str(args.sdei_reuse_cache)])
        if getattr(args, 'head_only', False):
            command.append('--head-only')
        if getattr(args, 'drain_queue_only', False):
            command.append('--drain-queue-only')
        if getattr(args, 'deep_scan', False):
            command.append('--deep-scan')
        if getattr(args, 'sdei_group', None) is not None:
            command.extend(['--sdei-group', str(args.sdei_group)])
        if getattr(args, 'force_positions', False):
            command.append('--force-positions')
        before = time.monotonic()
        code, timed_out = run_process(command, budget)
        state = recover_source(directory, definition, prior, started, code, timed_out)
        state['sources'][definition['id']]['elapsed_seconds'] = round(time.monotonic() - before, 2)
        return state


def restore_nas_progress(path, baseline, state, owned):
    """Rebase unuploaded NAS changes per source, even after a daily cloud run."""
    if not path.is_file():
        return
    try:
        saved = read_json(path)
        if (saved['delta_version'] != 1 or saved['source_pack'] != 'universities-b'
                or set(saved['sources']) - owned or set(saved['pending']) - owned
                or any(j['source_id'] not in owned for j in saved['jobs'].values())):
            raise ValueError('incompatible checkpoint')
        combine_states(saved)  # same record identity check as merge_shards
        newer = {sid for sid, status in saved['sources'].items()
                 if status.get('last_attempt_at', '') >
                 baseline['sources'].get(sid, {}).get('last_attempt_at', '')}
        jobs = {key: job for key, job in saved['jobs'].items()
                if job['source_id'] in newer and
                job['last_verified_at'] >= baseline['jobs'].get(key, {}).get('last_verified_at', '')}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print('::warning::NAS 断点不可用，按本轮已校验的云端基线开始采集。')
        return
    if not newer:
        return
    state['jobs'].update(jobs)
    state['sources'].update({sid: saved['sources'][sid] for sid in newer})
    state['pending'].update({sid: queue for sid, queue in saved['pending'].items() if sid in newer})
    state['last_run_at'] = max(state['last_run_at'], saved['last_run_at'])
    message = f'NAS 恢复上次未上传的 {len(newer)} 个来源进度，带回 {len(jobs)} 条岗位变更。'
    print(message, flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
            print(message, file=summary)


def collect(args):
    """Isolate sources, persist pack deltas and leave public export to the merger."""
    args.data_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='sdei-session-', dir=args.data_dir) as sdei_session_tmp:
        return _collect_with_session(args, str(Path(sdei_session_tmp).resolve()))


def _collect_with_session(args, sdei_session_dir):
    baseline = read_json(args.data_dir / 'state.json')
    baseline['jobs'] = collector.repair_sdu_urls(baseline['jobs'])
    source_pack = getattr(args, 'source_pack', '') or ''
    selected = set(source_pack_ids(source_pack) if source_pack else filter(None, getattr(args,'sources','').split(',')))
    state = {'jobs':{}, 'sources':{}, 'pending':{}, 'last_run_at':baseline['last_run_at'],
             'delta_version':1, 'base_generation':baseline['last_run_at'], 'source_pack':source_pack}
    checkpoint = getattr(args, 'nas_checkpoint', None)
    progress_path = checkpoint or args.data_dir / 'state.json'
    if checkpoint:
        if source_pack != 'universities-b':
            raise ValueError('NAS checkpoints require universities-b')
        restore_nas_progress(checkpoint, baseline, state, selected)
        # Use recovered queue cursors and details for scheduling and cache lookups.
        for field in ('sources', 'pending', 'jobs'):
            baseline[field].update(state[field])
    refresh_hours = max(1, int(getattr(args, 'refresh_hours', 72) or 72))
    reuse_now = dt.datetime.now(TZ)
    reuse_cutoff = (reuse_now - dt.timedelta(hours=refresh_hours)).isoformat(timespec='seconds')
    sdei_comid_cache = collector.build_sdei_comid_cache(
        (baseline.get('jobs') or {}).values(),
        refresh_hours=refresh_hours,
        now=reuse_now,
    )
    sdei_reuse_cache_path = (Path(sdei_session_dir) / 'sdei_comid_cache.json') if sdei_session_dir else None
    if sdei_reuse_cache_path:
        atomic_json(sdei_reuse_cache_path, {'schema_version': 1, 'by_comid': sdei_comid_cache}, pretty=False)
    definitions = [source for source in SOURCES if not selected or source['id'] in selected]
    if not definitions or selected - {source['id'] for source in definitions}:
        raise ValueError('Unknown or empty source selection')
    def source_priority(source):
        prior = baseline.get('sources', {}).get(source['id'], {})
        # Skipping a source is not an actual list read. Keep a separate durable
        # timestamp, including across deferred runs and checkpoint recovery.
        last_read = prior.get('last_list_read_at') or prior.get('last_success_at') or ''
        if not prior.get('last_list_read_at') and prior.get('pages', 0):
            last_read = prior.get('last_attempt_at') or last_read
        if prior.get('consecutive_list_failures', 0):
            last_read = max(last_read, prior.get('last_execution_at') or '')
        return (last_read, source.get('school') not in collector.CORE_SDEI_SCHOOLS,
                not bool(baseline.get('pending', {}).get(source['id'])), source['id'])

    # Spend the reserved allowance FIRST so a busy legacy backlog cannot
    # consume it. Unused allowance automatically remains available below.
    talks = sorted((s for s in definitions if s.get('channel') == 'talks'), key=source_priority)
    schools = sorted((s for s in definitions if s.get('adapter') == 'sdei' and s.get('channel') != 'talks'), key=source_priority)
    others = [s for s in definitions if s.get('adapter') != 'sdei' and s.get('channel') != 'talks']
    definitions = talks + others + schools
    talks_remaining = 180.0
    deadline = time.monotonic() + float(getattr(args, 'shard_budget', 1080))
    atomic_json(progress_path, state, pretty=False)
    host_rejections = {}
    # Routine Sunday runs use the same rotation; history continues via cursors.
    # Only an explicit operator request expands the run to all schools.
    is_deep_scan = bool(getattr(args, 'deep_scan', False))
    active_sdei_schools, sdei_group = collector.get_active_sdei_schools(
        now_dt=dt.datetime.now(TZ),
        force_group=getattr(args, 'sdei_group', None),
        deep_scan=is_deep_scan
    )
    schools_with_new_announcements = set()
    explicit_runner = (os.environ.get('JOB_RADAR_RUNNER') or '').strip().lower()
    current_runner = explicit_runner or 'cloud'
    host_blocked_until: dict[str, str] = {}
    for s_id, s_info in baseline.get('sources', {}).items():
        b_until = s_info.get('blocked_until')
        if b_until:
            s_def = next((s for s in SOURCES if s['id'] == s_id), None)
            if s_def and collector.block_applies_to_runner(s_info, s_def, explicit_runner):
                s_host = urllib.parse.urlsplit(s_def['url']).netloc
                if s_host not in host_blocked_until or b_until > host_blocked_until[s_host]:
                    host_blocked_until[s_host] = b_until

    def make_idle_source_status(definition, status, last_attempt_at, coverage,
                                last_success_at=None, errors=None, **extra):
        queued = state.get('pending', {}).get(definition['id'])
        if queued is None:
            queued = baseline.get('pending', {}).get(definition['id'], [])
        queued_list = list(queued or [])
        queue_summary = summarize_pending_queue(queued_list)
        base = dict(definition, status=status, last_attempt_at=last_attempt_at,
                    last_success_at=last_success_at,
                    pages=0, discovered=0, parsed=0, cached=0, probed=0,
                    detail_attempted=0, detail_failed=0, detail_skipped=0,
                    pending_before=len(queued_list),
                    pending_added=0,
                    pending_completed=0,
                    pending_completed_fetched=0,
                    pending_completed_reused=0,
                    pending_cache_dequeued=0,
                    pending_expired_pruned=0,
                    pending_drained=0,
                    errors=errors if errors is not None else [], coverage=coverage,
                    **queue_summary)
        base.update(extra)
        for field in collector.PAGINATION_FIELDS:
            prior_status = state.get('sources', {}).get(definition['id']) or baseline.get('sources', {}).get(definition['id'], {})
            if field in prior_status:
                base[field] = prior_status[field]
        return base

    is_single_explicit_source = bool(len(selected) == 1)

    freshness_first = bool(getattr(args, 'freshness_first', False))
    completed_heads = {}
    def backfill_priority(source):
        # Head reads update last_list_read_at every round. Reusing that clock
        # for history keeps the same early schools first forever under budget.
        last_backfill = baseline.get('sources', {}).get(source['id'], {}).get('last_backfill_attempt_at') or ''
        return (last_backfill, source_priority(source))
    # A single school page can consume most of a backfill turn. Prioritize
    # queues with at least eight runnable positions, excluding retries on hold.
    plan_time = dt.datetime.now(TZ)
    position_threshold = 8
    pending_counts = {
        sid: sum(retry_due(i, plan_time) for i in items or [])
        for sid, items in (baseline.get('pending') or {}).items()
        if sid.endswith('-positions') or len(items or []) >= 40
    }
    plan = scan_plan(
        definitions,
        source_priority,
        freshness_first,
        backfill_priority,
        pending_counts=pending_counts,
        high_backlog_threshold=position_threshold,
        active_sdei_schools=active_sdei_schools,
    )
    heads_remaining = sum(head for _, head in plan)
    unused_drain_seconds = 0.0
    head_deadline = time.monotonic() + max(0, (deadline - time.monotonic()) * 0.70)
    small_queue_catchup_ids: set[str] = set()
    small_queue_catchup_limit = 3
    small_queue_catchup_budget = 25.0
    small_queue_min_age_hours = 2.0
    backfill_reordered = False
    plan_idx = 0
    while plan_idx < len(plan):
        definition, head_only = plan[plan_idx]
        if (freshness_first and not backfill_reordered and not head_only
                and definition.get('adapter') == 'sdei'):
            backfill_reordered = True
            bf_now = dt.datetime.now(TZ)
            tail = plan[plan_idx:]
            sdei_tail = [d for d, h in tail if not h and d.get('adapter') == 'sdei']
            other_tail = [(d, h) for d, h in tail if h or d.get('adapter') != 'sdei']
            live_pending_counts = {}
            oldest_due_by_source = {}
            small_candidates = []
            for d in sdei_tail:
                sid = d['id']
                live_q = state['pending'][sid] if sid in state['pending'] else baseline.get('pending', {}).get(sid, [])
                q_sum = summarize_pending_queue(live_q, bf_now)
                due_cnt = q_sum['pending_due']
                if q_sum['oldest_due_at']:
                    oldest_due_by_source[sid] = q_sum['oldest_due_at']
                if due_cnt >= 40 or (d.get('channel') == 'positions' and due_cnt >= position_threshold):
                    live_pending_counts[sid] = due_cnt
                elif due_cnt > 0 and sid in completed_heads and d.get('school') not in active_sdei_schools:
                    prior_b_src = baseline.get('sources', {}).get(sid, {})
                    prior_b_due = sum(retry_due(i, plan_time) for i in baseline.get('pending', {}).get(sid, []) or [])
                    was_deferred_due = prior_b_src.get('backfill_status') == 'deferred' and prior_b_due > 0
                    is_aged = q_sum['oldest_due_hours'] is not None and q_sum['oldest_due_hours'] >= small_queue_min_age_hours
                    if was_deferred_due or is_aged:
                        # Don't spend all three short turns retrying opaque role codes.
                        named = d.get('channel') == 'positions' and any(
                            retry_due(i, bf_now) and not collector.sdei_code_only_role(i) for i in live_q)
                        small_candidates.append((not named, q_sum['oldest_due_at'] or '9999', sid))
            small_candidates.sort()
            small_queue_catchup_ids = {sid for _, _, sid in small_candidates[:small_queue_catchup_limit]}
            reordered_sdei = _interleave_backfill_schools(
                sdei_tail,
                backfill_priority,
                pending_counts=live_pending_counts,
                high_backlog_threshold=position_threshold,
                active_sdei_schools=active_sdei_schools,
                small_queue_ids=small_queue_catchup_ids,
                oldest_due_by_source=oldest_due_by_source,
            )
            # Give one due named queue a turn before the active schools use the
            # remaining time. Keep the same total budget and the other two turns.
            if small_candidates and not small_candidates[0][0]:
                first = small_candidates[0][2]
                reordered_sdei.sort(key=lambda d: d['id'] != first)
            plan = plan[:plan_idx] + other_tail + [(d, False) for d in reordered_sdei]
            definition, head_only = plan[plan_idx]
        plan_idx += 1
        identifier = definition['id']
        host = urllib.parse.urlsplit(definition['url']).netloc
        budget = min(float(getattr(args, 'source_budget', 180)), deadline - time.monotonic())
        if head_only:
            allowance = max(0, head_deadline - time.monotonic()) / max(1, heads_remaining)
            budget = min(budget, 30.0, allowance)
            heads_remaining -= 1
        elif identifier == 'hrss' and source_pack == 'universities-b':
            budget = min(budget, 40.0)
        elif definition.get('adapter') == 'sdei_news' and source_pack == 'universities-b':
            budget = min(budget, 30.0)
        elif definition.get('channel') == 'talks' and not freshness_first:
            budget = min(budget, 30.0, talks_remaining)
        prior = {'jobs':{k:v for k,v in baseline['jobs'].items() if v.get('source_id') == identifier},
                 'sources':{identifier:baseline['sources'][identifier]} if identifier in baseline['sources'] else {},
                 'pending':{identifier:baseline.get('pending', {}).get(identifier, [])},
                 'last_run_at':baseline['last_run_at']}
        prior['jobs'].update({k:v for k,v in state['jobs'].items() if v.get('source_id') == identifier})
        if identifier in state['sources']:
            prior['sources'][identifier] = state['sources'][identifier]
        if identifier in state['pending']:
            prior['pending'][identifier] = state['pending'][identifier]
        prior_source = prior.get('sources', {}).get(identifier, {})
        current_pending_count = sum(retry_due(i, dt.datetime.now(TZ)) for i in prior['pending'][identifier])
        is_small_queue_catchup = bool(
            freshness_first
            and not head_only
            and identifier in small_queue_catchup_ids
            and current_pending_count > 0
        )
        use_drain_only = bool(
            freshness_first
            and not head_only
            and definition.get('adapter') == 'sdei'
            and identifier in completed_heads
            and (current_pending_count >= 40 or (
                definition.get('channel') == 'positions' and current_pending_count >= position_threshold
            ) or is_small_queue_catchup)
        )
        if use_drain_only:
            if is_small_queue_catchup:
                budget = min(budget, small_queue_catchup_budget)
            else:
                # Transfer unused turns to large queues without borrowing from
                # later schools, the latest-page pass or the shard deadline.
                bonus = min(30.0, unused_drain_seconds) if current_pending_count >= 120 else 0.0
                budget = min(budget, 60.0 + bonus)
        own_block = prior_source.get('blocked_until') if collector.block_applies_to_runner(prior_source, definition, explicit_runner) else None
        candidates = [t for t in (own_block, host_blocked_until.get(host)) if t]
        prior_blocked = max(candidates) if candidates else None
        if prior_blocked:
            try:
                if dt.datetime.fromisoformat(prior_blocked) > dt.datetime.now(TZ):
                    now = dt.datetime.now(TZ).isoformat(timespec='seconds')
                    status = make_idle_source_status(
                        definition, status='blocked', last_attempt_at=now,
                        coverage=f'上游安全策略拦截(HTTP 403/420)；持续冷却至 {prior_blocked[:19]}，保留历史记录',
                        last_success_at=prior_source.get('last_success_at'),
                        blocked_until=prior_blocked,
                        blocked_runner=current_runner,
                    )
                    if 'total_items' in prior_source:
                        status['total_items'] = prior_source['total_items']
                    if 'list_complete' in prior_source:
                        status['list_complete'] = prior_source['list_complete']
                    result = dict(prior, sources={identifier: status}, last_run_at=now)
                    combine_states(result)
                    state['sources'][identifier] = status
                    atomic_json(progress_path, state, pretty=False)
                    write_report(args.data_dir, 0 if all(s.get('status') in {'ok', 'deferred', 'blocked'} for s in state['sources'].values()) else 2,
                                 state, source_filter=selected, pack_name=source_pack, emit_summary=False)
                    continue
            except Exception:
                pass
        if definition.get('adapter') == 'sdei' and not is_single_explicit_source and not head_only:
            school = definition['school']
            channel = definition['channel']
            if school not in active_sdei_schools:
                pos_id = f'{school}-positions'
                pos_prior = baseline.get('sources', {}).get(pos_id, {})
                pos_last_succ = pos_prior.get('last_success_at')
                pos_needs_catchup = (
                    pos_prior.get('list_complete') is False or
                    pos_prior.get('status') in {'failed', 'partial'} or
                    bool(pos_prior.get('errors')) or
                    not pos_last_succ or
                    (dt.datetime.now(TZ) - dt.datetime.fromisoformat(pos_last_succ)).total_seconds() > 96 * 3600
                )
                if not use_drain_only and not (channel == 'positions' and pos_needs_catchup):
                    now = dt.datetime.now(TZ).isoformat(timespec='seconds')
                    status = make_idle_source_status(
                        definition, status='deferred', last_attempt_at=now,
                        coverage=f'高校4组轮转排期本轮休眠（当前活跃：第{sdei_group}组），保留历史数据',
                        last_success_at=prior['sources'].get(identifier, {}).get('last_success_at')
                    )
                    if 'total_items' in prior_source:
                        status['total_items'] = prior_source['total_items']
                    if 'list_complete' in prior_source:
                        status['list_complete'] = prior_source['list_complete']
                    if 'blocked_until' in prior_source:
                        status['blocked_until'] = prior_source['blocked_until']
                    if identifier in completed_heads:
                        status = dict(prior_source, backfill_status='deferred')
                    result = dict(prior, sources={identifier: status}, last_run_at=now)
                    combine_states(result)
                    state['sources'][identifier] = status
                    atomic_json(progress_path, state, pretty=False)
                    write_report(args.data_dir, 0 if all(s.get('status') in {'ok', 'deferred', 'blocked'} for s in state['sources'].values()) else 2,
                                 state, source_filter=selected, pack_name=source_pack, emit_summary=False)
                    continue
        retry_deferred = False
        try:
            retry_deferred = bool(prior_source.get('source_retry_after') and
                dt.datetime.fromisoformat(prior_source['source_retry_after']) > dt.datetime.now(TZ))
        except (ValueError, TypeError):
            pass
        # Leave a useful minimum turn for worker startup, list I/O and a
        # checkpoint. Do not launch a backfill with the final few seconds.
        minimum_budget = max(1.0, min(10.0, float(getattr(args, 'source_budget', 180)) / 2)) if freshness_first and not head_only else 1.0
        insufficient_budget = budget <= minimum_budget
        if insufficient_budget or len(host_rejections.get(host, set())) >= 2 or retry_deferred:
            now = dt.datetime.now(TZ).isoformat(timespec='seconds')
            is_host_blocked = len(host_rejections.get(host, set())) >= 2
            reason = ('分片达到软截止；最新页巡检下轮继续' if head_only else '剩余时间不足以安全启动历史回补；保留断点，下轮继续') if insufficient_budget else '同主机多个订阅被拒绝，暂停本轮请求并保留历史'
            talks_deferred = definition.get('channel') == 'talks' and talks_remaining <= 1 and not is_host_blocked
            if talks_deferred:
                reason = '宣讲会增量采集达到本轮180秒预算；保留历史及续采队列，下轮继续'
            consecutive_failures = int(prior_source.get('consecutive_list_failures') or 0)
            is_failure_backoff = retry_deferred and not is_host_blocked and consecutive_failures > 0
            planned_deferred = talks_deferred or (retry_deferred and not is_host_blocked and not is_failure_backoff)
            if retry_deferred and not is_host_blocked:
                reason = f"列表连续读取失败（第 {consecutive_failures} 次），来源退避至 {prior_source['source_retry_after']}；保留历史及待采详情"
            status_value = (
                'blocked'
                if is_host_blocked
                else 'backoff'
                if is_failure_backoff
                else 'deferred'
                if planned_deferred
                else 'partial'
            )
            status = make_idle_source_status(
                definition, status=status_value,
                last_attempt_at=now, coverage=reason,
                last_success_at=prior['sources'].get(identifier, {}).get('last_success_at'),
                errors=[] if planned_deferred else [{'url': definition['url'], 'reason': reason}],
                **({'coverage_warning': reason} if is_failure_backoff else {}),
            )
            if is_host_blocked:
                status['blocked_until'] = (dt.datetime.now(TZ) + dt.timedelta(hours=4)).isoformat(timespec='seconds')
                status['blocked_runner'] = current_runner
                host_blocked_until[host] = status['blocked_until']
            if not head_only and not is_host_blocked and identifier in completed_heads:
                status = dict(prior_source, backfill_status='deferred', backfill_note=reason)
            result = dict(prior, sources={identifier:status}, last_run_at=now)
        else:
            started_source = time.monotonic()
            worker_args = copy.copy(args)
            worker_args.head_only = head_only
            worker_args.drain_queue_only = use_drain_only
            worker_args.sdei_session_dir = sdei_session_dir
            if sdei_reuse_cache_path and identifier in SDEI_REUSE_PILOT_SOURCES:
                worker_args.sdei_reuse_cache = str(sdei_reuse_cache_path)
            result = run_source(definition, prior, worker_args, budget)
            if use_drain_only and not is_small_queue_catchup:
                unused_drain_seconds = max(0, unused_drain_seconds + 60.0 - (time.monotonic() - started_source))
            result_status = result['sources'][identifier]
            if head_only and result_status.get('pages', 0) > 0 and result_status.get('status') in {'ok', 'partial'}:
                result_status['head_scan_pages'] = result_status['pages']
                result_status['head_scan_parsed'] = result_status.get('parsed', 0)
                completed_heads[identifier] = dict(result_status)
            elif not head_only and identifier in completed_heads:
                head = completed_heads[identifier]
                result_status['head_scan_at'] = head.get('head_scan_at')
                result_status['head_scan_pages'] = head['head_scan_pages']
                result_status['head_scan_parsed'] = head['head_scan_parsed']
                result_status['backfill_status'] = result_status.get('status')
                result_status['backfill_mode'] = 'drain_queue_only' if use_drain_only else 'full'
                if 'pending_before' in head or 'pending_before' in result_status:
                    result_status['pending_before'] = head.get('pending_before', result_status.get('pending_before', 0))
                    result_status['pending_added'] = int(head.get('pending_added') or 0) + int(result_status.get('pending_added') or 0)
                    result_status['pending_completed'] = int(head.get('pending_completed') or 0) + int(result_status.get('pending_completed') or 0)
                    head_fetched = head.get('pending_completed_fetched', head.get('pending_completed') or 0)
                    bf_fetched = result_status.get('pending_completed_fetched', result_status.get('pending_completed') or 0)
                    result_status['pending_completed_fetched'] = int(head_fetched or 0) + int(bf_fetched or 0)
                    result_status['pending_completed_reused'] = int(head.get('pending_completed_reused') or 0) + int(result_status.get('pending_completed_reused') or 0)
                    result_status['pending_cache_dequeued'] = int(head.get('pending_cache_dequeued') or 0) + int(result_status.get('pending_cache_dequeued') or 0)
                    result_status['pending_expired_pruned'] = int(head.get('pending_expired_pruned') or 0) + int(result_status.get('pending_expired_pruned') or 0)
                    head_drained = head.get('pending_drained')
                    bf_drained = result_status.get('pending_drained')
                    if head_drained is not None or bf_drained is not None:
                        result_status['pending_drained'] = int(head_drained or 0) + int(bf_drained or 0)
                    else:
                        result_status['pending_drained'] = (
                            result_status['pending_completed']
                            + result_status['pending_cache_dequeued']
                            + result_status['pending_expired_pruned']
                        )
                if result_status.get('status') == 'failed':
                    # A failed historical turn does not erase this run's
                    # successful newest-page read. Keep errors and pending.
                    result_status['status'] = 'partial'
                    result_status['coverage'] = '本轮最新页已巡检；历史回补未完成：' + result_status.get('coverage', '')
            executed_at = dt.datetime.now(TZ)
            if freshness_first and not head_only and definition.get('adapter') == 'sdei':
                result_status['last_backfill_attempt_at'] = executed_at.isoformat(timespec='seconds')
            result_status['last_execution_at'] = executed_at.isoformat(timespec='seconds')
            if result_status.get('pages', 0) > 0:
                result_status['last_list_read_at'] = executed_at.isoformat(timespec='seconds')
                result_status['consecutive_list_failures'] = 0
                result_status['source_retry_after'] = None
            elif prior_source.get('last_list_read_at'):
                result_status['last_list_read_at'] = prior_source['last_list_read_at']
            if not result_status.get('pages', 0) and not use_drain_only and result_status.get('status') in {'failed', 'partial'} and identifier not in completed_heads:
                failures = int(prior_source.get('consecutive_list_failures') or 0) + 1
                result_status['consecutive_list_failures'] = failures
                if failures >= 2:
                    hours = min(12, 2 ** min(failures - 2, 4))
                    result_status['source_retry_after'] = (executed_at + dt.timedelta(hours=hours)).isoformat(timespec='seconds')
            if definition.get('channel') == 'talks' and not freshness_first:
                talks_remaining -= time.monotonic() - started_source
        combine_states(result)
        status = result['sources'][identifier]
        if status.get('blocked_until'):
            if host not in host_blocked_until or status['blocked_until'] > host_blocked_until[host]:
                host_blocked_until[host] = status['blocked_until']
        has_new_or_changed = any(
            v.get('source_id') == identifier and (
                k not in baseline['jobs'] or
                v.get('content_fingerprint') != baseline['jobs'][k].get('content_fingerprint')
            )
            for k, v in result['jobs'].items()
        )
        if definition.get('adapter') == 'sdei' and definition.get('channel') == 'announcements' and has_new_or_changed:
            schools_with_new_announcements.add(definition['school'])
        if any(re.search(r'HTTP Error (?:403|420|429|483)', issue.get('reason','')) for issue in status.get('errors', [])):
            host_rejections.setdefault(host,set()).add(definition.get('school') or identifier)
        if sdei_reuse_cache_path and definition.get('adapter') == 'sdei' and definition.get('channel') == 'positions':
            cache_updated = False
            for job in (result.get('jobs') or {}).values():
                donor = collector.extract_sdei_reuse_donor(job, cutoff=reuse_cutoff)
                if not donor:
                    continue
                bucket = sdei_comid_cache.setdefault(donor['comid'], [])
                replaced = False
                for idx, existing in enumerate(bucket):
                    if existing.get('school') == donor['school'] and existing.get('source_url') == donor['source_url']:
                        if donor['verified_at'] >= str(existing.get('verified_at') or ''):
                            bucket[idx] = donor
                            cache_updated = True
                        replaced = True
                        break
                if not replaced:
                    bucket.append(donor)
                    cache_updated = True
            if cache_updated:
                atomic_json(sdei_reuse_cache_path, {'schema_version': 1, 'by_comid': sdei_comid_cache}, pretty=False)
        if status.get('total_items') is None and 'total_items' in prior_source:
            status['total_items'] = prior_source['total_items']
        if status.get('list_complete') is None and 'list_complete' in prior_source:
            status['list_complete'] = prior_source['list_complete']
        state['jobs'].update({k:v for k,v in result['jobs'].items() if v != baseline['jobs'].get(k)})
        state['sources'].update(result['sources'])
        state['pending'].update(result.get('pending', {}))
        state['last_run_at'] = max(state['last_run_at'], result['last_run_at'])
        # A job-level interruption still leaves an uploadable delta after each source.
        atomic_json(progress_path, state, pretty=False)
        write_report(args.data_dir, 0 if all(s.get('status') in {'ok', 'deferred', 'blocked'} for s in state['sources'].values()) else 2,
                     state, source_filter=selected, pack_name=source_pack, emit_summary=False)
    code = 0 if all(s.get('status') in {'ok', 'deferred', 'blocked'} for s in state['sources'].values()) else 2
    reuse_preview = estimate_sdei_comid_reuse(
        state,
        baseline=baseline,
        refresh_hours=getattr(args, 'refresh_hours', 72),
    )
    write_report(
        args.data_dir,
        code,
        state,
        source_filter=selected,
        pack_name=source_pack,
        reuse_preview=reuse_preview,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['prepare', 'collect', 'merge'])
    parser.add_argument('--public-dir', type=Path, default=ROOT / 'public')
    parser.add_argument('--data-dir', type=Path, default=ROOT / 'data')
    parser.add_argument('--site', default='')
    parser.add_argument('--pages', type=int, default=5)
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--history-days', type=int, choices=range(1,366), default=180, metavar='1..365')
    parser.add_argument('--sources', default='', help='comma-separated source ids for one collection shard')
    parser.add_argument('--source-pack', choices=sorted(SOURCE_PACKS), default='', help='predefined source pack for one collection shard')
    parser.add_argument('--nas-checkpoint', type=Path, help='Persistent universities-b delta outside the checkout')
    parser.add_argument('--shards-dir', type=Path, default=ROOT / 'data' / 'shards', help='downloaded collector shard artifact directory')
    parser.add_argument('--expected-shards', default='', help='comma-separated source pack names expected during merge')
    parser.add_argument('--refresh-hours', type=int, default=72,
                        help='reuse recently verified detail pages for this many hours')
    parser.add_argument('--freshness-first', action='store_true', help='巡检所有高校最新页，再按剩余预算轮转补历史详情')
    parser.add_argument('--source-budget', type=float, default=180, help='hard wall-clock budget per isolated source process')
    parser.add_argument('--shard-budget', type=float, default=1080, help='stop starting sources before the CI hard timeout')
    parser.add_argument('--probe-budget', type=int, default=10,
                        help='maximum number of active historical announcements to probe/re-check per source')
    parser.add_argument('--detail-timeout', type=float, default=8,
                        help='network timeout in seconds for individual detail pages')
    parser.add_argument('--detail-retries', type=int, default=1,
                        help='number of retries for an individual detail page')
    parser.add_argument('--detail-failure-limit', type=int, default=6,
                        help='open a source circuit after this many consecutive detail failures')
    parser.add_argument('--sdei-group', type=int, default=None, help='override SDEI rotation group index (0..3)')
    parser.add_argument('--deep-scan', action='store_true', help='bypass safe early exit and scan all rotation groups and positions')
    parser.add_argument('--force-positions', action='store_true', help='force scanning SDEI position endpoints')
    args = parser.parse_args()
    try:
        if args.operation == 'prepare':
            prepare(args.public_dir, args.data_dir, args.site)
        elif args.operation == 'collect':
            collect(args)
        else:
            expected = [value for value in args.expected_shards.split(',') if value]
            merge_shards(args.public_dir, args.data_dir, args.shards_dir, args.days, expected or None)
    except (ValueError, KeyError, OSError) as error:
        message = str(error).replace('%', '%25').replace('\r', '%0D').replace('\n', '%0A')
        print(f'::error::{message}', file=sys.stderr)
        raise SystemExit(1)
