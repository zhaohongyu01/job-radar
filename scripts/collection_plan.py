"""Give fresh discoveries a bounded turn before historical detail backlogs."""
import datetime as dt
from itertools import zip_longest
from collections import deque
import hashlib
import json
import re
import ssl
import urllib.error


class SdeiDetailSystemError(ValueError):
    """The detail API returned a code:500 placeholder instead of a position."""


def listing_signature(item):
    structured = item.get('structured') or {}
    keys = ('fairDate', 'fairStartTime', 'fairEndTime', 'schoolName', 'fairAddress', 'fairName',
            'companyName', 'jobsort2', 'areaString', 'degreereq', 'specialty', 'basewage',
            'requestnum', 'jobdescribe', 'workexp', 'endtime', 'starttime')
    facts = {key: structured[key] for key in keys if key in structured}
    if not facts:
        return None
    return hashlib.sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _interleave_backfill_schools(schools, backfill_priority, pending_counts=None,
                                 high_backlog_threshold=40, high_backlog_ratio=3,
                                 active_sdei_schools=None, small_queue_ids=None,
                                 oldest_due_by_source=None):
    small_queue_ids = set(small_queue_ids or ())
    oldest_due_by_source = oldest_due_by_source or {}
    if not pending_counts and not small_queue_ids:
        return sorted(schools, key=backfill_priority)
    high_backlog = []
    normal = []
    for source in schools:
        if int((pending_counts or {}).get(source['id'], 0) or 0) >= high_backlog_threshold:
            high_backlog.append(source)
        else:
            normal.append(source)

    def high_key(source):
        bp = backfill_priority(source)
        last_bf = bp[0] if isinstance(bp, tuple) else bp
        return (last_bf, -int((pending_counts or {}).get(source['id'], 0) or 0), source['id'])

    def normal_key(source):
        # Place active-group schools first, then bounded small-queue catchups
        # ordered by oldest due item, then inactive rotation-deferred schools.
        sid = source['id']
        if active_sdei_schools is None:
            tier = 0
            tie = ''
        elif source.get('school') in active_sdei_schools:
            tier = 0
            tie = ''
        elif sid in small_queue_ids:
            tier = 1
            tie = oldest_due_by_source.get(sid) or '9999'
        elif source.get('channel') == 'positions':
            tier = 2
            tie = ''
        else:
            tier = 3
            tie = ''
        return (tier, tie, backfill_priority(source))

    if not high_backlog:
        return sorted(normal, key=normal_key)

    high_sorted = sorted(high_backlog, key=high_key)
    normal_sorted = sorted(normal, key=normal_key)
    ordered = []
    ratio = max(1, int(high_backlog_ratio or 3))
    hi_idx = 0
    no_idx = 0
    while hi_idx < len(high_sorted) or no_idx < len(normal_sorted):
        for _ in range(ratio):
            if hi_idx < len(high_sorted):
                ordered.append(high_sorted[hi_idx])
                hi_idx += 1
        if no_idx < len(normal_sorted):
            ordered.append(normal_sorted[no_idx])
            no_idx += 1
    return ordered


def scan_plan(definitions, priority, freshness_first=False, backfill_priority=None,
              pending_counts=None, high_backlog_threshold=40, high_backlog_ratio=3,
              active_sdei_schools=None):
    if not freshness_first:
        return [(source, False) for source in definitions]
    schools = [source for source in definitions if source.get('adapter') == 'sdei']
    backfill_priority = backfill_priority or priority
    announcements = sorted((s for s in schools if s.get('channel') == 'announcements'), key=priority)
    talks = sorted((s for s in schools if s.get('channel') == 'talks'), key=priority)
    positions = sorted((s for s in schools if s.get('channel') == 'positions'), key=priority)
    # No school rotation in this newest-page pass. Rotation applies only to backfill.
    heads = [source for pair in zip_longest(announcements, talks) for source in pair if source]
    heads.extend(positions)
    others = [source for source in definitions if source.get('adapter') != 'sdei']
    backfill_schools = _interleave_backfill_schools(
        schools,
        backfill_priority,
        pending_counts=pending_counts,
        high_backlog_threshold=high_backlog_threshold,
        high_backlog_ratio=high_backlog_ratio,
        active_sdei_schools=active_sdei_schools,
    )
    # NAS owns Nankai, SCU and SDNU Graduate (overseas cloud IPs blocked or unreachable).
    # Do not leave them behind all 72 school head scans where the shard deadline can starve them.
    # Space out UPC's two feeds on the same host without sleeping or adding retries.
    early_nas = [source for source in others if source['id'] in {'nankai', 'scu-talks', 'sdnu-graduate-talks', 'upc-talks-public'}]
    if early_nas:
        early_ids = {source['id'] for source in early_nas}
        others = [source for source in others if source['id'] not in early_ids]
        return ([(source, True) for source in heads[:4]] + [(source, False) for source in early_nas] +
                [(source, True) for source in heads[4:]] +
                [(source, False) for source in others + backfill_schools])
    return [(source, True) for source in heads] + [(source, False) for source in others + backfill_schools]


def retry_due(item, now):
    try:
        return not item.get('detail_retry_after') or dt.datetime.fromisoformat(item['detail_retry_after']) <= now
    except (ValueError, TypeError):
        return True


def summarize_pending_queue(items, now=None):
    """Break a pending detail queue down into immediately due vs cooling items."""
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    queued = [i for i in (items or []) if isinstance(i, dict)]
    due_items = [i for i in queued if retry_due(i, now)]
    ages = [i.get('detail_queued_at') for i in queued if i.get('detail_queued_at')]
    due_ages = [i.get('detail_queued_at') for i in due_items if i.get('detail_queued_at')]
    oldest_due_at = min(due_ages, default=None)
    oldest_due_hours = None
    if oldest_due_at:
        try:
            parsed = dt.datetime.fromisoformat(oldest_due_at)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=now.tzinfo)
            oldest_due_hours = round(max(0.0, (now - parsed).total_seconds() / 3600.0), 1)
        except ValueError:
            oldest_due_hours = None
    return {
        'pending_details': len(queued),
        'pending_due': len(due_items),
        'pending_cooling': len(queued) - len(due_items),
        'oldest_pending_at': min(ages, default=None),
        'oldest_due_at': oldest_due_at,
        'oldest_due_hours': oldest_due_hours,
        'pending_age_unknown': len(queued) - len(ages),
    }


def defer_detail(item, now, error=None, *, code_only=False):
    cert_error = isinstance(error, ssl.SSLCertVerificationError) or (
        isinstance(error, urllib.error.URLError)
        and isinstance(getattr(error, 'reason', None), ssl.SSLCertVerificationError)
    )
    transport = not cert_error and (
        isinstance(error, (TimeoutError, ConnectionError)) or (
            isinstance(error, urllib.error.URLError) and not isinstance(error, urllib.error.HTTPError)
        )
    )
    if transport:
        # A temporary route outage is not evidence of a broken detail URL.
        # Keep a separate bounded backoff so it cannot exile a valid item for
        # 32–72 hours after several unsuccessful collection runs.
        attempts = min(12, int(item.get('detail_transport_failures') or 0) + 1)
        item['detail_transport_failures'] = attempts
        item['detail_retry_after'] = (now + dt.timedelta(hours=min(4, 2 ** min(attempts - 1, 2)))).isoformat(timespec='seconds')
        return
    attempts = min(12, int(item.get('detail_failures') or 0) + 1)
    item['detail_failures'] = attempts
    # A broken historical URL or expired TLS certificate must not consume every later run's detail budget.
    hours = min(72, 2 ** min(attempts, 7))
    if isinstance(error, SdeiDetailSystemError):
        # Repeated code=500 stubs with opaque occupation codes (B023, 19002) are
        # cooled for up to 7 days while ordinary named roles keep 24-72h retries.
        hours = min(168, 72 * attempts) if (code_only and attempts >= 2) else min(72, 24 * attempts)
    elif cert_error or isinstance(error, ValueError) or getattr(error, 'code', None) in (404, 410):
        hours = max(24, hours)
    item['detail_retry_after'] = (now + dt.timedelta(hours=hours)).isoformat(timespec='seconds')


def _item_deadline_date(item):
    raw = (
        item.get('deadline')
        or (item.get('structured') or {}).get('endtime')
        or (item.get('structured') or {}).get('endTime')
        or ''
    )
    text = str(raw).strip().replace('/', '-')[:10]
    return text if re.fullmatch(r'20\d{2}-\d{2}-\d{2}', text) else ''


def prioritize_details(items, jobs, now=None, *, oldest_first=False):
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now.date().isoformat()
    urgent_cutoff = (now.date() + dt.timedelta(days=14)).isoformat()

    def key(item):
        old = jobs.get(item.get('target_id') or '', {})
        if not old:
            old = jobs.get(hashlib.sha256(item.get('identity', item['url']).encode()).hexdigest()[:20], {})
        verified = bool(old.get('last_verified_at') and old.get('detail_verification') != 'failed'
                        and not old.get('classification_note', '').startswith('仅核实'))
        digits = re.sub(r'[^0-9]', '', str(item.get('published_at') or ''))[:8]
        event_date = str((item.get('structured') or {}).get('fairDate') or '').replace('/', '-')[:10]
        is_event = bool(re.fullmatch(r'20\d{2}-\d{2}-\d{2}', event_date))
        past_event = is_event and event_date < today
        deadline_date = '' if is_event else _item_deadline_date(item)
        past_deadline = bool(deadline_date and deadline_date < today)
        is_ended = past_event or past_deadline
        failures = int(item.get('detail_failures') or 0)
        urgent_deadline = bool(
            not is_ended and not is_event and not verified and failures == 0
            and deadline_date and today <= deadline_date <= urgent_cutoff
        )
        if is_event and not past_event:
            date_order = int(event_date.replace('-', ''))
        elif urgent_deadline:
            date_order = int(deadline_date.replace('-', ''))
        else:
            date_order = -int(digits or '0')
        return (is_ended, verified, failures, not urgent_deadline, date_order)

    ordered = sorted(items, key=key)
    # Reserve one in five admissions for old unverified discoveries. Otherwise
    # a busy latest-page feed can starve thousands of due details forever.
    # No additional requests/budget; ended talks and expired positions remain last.
    recovery, primary, ended = [], [], []
    for item in ordered:
        rank = key(item)
        if rank[0]:
            ended.append(item)
            continue
        try:
            queued = dt.datetime.fromisoformat(item.get('detail_queued_at') or '')
            overdue = now - queued >= dt.timedelta(days=1)
        except (ValueError, TypeError):
            overdue = False
        is_urgent = not rank[3]
        if overdue and not rank[1] and not is_urgent and not (item.get('structured') or {}).get('fairDate'):
            recovery.append(item)
        else:
            primary.append(item)
    # Within a failure tier, serve the oldest discovery first. Sorting only by
    # age let the same six broken URLs trip the circuit before any new detail.
    recovery.sort(key=lambda item: (int(item.get('detail_failures') or 0), item.get('detail_queued_at') or ''))
    recovery = deque(recovery)
    scheduled = []
    if oldest_first and recovery:
        scheduled.append(recovery.popleft())
    for start in range(0, len(primary), 4):
        scheduled.extend(primary[start:start + 4])
        if recovery:
            scheduled.append(recovery.popleft())
    ordered = scheduled + list(recovery)
    if oldest_first:
        # A queue-only turn has no fresh list to interleave. Keep one retry
        # per five requests while there are still untried details.
        untried = [item for item in ordered if not item.get('detail_failures')]
        retries = deque(item for item in ordered if item.get('detail_failures'))
        ordered = []
        for start in range(0, len(untried), 4):
            ordered.extend(untried[start:start + 4])
            if retries:
                ordered.append(retries.popleft())
        ordered.extend(retries)
    return ordered + ended
