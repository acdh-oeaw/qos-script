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

            for workload in workloads:
                if workload['type'] in self.skipTypes:
                    logging.debug('Skipping workload %s due to type filter', workload['name'])
                    continue
                has_ingress = any(workload['name'] in ingress.get('name', '') for ingress in ingresses)
                if not has_ingress:
                    logging.debug('Skipping workload %s because no matching ingress was found', workload['name'])
                    continue
                item = self.processWorkload(workload, project, ingresses)
                if item is not None:
                    data.append(item)

        logging.info('Rancher harvest completed with %d service workloads', len(data))
        return data

    def processWorkload(self, cfg, pcfg, ingresses=None):
        name = cfg['name']
        type = cfg['type']
        namespace = cfg.get('namespaceId', '').split(':')[-1] if cfg.get('namespaceId') else ''
        server = self.clusters[pcfg['clusterId']]

        if name and name.lower() == 'service':
            logging.info(f"Skipping workload {name} because it is a helper/service deployment")
            return None

        redmineId = self.getLabel(cfg, 'ID')
        if not redmineId and ingresses:
            for ingress in ingresses:
                if name in ingress.get('name', ''):
                    redmineId = self.getLabel(ingress, 'ID')
                    if redmineId:
                        break

        endpoint = []
        endpoint_domains = []
        for i in cfg['publicEndpoints'] if 'publicEndpoints' in cfg and cfg['publicEndpoints'] is not None else []:
            if 'addresses' not in i and 'hostname' not in i:
                continue

            hostnames = []
            if 'hostname' in i:
                hostnames = [i['hostname']]
            elif 'addresses' in i:
                hostnames = i['addresses']

            if not hostnames:
                continue

            for hostname in hostnames:
                cleaned_hostname = hostname.split(':')[0].strip().lower()
                if cleaned_hostname.startswith('le-'):
                    endpoint_domains.append(cleaned_hostname)
                    continue
                if cleaned_hostname.endswith('acdh-cluster-2.arz.oeaw.ac.at'):
                    endpoint_domains.append(cleaned_hostname)
                    continue
                if '-main' in cleaned_hostname or '-default' in cleaned_hostname:
                    endpoint_domains.append(cleaned_hostname)
                    continue
                endpoint.append(i['protocol'].lower() + '://' + cleaned_hostname)
                endpoint_domains.append(cleaned_hostname)

        endpoint = '\n'.join(sorted(set(endpoint)))

        if not endpoint:
            if endpoint_domains and all(domain.endswith('acdh-cluster-2.arz.oeaw.ac.at') for domain in endpoint_domains):
                logging.info(f"Skipping workload {name} because all ingress domains are internal cluster domains")
                return None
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
