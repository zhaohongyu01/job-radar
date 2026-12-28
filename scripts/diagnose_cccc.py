"""Dry-run both CCCC feeds with the NAS worker limits and an isolated baseline."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import ci_collect
import collect


def main():
    complete = True
    with TemporaryDirectory() as directory:
        args = SimpleNamespace(data_dir=Path(directory), source_pack='universities-b',
                               pages=2, days=30, refresh_hours=72, probe_budget=0)
        for sid in collect.CCCC_SOURCES:
            source = next(s for s in collect.SOURCES if s['id'] == sid)
            baseline = dict(jobs={}, sources={}, pending={}, last_run_at='')
            result = ci_collect.run_source(source, baseline, args, ci_collect.CCCC_NAS_BUDGET)
            row = result['sources'][sid]
            count = len(result['jobs'])
            print(f"{sid}: {row['status']}, pages={row.get('pages', 0)}, jobs={count}, "
                  f"complete={row.get('inventory_complete')}, seconds={row['elapsed_seconds']}")
            if row['status'] != 'ok' or not row.get('inventory_complete') or not count:
                complete = False
                reason = next((e['reason'] for e in row.get('errors', [])), row.get('coverage', ''))
                print(f"::warning::{sid} 未取得完整岗位列表，暂不迁移。{reason}")
    return 0 if complete else 1


if __name__ == '__main__':
    raise SystemExit(main())
