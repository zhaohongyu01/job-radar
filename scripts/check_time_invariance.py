#!/usr/bin/env python3
"""Run Python and/or TypeScript unit tests under synthetic clocks to catch wall-clock time bombs.

Examples:
  python scripts/check_time_invariance.py
  python scripts/check_time_invariance.py --suite ts
  python scripts/check_time_invariance.py --suite all --dates 2027-12-28T10:00:00+08:00 2028-02-29T10:00:00+08:00
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _real_dt
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TZ = _real_dt.timezone(_real_dt.timedelta(hours=8))

_NODE_FAKE_CLOCK_PRELOAD = """\
const iso = process.env.JOB_RADAR_FAKE_NOW;
if (iso) {
  const baseTarget = Date.parse(iso);
  if (!Number.isFinite(baseTarget)) {
    throw new Error(`Invalid JOB_RADAR_FAKE_NOW timestamp: ${iso}`);
  }
  const RealDate = globalThis.Date;
  const baseReal = RealDate.now();
  const currentNow = () => baseTarget + Math.max(0, RealDate.now() - baseReal);
  class FakeDate extends RealDate {
    constructor(...args) {
      if (args.length === 0) super(currentNow());
      else super(...args);
    }
    static now() {
      return currentNow();
    }
  }
  FakeDate.parse = RealDate.parse;
  FakeDate.UTC = RealDate.UTC;
  globalThis.Date = FakeDate;
}
"""


def default_target_dates(now: _real_dt.datetime | None = None) -> list[str]:
    """Return representative future boundary timestamps: year-end Dec 28 and +400 days (UTC/CST split)."""
    ref = (now or _real_dt.datetime.now(TZ)).astimezone(TZ)
    today = ref.date()
    cross_year = today.year + 1 if (today.month == 12 and today.day >= 28) else today.year
    dec_boundary = _real_dt.datetime(cross_year, 12, 28, 10, 0, 0, tzinfo=TZ).isoformat(timespec='seconds')
    # 05:30+08:00 expressed in UTC (21:30Z previous day) matches the scheduled GitHub Actions UTC runner
    # window so tests are exercised across both >180/>365 day horizons and UTC-vs-CST day boundaries.
    future_cst = _real_dt.datetime.combine(
        today + _real_dt.timedelta(days=400),
        _real_dt.time(5, 30, 0),
        tzinfo=TZ,
    )
    future_utc = future_cst.astimezone(_real_dt.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    return [dec_boundary, future_utc]


def install_fake_clock(target_iso: str) -> None:
    """Patch datetime.date, datetime.datetime, and time.time synchronously before importing modules."""
    target_dt = _real_dt.datetime.fromisoformat(target_iso.replace('Z', '+00:00'))
    if target_dt.tzinfo is None:
        target_dt = target_dt.replace(tzinfo=TZ)

    # Pre-import openpyxl before patching datetime so its descriptors keep binding
    # the genuine C datetime.datetime class.
    try:
        import openpyxl  # noqa: F401
    except ImportError:
        pass

    real_datetime = _real_dt.datetime
    real_date = _real_dt.date
    real_monotonic = time.monotonic
    base_mono = real_monotonic()
    base_epoch = target_dt.timestamp()

    def _virtual_dt() -> _real_dt.datetime:
        elapsed = max(0.0, real_monotonic() - base_mono)
        return target_dt + _real_dt.timedelta(seconds=elapsed)

    class _FakeDateMeta(type):
        def __instancecheck__(cls, instance):
            return isinstance(instance, real_date)

        def __subclasscheck__(cls, subclass):
            return subclass is cls or issubclass(subclass, real_date)

    class _FakeDateTimeMeta(_FakeDateMeta):
        def __instancecheck__(cls, instance):
            return isinstance(instance, real_datetime)

        def __subclasscheck__(cls, subclass):
            return subclass is cls or issubclass(subclass, real_datetime)

    class FakeDate(real_date, metaclass=_FakeDateMeta):
        @classmethod
        def today(cls):
            v = _virtual_dt()
            return real_date(v.year, v.month, v.day)

    class FakeDateTime(real_datetime, metaclass=_FakeDateTimeMeta):
        @classmethod
        def now(cls, tz=None):
            v = _virtual_dt()
            if tz is None:
                return real_datetime(
                    v.year, v.month, v.day,
                    v.hour, v.minute, v.second, v.microsecond,
                )
            converted = v.astimezone(tz)
            return real_datetime(
                converted.year, converted.month, converted.day,
                converted.hour, converted.minute, converted.second, converted.microsecond,
                tzinfo=converted.tzinfo,
            )

        @classmethod
        def utcnow(cls):
            converted = _virtual_dt().astimezone(_real_dt.timezone.utc)
            return real_datetime(
                converted.year, converted.month, converted.day,
                converted.hour, converted.minute, converted.second, converted.microsecond,
            )

        @classmethod
        def today(cls):
            return cls.now()

    def fake_time() -> float:
        return base_epoch + max(0.0, real_monotonic() - base_mono)

    _real_dt.date = FakeDate
    _real_dt.datetime = FakeDateTime
    time.time = fake_time


def run_single_date(target_iso: str, start_dir: str, pattern: str) -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    install_fake_clock(target_iso)
    started = time.monotonic()
    loader = unittest.TestLoader()
    suite = loader.discover(start_dir, pattern=pattern)
    buf = io.StringIO()
    runner = unittest.TextTestRunner(stream=buf, verbosity=1)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        result = runner.run(suite)
    elapsed = time.monotonic() - started

    if result.testsRun == 0:
        print(f'Time-invariance FAILED [{target_iso}]: discovered 0 tests in {start_dir!r} ({pattern!r})', file=sys.stderr)
        return 1

    if result.failures or result.errors:
        print(
            f'Time-invariance FAILED [{target_iso}]: ran={result.testsRun} '
            f'failures={len(result.failures)} errors={len(result.errors)} ({elapsed:.1f}s)',
            file=sys.stderr,
        )
        for kind, items in (('FAIL', result.failures), ('ERROR', result.errors)):
            for test, tb in items:
                print(f'[{kind}] {test.id()}\n{tb.rstrip()}', file=sys.stderr)
        return 1

    print(f'Time-invariance OK [{target_iso}]: {result.testsRun} Python tests passed in {elapsed:.1f}s')
    return 0


def run_ts_single_date(target_iso: str, ts_files: list[str]) -> int:
    if not ts_files:
        print(f'Time-invariance FAILED [{target_iso}]: discovered 0 TypeScript test files', file=sys.stderr)
        return 1
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        preload = Path(tmp) / 'fake_clock_preload.mjs'
        preload.write_text(_NODE_FAKE_CLOCK_PRELOAD, encoding='utf-8')
        env = dict(os.environ)
        env['JOB_RADAR_FAKE_NOW'] = target_iso
        cmd = [
            'node',
            '--experimental-strip-types',
            '--import',
            preload.as_uri(),
            '--test',
            *ts_files,
        ]
        completed = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True)
    elapsed = time.monotonic() - started
    if completed.returncode != 0:
        print(f'Time-invariance FAILED [{target_iso}] (TypeScript, {elapsed:.1f}s):', file=sys.stderr)
        if completed.stdout:
            print(completed.stdout.rstrip(), file=sys.stderr)
        if completed.stderr:
            print(completed.stderr.rstrip(), file=sys.stderr)
        return 1
    print(f'Time-invariance OK [{target_iso}]: {len(ts_files)} TypeScript test files passed in {elapsed:.1f}s')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Verify unit tests pass under synthetic clocks.')
    parser.add_argument('--suite', choices=('python', 'ts', 'all'), default='python',
                        help='Which test suite(s) to verify under synthetic clocks')
    parser.add_argument('--dates', nargs='*', help='ISO-8601 timestamps to simulate (defaults to next Dec 28 and +400 days)')
    parser.add_argument('--start-dir', default=str(ROOT / 'tests'), help='Directory passed to Python unittest discovery')
    parser.add_argument('--pattern', default='test_*.py', help='Filename glob passed to Python unittest discovery')
    parser.add_argument('--ts-files', nargs='*', help='Explicit TypeScript test files (defaults to tests/*.test.ts)')
    parser.add_argument('--single-date', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.single_date:
        return run_single_date(args.single_date, args.start_dir, args.pattern)

    targets = args.dates or default_target_dates()
    env = dict(os.environ)
    env['PYTHONPATH'] = str(ROOT) + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    failed = 0

    if args.suite in ('python', 'all'):
        for target in targets:
            cmd = [
                sys.executable,
                str(Path(__file__).resolve()),
                '--single-date',
                target,
                '--start-dir',
                args.start_dir,
                '--pattern',
                args.pattern,
            ]
            completed = subprocess.run(cmd, cwd=str(ROOT), env=env)
            if completed.returncode != 0:
                failed += 1

    if args.suite in ('ts', 'all'):
        ts_files = args.ts_files or [str(p) for p in sorted((ROOT / 'tests').glob('*.test.ts'))]
        for target in targets:
            if run_ts_single_date(target, ts_files) != 0:
                failed += 1

    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
