import datetime as dt
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts' / 'check_time_invariance.py'
if str(ROOT / 'scripts') not in sys.path:
    sys.path.insert(0, str(ROOT / 'scripts'))
import check_time_invariance as cti


class TimeInvarianceGuardTests(unittest.TestCase):
    def test_default_target_dates_cover_cross_year_and_utc_cst_split_beyond_one_year(self):
        ref = dt.datetime(2027, 1, 2, 12, 0, 0, tzinfo=cti.TZ)
        dates = cti.default_target_dates(ref)
        self.assertEqual(dates, ['2027-12-28T10:00:00+08:00', '2028-02-05T21:30:00Z'])

        late_dec = dt.datetime(2027, 12, 29, 12, 0, 0, tzinfo=cti.TZ)
        late_dates = cti.default_target_dates(late_dec)
        self.assertEqual(late_dates[0], '2028-12-28T10:00:00+08:00')
        self.assertEqual(late_dates[1], '2029-01-31T21:30:00Z')

    def test_guard_catches_hardcoded_expiry_time_bomb_and_preserves_clock_contracts(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / 'test_good.py').write_text(
                'import datetime as dt, time, unittest\n'
                'class Good(unittest.TestCase):\n'
                '    def test_relative_and_isinstance_and_time_sync(self):\n'
                '        now_cst = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))\n'
                '        now_utc = dt.datetime.now(dt.timezone.utc)\n'
                '        today_local = dt.date.today()\n'
                '        self.assertIsInstance(now_cst, dt.datetime)\n'
                '        self.assertIsInstance(now_cst, dt.date)\n'
                '        self.assertIsInstance(today_local, dt.date)\n'
                '        self.assertNotIsInstance(today_local, dt.datetime)\n'
                '        self.assertLess(abs(now_utc.timestamp() - time.time()), 5.0)\n'
                '        today = now_cst.date()\n'
                '        self.assertGreater((today + dt.timedelta(days=30)).isoformat(), today.isoformat())\n',
                encoding='utf-8',
            )
            ok = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    '--start-dir', str(tmp_path),
                    '--dates', '2027-01-01T00:05:00+08:00', '2027-12-31T21:30:00Z', '2030-06-15T10:00:00+08:00',
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn('Time-invariance OK [2027-01-01T00:05:00+08:00]', ok.stdout)
            self.assertIn('Time-invariance OK [2027-12-31T21:30:00Z]', ok.stdout)
            self.assertIn('Time-invariance OK [2030-06-15T10:00:00+08:00]', ok.stdout)

            (tmp_path / 'test_bomb.py').write_text(
                'import datetime as dt, unittest\n'
                'class Bomb(unittest.TestCase):\n'
                '    def test_hardcoded_deadline(self):\n'
                '        today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date().isoformat()\n'
                '        self.assertGreater("2026-12-31", today)\n',
                encoding='utf-8',
            )
            bad = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    '--start-dir', str(tmp_path),
                    '--dates', '2028-02-29T10:00:00+08:00',
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('test_hardcoded_deadline', bad.stderr)

    def test_guard_catches_typescript_hardcoded_date_time_bomb_and_passes_relative_ts_test(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            good_ts = tmp_path / 'good.test.ts'
            good_ts.write_text(
                "import assert from 'node:assert/strict';\n"
                "import test from 'node:test';\n"
                "test('relative ts clock', () => {\n"
                "  const now = Date.now();\n"
                "  const iso = new Date().toISOString();\n"
                "  assert.ok(Math.abs(Date.parse(iso) - now) < 5000);\n"
                "  assert.ok(iso.startsWith('2030-06-15'));\n"
                "});\n",
                encoding='utf-8',
            )
            ok = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    '--suite', 'ts',
                    '--ts-files', str(good_ts),
                    '--dates', '2030-06-15T10:00:00+08:00',
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
            self.assertIn('Time-invariance OK [2030-06-15T10:00:00+08:00]', ok.stdout)

            bomb_ts = tmp_path / 'bomb.test.ts'
            bomb_ts.write_text(
                "import assert from 'node:assert/strict';\n"
                "import test from 'node:test';\n"
                "test('hardcoded ts expiry', () => {\n"
                "  assert.ok(Date.parse('2026-12-31T23:59:59+08:00') > Date.now());\n"
                "});\n",
                encoding='utf-8',
            )
            bad = subprocess.run(
                [
                    sys.executable, str(SCRIPT),
                    '--suite', 'ts',
                    '--ts-files', str(bomb_ts),
                    '--dates', '2028-02-29T10:00:00+08:00',
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn('hardcoded ts expiry', bad.stderr)


if __name__ == '__main__':
    unittest.main()
