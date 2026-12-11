import logging
import re
import requests
from urllib.parse import urljoin

from acdhQos.interface import ICluster

class Rancher(ICluster):

    apiBase = None
    project = None
    skipProjects = None
    skipClusters = None
    skipTypes = None
    session = None
    clusters = None

    def __init__(self, apiBase, token, project=None, skipProjects=None, skipClusters=None, skipTypes=None):
        if not token:
            raise ValueError('Rancher token is required')
        self.base_url = apiBase.rstrip('/')
        self.apiBase = self.base_url
        self.project = project
        self.skipProjects = skipProjects or []
        self.skipClusters = skipClusters or []
        self.skipTypes = skipTypes or []
        
        self.session = requests.Session()
        # Rancher expects API keys as a Bearer token in the Authorization header.
        # A 401/403 usually means the token is invalid, has wrong scope, or lacks permissions.
        self.session.headers.update({
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'User-Agent': 'ACDH-QoS-Rancher/1.0',
        })
        self._project_users = {}

        try:
            clusters = self._get_collection(f'{self.base_url}/clusters')
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else 'unknown'
            if status in (401, 403):
                raise Exception(
                    f'Failed to authenticate with Rancher at {self.base_url}. '
                    f'Status code: {status}. Check RANCHER_TOKEN, its scope/permissions, and the Rancher URL.'
                ) from e
            raise
        except requests.RequestException as e:
            raise Exception(f'Failed to connect to Rancher at {self.base_url}/clusters: {e}') from e

        if self.skipClusters:
            clusters = [cluster for cluster in clusters if cluster['id'] not in self.skipClusters]
        self.clusters = {x['id']: x['name'] for x in clusters}
    
    def getClusters(self):
        return self.clusters.values()

    def _get_collection(self, url):
        """Fetch every page from a Rancher collection endpoint."""
        items = []
        next_url = url
        while next_url:
            resp = self.session.get(next_url, timeout=30)
            resp.raise_for_status()
            payload = resp.json()
            items.extend(payload.get('data', []))
            next_link = payload.get('pagination', {}).get('next')
            next_url = urljoin(self.base_url + '/', next_link) if next_link else None
        return items

    def _users_for_project(self, project):
        project_id = project['id']
        if project_id in self._project_users:
            return self._project_users[project_id]

        bindings = self._get_collection(
            f'{self.base_url}/project/{project_id}/projectRoleTemplateBindings'
        )
        users_detailed = []
        users_names = []
        for user in bindings:
            user_principal_id = user.get('userPrincipalId')
            if not user_principal_id or str(user_principal_id).startswith('local://'):
                continue
            username = re.sub('.*CN=([^,]*),OU=.*', '\\1', user_principal_id.replace('\\,', ''))
            if not username:
                continue
            users_detailed.append(username + ' (' + user['userId'] + '): ' + user['roleTemplateId'])
            users_names.append(username)

        result = (
            '\n'.join(sorted(set(users_detailed))),
            ', '.join(sorted(set(users_names))),
        )
        self._project_users[project_id] = result
        return result

    def harvest(self):
        data = []
        projects = self._get_collection(f'{self.base_url}/projects')
        logging.info('Rancher discovery found %d projects', len(projects))

        for project in projects:
            if (self.project is not None and project['name'] != self.project) or project['name'] in self.skipProjects:
                logging.info('Skipping Rancher project %s due to project filters', project['name'])
                continue

            logging.info('Harvesting Rancher project %s', project['name'])
            workloads = self._get_collection(f'{self.base_url}/project/{project["id"]}/workloads')
            ingresses = self._get_collection(f'{self.base_url}/project/{project["id"]}/ingresses')
            logging.info('Project %s contains %d workloads and %d ingresses', project['name'], len(workloads), len(ingresses))
            services = None

            for workload in workloads:
                if workload['type'] in self.skipTypes:
                    logging.debug('Skipping workload %s due to type filter', workload['name'])
                    continue
                associated_ingresses = self._associated_ingresses(workload, ingresses)
                matched_services = ()
                if not associated_ingresses and ingresses and workload.get('workloadLabels'):
                    if services is None:
                        services = self._get_collection(f'{self.base_url}/project/{project["id"]}/services')
                        logging.info('Project %s contains %d services', project['name'], len(services))
                    matched_services = self._matching_service_names(workload, services)
                    associated_ingresses = self._associated_ingresses(workload, ingresses, matched_services)
                if not associated_ingresses:
                    logging.debug(
                        'Skipping workload %s because no verified ingress association was found',
                        workload['name'],
                    )
                    continue
                item = self.processWorkload(workload, project, associated_ingresses, service_names=matched_services)
                if item is not None:
                    data.append(item)

        logging.info('Rancher harvest completed with %d service workloads', len(data))
        return data

    def _namespace(self, cfg):
        namespace_id = cfg.get('namespaceId')
        if not namespace_id:
            return None
        return str(namespace_id).split(':')[-1]

    def _workload_service_refs(self, cfg):
        refs = []
        for key in ('serviceIds', 'serviceId', 'services'):
            value = cfg.get(key)
            if isinstance(value, (list, tuple, set)):
                refs.extend(value)
            elif isinstance(value, dict):
                refs.extend(value.keys())
                refs.extend(value.values())
            elif value:
                refs.append(value)
        return refs

    def _ingress_service_names(self, ingress):
        names = []
        rules = ingress.get('rules') or []
        if isinstance(rules, dict):
            rules = [rules]

        for rule in rules:
            paths = rule.get('paths') or []
            if isinstance(paths, dict):
                paths = [paths]
            for path in paths:
                backend = path.get('backend') or {}
                if not isinstance(backend, dict):
                    backend = {}
                service = path.get('serviceId') or backend.get('serviceId') or backend.get('serviceName')
                if service:
                    names.append(str(service))

        return names

    def _ref_name(self, ref):
        value = str(ref).strip().rstrip('/')
        return value.replace('/', ':').split(':')[-1]

    def _matching_service_names(self, workload, services):
        namespace = self._namespace(workload)
        labels = workload.get('workloadLabels') or {}
        names = set()
        for service in services:
            selector = service.get('selector')
            if self._namespace(service) != namespace or not isinstance(selector, dict) or not selector:
                continue
            if service.get('name') and all(labels.get(key) == value for key, value in selector.items()):
                names.add(service['name'])
        return names

    def _associated_ingresses(self, workload, ingresses, matched_services=()):
        namespace = self._namespace(workload)
        workload_id = workload.get('id')
        service_refs = self._workload_service_refs(workload)
        service_names = {self._ref_name(ref) for ref in service_refs}.union(matched_services)
        ingress_refs = {endpoint.get('ingressName') for endpoint in workload.get('publicEndpoints') or []}
        associated = []

        for ingress in ingresses:
            if namespace is None or self._namespace(ingress) != namespace:
                continue

            ingress_name = ingress.get('name')
            if ingress_name and (ingress_name in ingress_refs or f'{namespace}:{ingress_name}' in ingress_refs):
                associated.append(ingress)
                continue

            directly_related = False
            if workload_id:
                for key in ('targetWorkloadIds', 'workloadIds'):
                    ids = ingress.get(key) or []
                    if isinstance(ids, str):
                        ids = [ids]
                    if workload_id in ids:
                        directly_related = True
                        break

            backend_related = bool(
                service_names
                and {
                    self._ref_name(name)
                    for name in self._ingress_service_names(ingress)
                }.intersection(service_names)
            )
            if directly_related or backend_related:
                associated.append(ingress)

        return associated

    def _is_excluded_hostname(self, hostname):
        return (
            hostname.startswith('le-')
            or hostname.endswith('acdh-cluster-2.arz.oeaw.ac.at')
            or '-main' in hostname
            or '-default' in hostname
        )

    def _public_endpoint_urls(self, cfg):
        urls = []
        domains = []
        for endpoint in cfg.get('publicEndpoints') or []:
            protocol = endpoint.get('protocol')
            if not protocol:
                continue
            scheme = str(protocol).lower()
            if scheme not in ('http', 'https'):
                continue

            hostnames = endpoint.get('hostname')
            if hostnames:
                hostnames = [hostnames]
            else:
                hostnames = endpoint.get('addresses') or []

            for hostname in hostnames:
                cleaned_hostname = str(hostname).split(':')[0].strip().lower()
                if not cleaned_hostname:
                    continue
                if self._is_excluded_hostname(cleaned_hostname):
                    domains.append(cleaned_hostname)
                    continue
                urls.append(f'{scheme}://{cleaned_hostname}')
                domains.append(cleaned_hostname)

        return sorted(set(urls)), domains

    def _ingress_scheme(self, ingress, hostname):
        protocol = ingress.get('protocol') or ingress.get('scheme')
        if protocol:
            scheme = str(protocol).lower()
            if scheme in ('http', 'https'):
                return scheme

        for endpoint in ingress.get('publicEndpoints') or []:
            endpoint_host = endpoint.get('hostname')
            if endpoint_host and str(endpoint_host).split(':')[0].lower() == hostname:
                protocol = endpoint.get('protocol')
                if protocol:
                    scheme = str(protocol).lower()
                    if scheme in ('http', 'https'):
                        return scheme

        rules = ingress.get('rules') or []
        if isinstance(rules, dict):
            rules = [rules]
        for rule in rules:
            rule_host = rule.get('host')
            if rule_host and str(rule_host).split(':')[0].lower() == hostname:
                protocol = rule.get('protocol') or rule.get('scheme')
                if protocol:
                    scheme = str(protocol).lower()
                    if scheme in ('http', 'https'):
                        return scheme
                if isinstance(rule.get('tls'), bool):
                    return 'https' if rule['tls'] else 'http'

        tls = ingress.get('tls')
        if isinstance(tls, bool):
            return 'https' if tls else 'http'
        if isinstance(tls, list):
            for entry in tls:
                if not isinstance(entry, dict):
                    continue
                hosts = entry.get('hosts') or []
                if hostname in [str(host).lower() for host in hosts]:
                    return 'https'
            return 'http'

        return None

    def _ingress_hosts(self, ingress):
        hosts = []
        if ingress.get('host'):
            hosts.append(ingress['host'])

        for endpoint in ingress.get('publicEndpoints') or []:
            if endpoint.get('hostname'):
                hosts.append(endpoint['hostname'])
            hosts.extend(endpoint.get('addresses') or [])

        rules = ingress.get('rules') or []
        if isinstance(rules, dict):
            rules = [rules]
        for rule in rules:
            if rule.get('host'):
                hosts.append(rule['host'])

        return sorted({str(host).split(':')[0].strip().lower() for host in hosts if host})

    def _ingress_endpoint_urls(self, ingress):
        urls = []
        for hostname in self._ingress_hosts(ingress):
            if self._is_excluded_hostname(hostname):
                continue
            scheme = self._ingress_scheme(ingress, hostname)
            if scheme:
                urls.append(f'{scheme}://{hostname}')
        return urls

    def processWorkload(self, cfg, pcfg, ingresses=None, *, service_names=()):
        name = cfg['name']
        type = cfg['type']
        namespace = cfg.get('namespaceId', '').split(':')[-1] if cfg.get('namespaceId') else ''
        server = self.clusters[pcfg['clusterId']]

        if name and name.lower() == 'service':
            logging.info(f"Skipping workload {name} because it is a helper/service deployment")
            return None

        associated_ingresses = self._associated_ingresses(cfg, ingresses or [], service_names)

        redmineId = self.getLabel(cfg, 'ID')
        if not redmineId:
            for ingress in associated_ingresses:
                redmineId = self.getLabel(ingress, 'ID')
                if redmineId:
                    break

        endpoint_urls, endpoint_domains = self._public_endpoint_urls(cfg)
        if not endpoint_urls:
            ingress_urls = []
            for ingress in associated_ingresses:
                ingress_urls.extend(self._ingress_endpoint_urls(ingress))
            endpoint_urls = sorted(set(ingress_urls))

        endpoint = '\n'.join(endpoint_urls)

        if not endpoint:
            if endpoint_domains and all(domain.endswith('acdh-cluster-2.arz.oeaw.ac.at') for domain in endpoint_domains):
                logging.info(f"Skipping workload {name} because all ingress domains are internal cluster domains")
                return None
            if ingresses and not associated_ingresses:
                logging.info(
                    'Skipping workload %s because available ingress data cannot establish ownership',
                    name,
                )
            else:
                logging.info(f"Skipping workload {name} because it has no ingress/endpoint")
            return None

        techStack = '\n'.join(sorted({i['image'] for i in cfg['containers']}))

        inContainerApps = self.getAnnotation(cfg, 'InContainerApps')

        backendConnection = self.getAnnotation(cfg, 'BackendConnection')

        users, users_short = self._users_for_project(pcfg)

        return {'name': name, 'id': redmineId, 'endpoint': endpoint, 'techStack': techStack, 'inContainerApps': inContainerApps, 'backendConnection': backendConnection, 'users': users, 'users_short': users_short, 'server': server, 'project': pcfg['name'], 'type': type, 'namespace': namespace}

    def getLabel(self, cfg, name):
        if 'labels' not in cfg or name not in cfg['labels']:
            if 'workloadLabels' not in cfg or name not in cfg['workloadLabels']:
                return None
            else:
                return cfg['workloadLabels'][name]
        return cfg['labels'][name]

    def getAnnotation(self, cfg, name):
        if 'annotations' not in cfg or name not in cfg['annotations']:
            if 'workloadAnnotations' not in cfg or name not in cfg['workloadAnnotations']:
                return None
            else:
                return cfg['workloadAnnotations'][name]
        return cfg['annotations'][name]
