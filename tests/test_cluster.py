import unittest

from acdhQos.cluster import Rancher


class DummyResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class DummySession:
    def get(self, *args, **kwargs):
        return DummyResponse({'data': []})


class ProcessWorkloadTests(unittest.TestCase):
    def setUp(self):
        self.rancher = Rancher.__new__(Rancher)
        self.rancher.base_url = 'https://example.invalid'
        self.rancher.clusters = {'cluster-id': 'test-cluster'}
        self.rancher.session = DummySession()
        self.rancher._project_users = {}

    def make_cfg(
        self,
        name='demo',
        publicEndpoints=None,
        labels=None,
        namespace='demo',
        workload_id=None,
        service_ids=None,
    ):
        if publicEndpoints is None:
            publicEndpoints = [{'protocol': 'https', 'hostname': 'example.com'}]
        return {
            'name': name,
            'type': 'deployment',
            'id': workload_id or f'project:namespace:{name}',
            'namespaceId': f'namespace:{namespace}',
            'containers': [{'image': 'nginx:latest'}],
            'publicEndpoints': publicEndpoints,
            'serviceIds': service_ids or [],
            'labels': labels or {},
            'workloadLabels': {},
            'annotations': {},
            'workloadAnnotations': {},
        }

    def test_skips_service_deployments(self):
        cfg = self.make_cfg(name='Service')

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNone(result)

    def test_skips_deployments_without_endpoint(self):
        cfg = self.make_cfg(name='demo', publicEndpoints=[])

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNone(result)

    def test_returns_payload_for_trackable_deployment(self):
        cfg = self.make_cfg(name='demo', publicEndpoints=[{'protocol': 'https', 'hostname': 'example.com'}])

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNotNone(result)
        self.assertEqual(result['name'], 'demo')
        self.assertEqual(result['endpoint'], 'https://example.com')

    def test_skips_deployments_when_all_domains_are_internal_cluster_domains(self):
        cfg = self.make_cfg(
            name='demo',
            publicEndpoints=[{'protocol': 'https', 'hostname': 'demo.acdh-cluster-2.arz.oeaw.ac.at'}],
        )

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNone(result)

    def test_keeps_development_domains_containing_acdh_dev(self):
        cfg = self.make_cfg(
            name='demo',
            publicEndpoints=[{'protocol': 'https', 'hostname': 'demo.acdh-dev.oeaw.ac.at'}],
        )

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNotNone(result)
        self.assertEqual(result['endpoint'], 'https://demo.acdh-dev.oeaw.ac.at')

    def test_keeps_development_domains_containing_acdh_ch_dev(self):
        cfg = self.make_cfg(
            name='demo',
            publicEndpoints=[{'protocol': 'https', 'hostname': 'demo.acdh-ch-dev.oeaw.ac.at'}],
        )

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNotNone(result)
        self.assertEqual(result['endpoint'], 'https://demo.acdh-ch-dev.oeaw.ac.at')

    def test_keeps_deployment_and_collects_all_domains_when_mixed(self):
        cfg = self.make_cfg(
            name='demo',
            publicEndpoints=[
                {'protocol': 'https', 'hostname': 'example.org'},
                {'protocol': 'https', 'hostname': 'demo.acdh-dev.oeaw.ac.at'},
            ],
        )

        result = self.rancher.processWorkload(cfg, {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'})

        self.assertIsNotNone(result)
        self.assertEqual(
            set(result['endpoint'].split('\n')),
            {'https://example.org', 'https://demo.acdh-dev.oeaw.ac.at'},
        )

    def test_derives_ingress_host_when_public_endpoint_is_missing(self):
        cfg = self.make_cfg(
            name='actual-workload',
            publicEndpoints=[],
            service_ids=['project:namespace:service:backend-service'],
        )
        ingress = {
            'name': 'front-ingress',
            'namespaceId': 'namespace:demo',
            'rules': [
                {
                    'host': 'app.example.org',
                    'paths': [
                        {'backend': {'serviceName': 'backend-service'}},
                    ],
                },
            ],
            'tls': True,
        }

        result = self.rancher.processWorkload(
            cfg,
            {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'},
            [ingress],
        )

        self.assertIsNotNone(result)
        self.assertEqual(result['endpoint'], 'https://app.example.org')

    def test_derives_ingress_host_when_public_endpoints_are_unusable(self):
        cfg = self.make_cfg(
            name='actual-workload',
            publicEndpoints=[
                {
                    'protocol': 'https',
                    'hostname': 'demo.acdh-cluster-2.arz.oeaw.ac.at',
                },
            ],
            service_ids=['project:namespace:service:backend-service'],
        )
        ingress = {
            'name': 'front-ingress',
            'namespaceId': 'namespace:demo',
            'rules': [
                {
                    'host': 'app.example.org',
                    'paths': [
                        {'backend': {'serviceName': 'backend-service'}},
                    ],
                },
            ],
            'tls': True,
        }

        result = self.rancher.processWorkload(
            cfg,
            {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'},
            [ingress],
        )

        self.assertIsNotNone(result)
        self.assertEqual(result['endpoint'], 'https://app.example.org')

    def test_internal_only_ingress_remains_excluded(self):
        cfg = self.make_cfg(
            name='actual-workload',
            publicEndpoints=[],
            service_ids=['project:namespace:service:backend-service'],
        )
        ingress = {
            'name': 'front-ingress',
            'namespaceId': 'namespace:demo',
            'rules': [
                {
                    'host': 'demo.acdh-cluster-2.arz.oeaw.ac.at',
                    'paths': [
                        {'backend': {'serviceName': 'backend-service'}},
                    ],
                },
            ],
            'tls': True,
        }

        result = self.rancher.processWorkload(
            cfg,
            {'id': 'proj-1', 'name': 'Project', 'clusterId': 'cluster-id'},
            [ingress],
        )

        self.assertIsNone(result)


class HarvestTests(unittest.TestCase):
    def setUp(self):
        self.rancher = Rancher.__new__(Rancher)
        self.rancher.base_url = 'https://example.invalid'
        self.rancher.clusters = {'cluster-id': 'test-cluster'}
        self.rancher.session = DummySession()
        self.rancher._project_users = {}
        self.rancher.project = None
        self.rancher.skipProjects = []
        self.rancher.skipClusters = []
        self.rancher.skipTypes = []

    def make_workload(self, name, namespace, workload_id, service_id):
        return {
            'name': name,
            'id': workload_id,
            'type': 'deployment',
            'namespaceId': f'namespace:{namespace}',
            'containers': [{'image': 'nginx:latest'}],
            'publicEndpoints': [],
            'serviceIds': [service_id],
            'labels': {},
            'workloadLabels': {},
            'annotations': {},
            'workloadAnnotations': {},
        }

    def make_ingress(self, name, namespace, service_name, host, redmine_id=None):
        labels = {'ID': redmine_id} if redmine_id else {}
        return {
            'name': name,
            'namespaceId': f'namespace:{namespace}',
            'labels': labels,
            'rules': [
                {
                    'host': host,
                    'paths': [
                        {'backend': {'serviceName': service_name}},
                    ],
                },
            ],
            'tls': True,
        }

    def configure_collections(self, workloads, ingresses, services=()):
        collections = {
            'https://example.invalid/projects': [
                {
                    'id': 'proj-1',
                    'name': 'Project',
                    'clusterId': 'cluster-id',
                },
            ],
            'https://example.invalid/project/proj-1/workloads': workloads,
            'https://example.invalid/project/proj-1/ingresses': ingresses,
            'https://example.invalid/project/proj-1/services': services,
            'https://example.invalid/project/proj-1/projectRoleTemplateBindings': [],
        }
        self.rancher._get_collection = lambda url: collections[url]

    def test_harvest_matches_different_ingress_service_and_workload_names(self):
        workloads = [
            self.make_workload(
                'actual-workload',
                'demo',
                'project:namespace:deployment:actual-workload',
                'project:namespace:service:backend-service',
            ),
        ]
        ingresses = [
            self.make_ingress(
                'front-ingress',
                'demo',
                'backend-service',
                'app.example.org',
                redmine_id='18419',
            ),
        ]
        self.configure_collections(workloads, ingresses)

        result = self.rancher.harvest()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['name'], 'actual-workload')
        self.assertEqual(result[0]['endpoint'], 'https://app.example.org')
        self.assertEqual(result[0]['id'], '18419')

    def test_harvest_matches_rancher_ingress_through_service_selector(self):
        frontend = self.make_workload('frontend', 'demo', 'deployment:demo:frontend', None)
        backend = self.make_workload('backend', 'demo', 'deployment:demo:backend', None)
        frontend.pop('serviceIds')
        backend.pop('serviceIds')
        frontend['workloadLabels'] = {'app': 'demo', 'component': 'frontend'}
        backend['workloadLabels'] = {'app': 'demo', 'component': 'backend'}
        ingress = self.make_ingress('public', 'demo', 'web', 'app.example.org', redmine_id='18419')
        ingress['rules'][0]['paths'] = [{'serviceId': 'demo:web'}]
        services = [
            {'name': 'web', 'namespaceId': 'demo', 'selector': {'app': 'demo', 'component': 'frontend'}},
            {'name': 'web', 'namespaceId': 'other', 'selector': {'app': 'demo', 'component': 'backend'}},
        ]
        self.configure_collections([frontend, backend], [ingress], services)

        result = self.rancher.harvest()

        self.assertEqual([(item['name'], item['id'], item['endpoint']) for item in result], [
            ('frontend', '18419', 'https://app.example.org'),
        ])

    def test_harvest_uses_ingress_reference_from_workload_public_endpoint(self):
        workload = self.make_workload('frontend', 'demo', 'deployment:demo:frontend', None)
        workload.pop('serviceIds')
        workload['publicEndpoints'] = [{
            'ingressName': 'demo:public-ingress',
            'hostname': 'app.example.org',
            'protocol': 'HTTPS',
        }]
        other_ingress = self.make_ingress(
            'public-ingress', 'other', 'backend', 'other.example.org', redmine_id='12345',
        )
        ingress = self.make_ingress(
            'public-ingress', 'demo', 'backend', 'app.example.org', redmine_id='18419',
        )
        self.configure_collections([workload], [other_ingress, ingress])

        result = self.rancher.harvest()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['id'], '18419')
        self.assertEqual(result[0]['endpoint'], 'https://app.example.org')

        workload['publicEndpoints'][0]['ingressName'] = 'other:public-ingress'
        self.assertEqual(self.rancher.harvest(), [])

    def test_harvest_keeps_same_name_workloads_in_separate_namespaces(self):
        workloads = [
            self.make_workload(
                'demo',
                'alpha',
                'project:namespace:deployment:demo-alpha',
                'project:namespace:service:alpha-service',
            ),
            self.make_workload(
                'demo',
                'beta',
                'project:namespace:deployment:demo-beta',
                'project:namespace:service:beta-service',
            ),
        ]
        ingresses = [
            self.make_ingress(
                'alpha-ingress',
                'alpha',
                'alpha-service',
                'alpha.example.org',
            ),
        ]
        self.configure_collections(workloads, ingresses)

        result = self.rancher.harvest()

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['namespace'], 'alpha')
        self.assertEqual(result[0]['endpoint'], 'https://alpha.example.org')


if __name__ == '__main__':
    unittest.main()
