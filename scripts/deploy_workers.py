"""Retry only transient static-asset uploads, before the Worker is published."""
import os
import re
import subprocess
import sys
import time


COMMAND = ['npx', '--yes', '--package', 'wrangler@4.92.0', 'wrangler', 'deploy',
           '--config', 'dist/server/wrangler.json', '--keep-vars']


def report(message):
    print(message, flush=True)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as summary:
            print(f'- {message}', file=summary)


def deploy():
    for attempt, delay in enumerate((30, 90, 0), 1):
        result = subprocess.run(COMMAND, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=dict(os.environ, NO_COLOR='1'))
        print(result.stdout, flush=True)
        if not result.returncode:
            if attempt > 1:
                report(f'Cloudflare 静态文件上传已恢复，第 {attempt} 次部署成功。')
            return 0
        errors = re.findall(r'/workers/assets/upload\S*\s*->\s*(\d{3})\b', result.stdout)
        if not errors or errors[-1] not in {'429', '500', '502', '503', '504'}:
            report('Cloudflare 发布失败，未识别到可重试的静态文件上传错误，请查看部署日志。')
            return result.returncode
        reason = f'Cloudflare 静态文件上传返回 HTTP {errors[-1]}'
        if not delay:
            report(f'{reason}，共尝试 {attempt} 次仍失败，采集结果与部署状态请分开核对。')
            return result.returncode
        report(f'{reason}，等待 {delay} 秒后复用本轮构建重试。')
        time.sleep(delay)


if __name__ == '__main__':
    sys.exit(deploy())
