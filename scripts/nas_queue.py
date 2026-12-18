"""Cloud-side waiting limit and failure summary for the NAS workflow."""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import time


def api(path, *args):
    return subprocess.check_output(['gh', 'api', f'repos/{os.environ["GITHUB_REPOSITORY"]}/actions/'
                                    f'runs/{os.environ["GITHUB_RUN_ID"]}/{path}', *args], timeout=20)


def job_for_attempt():
    jobs = json.loads(api(f'attempts/{os.environ["GITHUB_RUN_ATTEMPT"]}/jobs'))['jobs']
    target = os.environ.get('NAS_JOB', 'collect')
    return next((j for j in jobs if j['name'] == target), None)


def note(message, level='notice'):
    print(f'::{level}::{message}', flush=True)
    with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
        print(f'- {message}', file=summary)


def waiting(job):
    return job['status'] == 'queued' and not job.get('runner_id')


def watch():
    warned = False
    for poll in range(38):
        try:
            job = job_for_attempt()
            if job:
                created = datetime.fromisoformat(job['created_at'])
                if not waiting(job):
                    if job.get('started_at'):
                        seconds = (datetime.fromisoformat(job['started_at']) - created).total_seconds()
                        note(f'NAS 任务已接单，排队 {seconds:.0f} 秒。')
                    return
                elapsed = (datetime.now(timezone.utc) - created).total_seconds()
                if elapsed >= 600 and not warned:
                    note('NAS 已排队 10 分钟，请检查 Runner 是否忙碌以及代理能否连接 GitHub。', 'warning')
                    warned = True
                if elapsed >= 1800:
                    current = job_for_attempt()
                    if not current or current['id'] != job['id'] or not waiting(current):
                        return
                    note('NAS 排队超过 30 分钟仍未接单，请求取消本轮，保留线上数据。', 'warning')
                    api('cancel', '--method', 'POST')
                    return
        except (subprocess.SubprocessError, ValueError):
            print('GitHub 状态接口暂不可用，稍后重新查询。', flush=True)
        time.sleep(10 if poll == 0 else 60)
    note('无法确认本轮 NAS 排队状态，未强制中断任务。', 'warning')


def failure_reason(job):
    steps = job.get('steps', [])
    for step in steps:
        if step['status'] == 'in_progress':
            return f'Runner 在「{step["name"]}」期间中断，请检查 Runner 和代理日志。'
    failed = next((s['name'] for s in reversed(steps) if s['conclusion'] == 'failure'), '')
    if failed == 'Stage completed sources from persistent volume':
        return 'NAS 无法读取采集断点，请检查 runner-state 卷。'
    if failed == 'Upload Shard State':
        return 'NAS 上传采集结果失败，请检查 GitHub 产物服务和代理。'
    if failed == 'Collect universities on NAS':
        return '高校采集进程报错，请查看采集步骤。'
    if failed:
        return f'NAS 准备阶段「{failed}」失败，请查看该步骤。'
    if job.get('conclusion') == 'success':
        return 'NAS 已完成，云端下载采集结果失败，请检查产物服务和保留时间。'
    return 'NAS 任务未正常结束，请查看 collect 的错误注释。'


if __name__ == '__main__':
    if sys.argv[1] == 'watch':
        watch()
    elif sys.argv[1] == 'diagnose':
        note(failure_reason(job_for_attempt() or {}) + ' 本次未合并或发布。', 'warning')
