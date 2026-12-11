import unittest

from acdhQos.backend import Redmine


class DummyResponse:
    def __init__(self, status_code=200, text=''):
        self.status_code = status_code
        self.text = text
        self.headers = {}


class DummySession:
    def __init__(self):
        self.calls = []

    def put(self, url, json=None, **kwargs):
        self.calls.append((url, json))
        return DummyResponse()


class FailingSession:
    def put(self, url, json=None, **kwargs):
        raise RuntimeError('connection lost')


class SaveStructuredReportTests(unittest.TestCase):
    def setUp(self):
        self.redmine = Redmine.__new__(Redmine)
        self.redmine.baseUrl = 'https://redmine.example.invalid'
        self.redmine.logIssueId = 42
        self.redmine.session = DummySession()
        self.redmine._min_interval = 0
        self.redmine._last_request_time = 0
        self.redmine.maxDescriptionBytes = 60000
        self.redmine._timeout = 1
        self.redmine._max_retries = 0
        self.redmine._notifications_disabled = False

    def test_formats_redmine_ids_as_textile_links(self):
        report = {
            'duplicates': [
                {
                    'redmine_id': '123',
                    'project': 'Project',
                    'users_short': 'User',
                    'namespace_1': 'ns',
                    'name_1': 'app-one',
                    'name_2': 'app-two',
                }
            ],
            'qos': [
                {
                    'redmine_id': '456',
                    'name': 'demo-service',
                    'endpoint': 'https://demo.example.invalid',
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'FAIL', 'details': 'down'},
                    ],
                }
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertIn('#123', description)
        self.assertIn('#456', description)

    def test_omits_duplicate_rows_with_acdh_dev_domains(self):
        report = {
            'duplicates': [
                {
                    'redmine_id': '123',
                    'project': 'Project',
                    'users_short': 'User',
                    'namespace_1': 'ns',
                    'name_1': 'app-one',
                    'name_2': 'app-two',
                    'endpoint': 'https://demo.acdh-dev.oeaw.ac.at',
                },
                {
                    'redmine_id': '456',
                    'project': 'Project',
                    'users_short': 'User',
                    'namespace_1': 'ns',
                    'name_1': 'app-three',
                    'name_2': 'app-four',
                    'endpoint': 'https://demo.example.invalid',
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertNotIn('app-one', description)
        self.assertIn('app-three', description)

    def test_backends_use_placeholders_for_unrun_checks(self):
        report = {
            'qos': [
                {
                    'redmine_id': '789',
                    'name': 'demo-storage',
                    'endpoint': 'https://backend.example.invalid',
                    'service_type': 'Backend',
                    'checks': [
                        {'check': 'Reachability', 'status': 'FAIL', 'details': 'HTTP 503'},
                    ],
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertIn('|#789|demo-storage|backend.example.invalid|Backend|✗ HTTP 503|-|-|-|-|', description)

    def test_keeps_missing_redmine_ids_even_for_acdh_dev_domains(self):
        report = {
            'missing_id': [
                {
                    'project': 'Project',
                    'users_short': 'User',
                    'namespace': 'ns',
                    'name': 'demo-service',
                    'endpoint': 'https://demo.acdh-dev.oeaw.ac.at',
                }
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertIn('demo-service', description)
        self.assertIn('Missing Redmine ID', description)

    def test_omits_missing_id_rows_for_review_deployments(self):
        report = {'missing_id': [
            {'name': 'demo-Review-42', 'endpoint': 'https://live.example.invalid'},
            {'name': 'demo-production', 'endpoint': 'https://review.example.invalid'},
        ]}

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        self.assertNotIn('demo-Review-42', description)
        self.assertIn('demo-production', description)

    def test_omits_duplicate_rows_with_dev_in_either_deployment_name(self):
        report = {'duplicates': [
            {'redmine_id': '121', 'name_1': 'first-DEV-api', 'name_2': 'cluster@second-prod'},
            {'redmine_id': '122', 'name_1': 'first-prod', 'name_2': 'cluster@second-dev'},
            {'redmine_id': '123', 'name_1': 'first-prod', 'name_2': 'cluster-dev@second-prod'},
        ]}

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        self.assertIn('h2. Duplicated Redmine ID', description)
        self.assertNotIn('#121', description)
        self.assertNotIn('#122', description)
        self.assertIn('#123', description)

    def test_omits_qos_rows_for_review_like_domains(self):
        report = {
            'qos': [
                {
                    'redmine_id': '791',
                    'name': 'review-service',
                    'endpoint': 'https://review.example.invalid',
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'FAIL', 'details': 'down'},
                    ],
                },
                {
                    'redmine_id': '792',
                    'name': 'live-service',
                    'endpoint': 'https://live.example.invalid',
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'FAIL', 'details': 'down'},
                    ],
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertNotIn('review-service', description)
        self.assertIn('live-service', description)

    def test_omits_qos_rows_by_service_name(self):
        excluded = ('archive-rest-in-peace', 'scheduled-Jobs-worker', 'project-API-v2', 'project-backend', 'baserow-minio')
        names = (*excluded, 'live-service', 'apis-core')
        report = {'qos': [
            {
                'name': name,
                'endpoint': 'https://live.example.invalid/jobs',
                'checks': [{'check': 'Reachability', 'status': 'FAIL'}],
            }
            for name in names
        ]}

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        for name in excluded:
            self.assertNotIn(f'|{name}|', description)
        self.assertIn('|live-service|', description)
        self.assertIn('|apis-core|', description)

    def test_omits_qos_rows_by_hostname(self):
        endpoints = {
            'development-service': 'https://demo.acdh-dev.oeaw.ac.at',
            'development-root': 'https://acdh-dev.oeaw.ac.at',
            'search-service': 'https://corpus-NosKe.example.invalid',
            'personal-service': 'https://hpirker-test.example.invalid',
            'live-service': 'https://live.example.invalid/noske/hpirker/acdh-dev.oeaw.ac.at',
            'other-development-service': 'https://demo.acdh-ch-dev.oeaw.ac.at',
            'singular-host-service': 'https://legion-API.example.invalid',
            'plural-host-service': 'https://apis.example.invalid',
        }
        report = {
            'qos': [
                {
                    'redmine_id': '795',
                    'name': name,
                    'endpoint': endpoint,
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'PASS', 'details': 'HTTP 200'},
                        {'check': 'ACDH Logo', 'status': 'FAIL', 'details': 'missing'},
                    ],
                }
                for name, endpoint in endpoints.items()
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertNotIn('|development-service|', description)
        self.assertNotIn('|development-root|', description)
        self.assertNotIn('|search-service|', description)
        self.assertNotIn('|personal-service|', description)
        self.assertNotIn('|singular-host-service|', description)
        self.assertIn('|live-service|live.example.invalid|', description)
        self.assertIn('|other-development-service|demo.acdh-ch-dev.oeaw.ac.at|', description)
        self.assertIn('|plural-host-service|apis.example.invalid|', description)

    def test_keeps_accessibility_status_in_last_textile_cell_and_details_below(self):
        report = {'qos': [{
            'redmine_id': '796',
            'name': 'accessible-test',
            'endpoint': 'https://live.example.invalid',
            'service_type': 'Frontend',
            'checks': [
                {'check': 'Reachability', 'status': 'PASS'},
                {'check': 'Imprint Page', 'status': 'WARN', 'details': 'Long imprint label ' * 10},
                {'check': 'Accessibility', 'status': 'FAIL', 'details': 'Missing <html> | No <h1>\nMissing <title>'},
            ],
        }]}

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        header, row = [line for line in description.splitlines() if line.startswith('|')]
        self.assertTrue(header.endswith('|_. Accessibility|'))
        self.assertEqual(len(header.strip('|').split('|')), 9)
        cells = row.strip('|').split('|')
        self.assertEqual(len(cells), 9)
        self.assertEqual(cells[-2:], ['⚠', '✗'])
        self.assertNotIn('Long imprint label', row)
        self.assertIn('table{width:100%}.\n' + header, description)
        table, details = description.split('h3. QoS Check Details')
        self.assertIn(row, table)
        self.assertIn('Imprint Page ⚠ Long imprint label', details)
        self.assertIn('Accessibility ✗ Missing &lt;html&gt; / No &lt;h1&gt; Missing &lt;title&gt;', details)

    def test_omits_passing_services_and_marks_passed_checks(self):
        report = {
            'qos': [
                {
                    'redmine_id': '789',
                    'name': 'fully-passing',
                    'endpoint': 'https://passing.example.invalid',
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'PASS', 'details': ''},
                        {'check': 'ACDH Logo', 'status': 'PASS', 'details': ''},
                        {'check': 'Helpdesk Email', 'status': 'PASS', 'details': ''},
                        {'check': 'Imprint Page', 'status': 'PASS', 'details': ''},
                        {'check': 'Accessibility', 'status': 'PASS', 'details': ''},
                    ],
                },
                {
                    'redmine_id': '790',
                    'name': 'mixed-results',
                    'endpoint': 'https://mixed.example.invalid',
                    'service_type': 'Service',
                    'checks': [
                        {'check': 'Reachability', 'status': 'PASS', 'details': ''},
                        {'check': 'ACDH Logo', 'status': 'FAIL', 'details': 'missing'},
                        {'check': 'Helpdesk Email', 'status': 'PASS', 'details': ''},
                        {'check': 'Imprint Page', 'status': 'PASS', 'details': ''},
                        {'check': 'Accessibility', 'status': 'PASS', 'details': ''},
                    ],
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertNotIn('fully-passing', description)
        self.assertIn('mixed-results', description)
        self.assertIn('✓', description)
        self.assertIn('✗ missing', description)

    def test_reports_browser_rendering_errors(self):
        report = {
            'qos': [
                {
                    'redmine_id': '793',
                    'name': 'render-error',
                    'endpoint': 'https://render-error.example.invalid',
                    'service_type': 'Frontend',
                    'checks': [
                        {'check': 'Reachability', 'status': 'PASS', 'details': 'HTTP 200'},
                        {
                            'check': 'ACDH Logo',
                            'status': 'ERROR',
                            'details': 'Browser rendering failed: timeout',
                        },
                    ],
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertIn('render-error', description)
        self.assertIn('⚙ Browser rendering failed: timeout', description)

    def test_displays_bot_protection_in_every_qos_cell(self):
        bot_check = {
            'status': 'SKIP',
            'details': 'Blocked by bot protection (Anubis)',
            'bot_protection': 'Anubis',
        }
        report = {
            'qos': [
                {
                    'redmine_id': '794',
                    'name': 'protected-service',
                    'endpoint': 'https://protected.example.invalid',
                    'service_type': 'Frontend',
                    'checks': [
                        {'check': check_name, **bot_check}
                        for check_name in (
                            'Reachability',
                            'ACDH Logo',
                            'Helpdesk Email',
                            'Imprint Page',
                            'Accessibility',
                        )
                    ],
                },
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']

        self.assertIn('protected-service', description)
        self.assertIn('|Skip|Skip|Skip|Skip|Skip|', description)
        self.assertEqual(description.count('Bot Protection (Anubis)'), 1)
        self.assertNotIn('🛡', description)

    def test_replaces_four_byte_unicode_in_report_data(self):
        report = {
            'missing_id': [
                {
                    'project': 'Project',
                    'users_short': 'User',
                    'namespace': 'ns',
                    'name': 'emoji-🚀-service',
                    'endpoint': 'https://example.invalid',
                }
            ],
        }

        self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        self.assertIn('emoji-?-service', description)
        self.assertTrue(all(ord(char) <= 0xFFFF for char in description))

    def test_request_failure_does_not_escape_report_saving(self):
        self.redmine.session = FailingSession()

        with self.assertLogs(level='ERROR'):
            self.redmine.saveStructuredReport({})

    def test_truncates_large_report_below_redmine_text_limit(self):
        self.redmine.maxDescriptionBytes = 500
        report = {
            'missing_id': [
                {
                    'project': 'Large Project',
                    'users_short': 'User',
                    'namespace': 'namespace',
                    'name': f'service-{index}-' + ('x' * 100),
                    'endpoint': 'https://example.invalid',
                }
                for index in range(20)
            ],
        }

        with self.assertLogs(level='WARNING'):
            self.redmine.saveStructuredReport(report)

        description = self.redmine.session.calls[0][1]['issue']['description']
        self.assertLessEqual(len(description.encode('utf-8')), 500)
        self.assertIn('Report truncated', description)
        content = description.split('\n\n_Report truncated', 1)[0]
        self.assertTrue(content.splitlines()[-1].endswith('|'))

    def test_summary_update_is_not_retried_to_avoid_duplicate_email(self):
        calls = []

        def fake_send(method, url, retry=True, **kwargs):
            calls.append((method, retry))
            return DummyResponse(status_code=204)

        self.redmine._send = fake_send

        self.assertTrue(self.redmine.saveStructuredReport({}))
        self.assertEqual(calls, [('put', False)])

    def test_notifications_are_restored_before_summary_update(self):
        events = []
        self.redmine.setupNotifications = lambda enabled: events.append(enabled)
        self.redmine.saveStructuredReport = lambda report: events.append('summary') or True

        self.redmine.begin()
        self.redmine.end('', [], report={'qos': []})

        self.assertEqual(events, [False, True, 'summary'])


if __name__ == '__main__':
    unittest.main()
