import asyncio
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SCRIPT_PATH = Path(__file__).resolve().parents[1] / 'scripts' / 'qos-script-update-redmine'
loader = importlib.machinery.SourceFileLoader('qos_script_update_redmine', str(SCRIPT_PATH))
spec = importlib.util.spec_from_loader(loader.name, loader)
update_script = importlib.util.module_from_spec(spec)
loader.exec_module(update_script)


class UpdateScriptTests(unittest.TestCase):
    def test_splits_and_sorts_multiple_endpoints(self):
        endpoints = update_script.split_endpoints(
            'https://b.example\nhttps://a.example\nhttps://b.example\n'
        )

        self.assertEqual(endpoints, ['https://a.example', 'https://b.example'])

    def test_anubis_workload_is_skipped_before_qos_clients_are_opened(self):
        data = [{'name': 'demo-Anubis-proxy', 'endpoint': 'https://demo.example.invalid'}]

        with patch.object(update_script, 'ResilientHttpClient') as client, self.assertLogs(update_script.logger):
            results = asyncio.run(update_script.run_qos_checks(data))

        self.assertEqual(results, [])
        client.assert_not_called()

    def make_args(self):
        return SimpleNamespace(
            readOnly=False,
            rancher=True,
            rancherUrl='https://rancher.example.invalid/v3',
            rancherToken='token',
            rancherProject=None,
            rancherSkipProjects=None,
            rancherSkipClusters=None,
            rancherSkipTypes=[],
        )

    def test_qos_logs_details_for_nonpassing_checks(self):
        data = [{'name': 'demo', 'endpoint': 'https://demo.example.invalid'}]
        checks = [
            {'check': 'Reachability', 'status': 'PASS', 'details': 'HTTP 200'},
            {'check': 'Accessibility', 'status': 'WARN', 'details': 'No accessibility statement link found'},
        ]

        with (
            patch.object(update_script, 'ResilientHttpClient'),
            patch.object(update_script, 'PlaywrightPageRenderer'),
            patch.object(update_script, 'run_all_checks', return_value=('Frontend', checks)),
            self.assertLogs(update_script.logger, level='DEBUG') as captured,
        ):
            asyncio.run(update_script.run_qos_checks(data))

        log = '\n'.join(captured.output)
        self.assertIn("Accessibility=WARN 'No accessibility statement link found'", log)
        self.assertNotIn('HTTP 200', log)

    def test_run_restores_notifications_before_single_summary(self):
        events = []

        class FakeRecord:
            def update(self, data):
                events.append('service-update')

        class FakeBackend:
            def __init__(self):
                self.suppressed = False

            def begin(self):
                self.suppressed = True
                events.append('suppress')

            def ensureNotificationsEnabled(self):
                pass

            def restoreNotifications(self):
                if self.suppressed:
                    self.suppressed = False
                    events.append('restore')

            def findRecord(self, item):
                return FakeRecord()

            def saveStructuredReport(self, report):
                events.append('summary')
                return True

        class FakeRancher:
            def __init__(self, *args):
                pass

            def harvest(self):
                return [{'id': 10, 'name': 'service', 'server': 'cluster', 'endpoint': ''}]

        old_backend = update_script.make_backend
        old_rancher = update_script.Rancher
        try:
            update_script.make_backend = lambda args: FakeBackend()
            update_script.Rancher = FakeRancher
            with self.assertLogs(update_script.logger, level='WARNING'):
                result = update_script.run(self.make_args())
        finally:
            update_script.make_backend = old_backend
            update_script.Rancher = old_rancher

        self.assertEqual(result, 0)
        self.assertEqual(events, ['suppress', 'service-update', 'restore', 'summary'])

    def test_fatal_harvest_does_not_publish_empty_success(self):
        published_reports = []

        class FakeBackend:
            def ensureNotificationsEnabled(self):
                pass

            def restoreNotifications(self):
                pass

            def saveStructuredReport(self, report):
                published_reports.append(report)
                return True

        class FailingRancher:
            def __init__(self, *args):
                pass

            def harvest(self):
                raise RuntimeError('Rancher unavailable')

        old_backend = update_script.make_backend
        old_rancher = update_script.Rancher
        try:
            update_script.make_backend = lambda args: FakeBackend()
            update_script.Rancher = FailingRancher
            with self.assertLogs(update_script.logger, level='ERROR') as captured:
                result = update_script.run(self.make_args())
        finally:
            update_script.make_backend = old_backend
            update_script.Rancher = old_rancher

        self.assertEqual(result, 1)
        self.assertEqual(len(published_reports), 1)
        self.assertIn('Fatal run error', published_reports[0]['other_errors'][0])
        self.assertTrue(any('Rancher unavailable' in message for message in captured.output))


if __name__ == '__main__':
    unittest.main()
