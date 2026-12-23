import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import audit_job_links as checker
from job_links import apply_checks, destination


class JobLinkTests(unittest.TestCase):
    def test_repairs_only_the_web_address_and_keeps_spa_routes(self):
        self.assertEqual(destination('https://zhaopin.sinotruk.com:8009（电脑端'), 'https://zhaopin.sinotruk.com:8009')
        self.assertEqual(destination('https://job.sinopec.com进行报名'), 'https://job.sinopec.com')
        self.assertIsNone(destination('https://***.***/'))
        self.assertIsNone(destination('邮箱投递：hr@example.org'))
        portal = 'https://example.org/校招?next=abc#/jobs/济南'
        self.assertEqual(destination(portal), portal)

    def test_no_false_withdrawal_and_repeated_failures_recover(self):
        self.assertEqual(checker.classify(200, '<body><script src="app.js"></script></body>'), 'unknown')
        self.assertEqual(checker.classify(200, '<body> </body>'), 'blank')
        self.assertEqual(checker.classify(200, '<h2>Unexpected Application Error!</h2><p>404 Not Found</p>'), 'missing')
        template = '<p class="ggName"></p><table id="zpxxtab"><td id="tdnr"> </td></table>'
        self.assertEqual(checker.classify(200, template + '页面导航' * 12), 'blank')
        self.assertEqual(checker.classify(403, 'Forbidden'), 'unknown')
        now = dt.datetime.now(checker.TZ)
        rows = [dict(id='a', source_id='demo', source_url='https://example.org/apply')]
        with patch.object(checker, 'probe', side_effect=['missing', 'missing', 'ok']) as probe:
            cache = {}
            for hours, expected in [(0,'suspect'), (1,'suspect'), (7,'broken'), (32,'ok')]:
                stamp = now + dt.timedelta(hours=hours)
                cache, _, _ = checker.audit(rows, cache, stamp, 10)
                apply_checks(rows, cache, stamp)
                self.assertEqual(rows[0]['link_check']['status'], expected)
            self.assertEqual(probe.call_count, 3)
        rows[0]['source_url'] += '/new'
        apply_checks(rows, cache, stamp)
        self.assertNotIn('link_check', rows[0])
