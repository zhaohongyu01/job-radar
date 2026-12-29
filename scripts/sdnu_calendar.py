"""Collect only public SDNU calendar facts from a working domestic connection."""
import argparse
from datetime import date, datetime, timedelta
import json
import os
import re
import subprocess
import sys

import collect as c

SOURCE = next(s for s in c.SOURCES if s['id'] == 'sdnu-graduate-talks')
ARTICLE = re.compile(r'http://www\.yjsjy\.sdnu\.edu\.cn/info/1031/(\d+)\.htm')


def capture():
    now = datetime.now(c.TZ)
    url = SOURCE['url']
    rows = c.sdnu_graduate_list(c.fetch(url, timeout=6, retries=0), url)
    events = []
    for row in rows:
        match = ARTICLE.fullmatch(row['url'])
        if not match or date.fromisoformat(row['published_at']) < now.date() - timedelta(days=60):
            continue
        try:
            html = c.fetch(row['url'], timeout=6, retries=0)
            facts = c.sdnu_graduate_event(html, row)['structured']
        except (OSError, ValueError) as error:
            print(f"Skipped {row['url']}: {error}", file=sys.stderr)
            continue
        events.append(dict(article=match[1], title=row['title'], published=row['published_at'],
                           date=facts['fairDate'], start=facts['fairStartTime'], end=facts.get('fairEndTime'),
                           venue=facts['fairAddress']))
    if not events:
        raise ValueError('No confirmed schedules to supplement')
    return {'observed_at': now.isoformat(timespec='seconds'), 'events': events}


def supplement(state, document):
    """Do not renew the NAS success timestamp or replace newer official data."""
    sid = SOURCE['id']
    status = state['sources'].get(sid, {})
    partial = status.get('status') == 'partial'
    if status.get('status') not in {'failed', 'backoff', 'partial'}:
        return
    data = json.loads(document)
    observed = datetime.fromisoformat(data['observed_at']).astimezone(c.TZ)
    if not timedelta(0) <= datetime.now(c.TZ) - observed <= timedelta(hours=36):
        return
    stamp = observed.isoformat(timespec='seconds')
    if stamp <= max(status.get('last_list_read_at') or '', status.get('supplemented_at') or ''):
        return

    pending = state.get('pending', {}).get(sid, [])
    queued = {item['url']: item for item in pending}
    incoming, confirmed = [], set()
    for event in data['events']:
        if not re.fullmatch(r'\d+', event['article']):
            continue
        url = f"http://www.yjsjy.sdnu.edu.cn/info/1031/{event['article']}.htm"
        if partial and url not in queued:
            continue
        item = dict(url=url, title=event['title'], kind='宣讲会', published_at=event['published'],
                    structured=dict(schoolName='山东师范大学', fairDate=event['date'],
                                    fairStartTime=event['start'], fairEndTime=event.get('end'),
                                    fairAddress=event['venue']))
        old = state['jobs'].get(c.item_id(item))
        if old and old.get('last_verified_at', '') >= stamp:
            continue
        if url in queued and queued[url].get('title') != item['title']:
            continue
        job = c.calendar_record(item, SOURCE, old)
        if not job or not job['talk_event']['start_time'] or not job['talk_event']['venue']:
            continue
        incoming.append(job)
        confirmed.add(url)

    if incoming:
        state['jobs'], _ = c.merge(state['jobs'], incoming, stamp)
        remaining = [row for row in pending if row['url'] not in confirmed]
        state.setdefault('pending', {})[sid] = remaining
        c._attach_queue_stats(status, set(queued), remaining, reused_urls=confirmed)
        status['supplemented_at'] = stamp
        today = datetime.now(c.TZ).date().isoformat()
        upcoming = sum(job['talk_event']['date'] >= today for job in incoming)
        prefix = 'NAS 部分详情未取得' if partial else 'NAS 未读到列表'
        status['coverage'] = (f"{prefix}，补录核对了 {len(incoming)} 场官网日程，"
                              f"其中今天及以后 {upcoming} 场，核实时间 {stamp}")
        print(status['coverage'])


def local_github_client():
    """Use the signed-in user's existing Git helper, never a token in the task arguments."""
    from publish_reputation import GitHub
    repo = 'zhaohongyu01/job-radar'
    credentials = subprocess.run(
        ['git', 'credential', 'fill'],
        input=f'protocol=https\nhost=github.com\npath={repo}\n\n',
        env=dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='never'),
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        capture_output=True, text=True, timeout=20, check=True,
    )
    values = dict(line.split('=', 1) for line in credentials.stdout.splitlines() if '=' in line)
    return GitHub(repo, values['password'])


def publish(api, document):
    path = '/actions/variables'
    name = 'SDNU_CALENDAR'
    body = {'name': name, 'value': document}
    if api.request(f'{path}/{name}', missing=True) is None:
        api.request(path, method='POST', body=body)
    else:
        api.request(f'{path}/{name}', method='PATCH', body=body)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--publish', metavar='OWNER/REPO', help='update SDNU_CALENDAR using GH_TOKEN')
    target.add_argument('--publish-local', action='store_true',
                        help='update Job Radar SDNU_CALENDAR via the local Git credential helper')
    args = parser.parse_args()
    if args.publish and not os.environ.get('GH_TOKEN'):
        parser.error('--publish requires GH_TOKEN with repository Variables write access')
    data = capture()
    document = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    if args.publish or args.publish_local:
        from publish_reputation import GitHub
        client = local_github_client() if args.publish_local else GitHub(args.publish, os.environ['GH_TOKEN'])
        publish(client, document)
        print(f"Updated SDNU_CALENDAR with {len(data['events'])} public schedules")
    else:
        print(document)
