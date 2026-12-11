import datetime
import json
import logging
import re
import time
import urllib
from html import escape
import requests
from requests.exceptions import RequestException

from acdhQos.interface import IBackend, IRecord


class RecordNotFound(Exception):
    pass

class RecordCreationFailed(Exception):
    data = None
    response = None
    
    def __init__(self, data, response):
        self.data = data
        self.response = response

class RecordDuplicated(Exception):
    id = None
    newData = None
    oldData = None

    def __init__(self, id, newData, oldData):
        self.id = id
        self.newData = newData
        self.oldData = oldData

class RecordError(Exception):
    pass

class Redmine(IBackend):
    maxDescriptionBytes = 60000
    customFields = None
    envTypes = None
    logIssueId = None
    defaultTrackerId = None
    defaultProjectId = None
    defaultStatus = None
    defaultPrority = None
    inContainerAppCategory = None
    baseUrl = None
    session = None
    api_key = None

    def __init__(self, baseUrl, auth=None, api_key=None, logIssueId=None, defTrackerId=7, defProjectId=164, defStatus=1, defPrority=2, inContainerAppCategory=52, request_interval=1.0, timeout=30, max_retries=3, max_description_bytes=60000):
        # Normalize base URL by stripping trailing slash
        self.baseUrl = baseUrl.rstrip('/')
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "ACDH-QoS-Redmine/1.0"})
        
        # Authentication priority: API key takes precedence over Basic Auth
        self.username = None
        self.password = None
        if auth is not None:
            self.username, self.password = auth

        if api_key:
            self.session.headers.update({"X-Redmine-API-Key": api_key})
            self.session.auth = None
        else:
            self.session.auth = auth

        self.logIssueId = logIssueId
        self.defaultTrackerId = defTrackerId
        self.defaultProjectId = defProjectId
        self.defaultStatus = defStatus
        self.defaultPrority = defPrority
        self.inContainerAppCategory = inContainerAppCategory
        self._min_interval = request_interval
        self._last_request_time = 0.0
        self._timeout = timeout
        self._max_retries = max_retries
        self.maxDescriptionBytes = max_description_bytes
        self._notifications_disabled = False

        # custom fields
        self.customFields = {}
        resp = self._send('get', self.baseUrl + '/custom_fields.json')
        if resp is None or resp.status_code != 200:
            auth_method = 'API key' if api_key else 'Basic Auth'
            raise RecordError(f'Failed to load Redmine custom fields (using {auth_method})')
        data = resp.json()
        for i in data['custom_fields']:
            self.customFields[i['name']] = i

        # environment types
        self.envTypes = {}
        offset = 0
        while True:
            resp = self._send(
                'get',
                self.baseUrl + '/issues.json',
                params={
                    'cf_' + str(self.customFields['tags']['id']): 'environment type',
                    'status_id': '*',
                    'limit': 100,
                    'offset': offset,
                },
            )
            if resp is None or resp.status_code != 200:
                raise RecordError('Failed to load Redmine environment types')
            data = resp.json()
            issues = data.get('issues', [])
            for issue in issues:
                self.envTypes[issue['subject'].lower().split(' ')[0]] = issue['id']
            offset += len(issues)
            if not issues or offset >= data.get('total_count', offset):
                break

    def _throttle(self):
        now = time.monotonic()
        elapsed = now - self._last_request_time
        if elapsed < self._min_interval:
            time.sleep(self._min_interval - elapsed)
        self._last_request_time = time.monotonic()

    def _send(self, method, url, retry=True, **kwargs):
        kwargs.setdefault('timeout', self._timeout)
        retryable_method = retry and method.lower() in ('get', 'put')
        for attempt in range(self._max_retries + 1):
            self._throttle()
            try:
                resp = getattr(self.session, method)(url, **kwargs)
            except RequestException as e:
                logging.warning('[Redmine] %s %s failed (attempt %d/%d): %s', method.upper(), url, attempt + 1, self._max_retries + 1, e)
                if retryable_method and attempt < self._max_retries:
                    time.sleep(min(2 ** attempt, 30))
                    continue
                return None
            except Exception as e:
                logging.error('[Redmine] unexpected error for %s %s: %s', method.upper(), url, e)
                return None

            if resp.status_code == 429 or resp.status_code >= 500:
                logging.warning('[Redmine] %s %s returned %s (attempt %d/%d)', method.upper(), url, resp.status_code, attempt + 1, self._max_retries + 1)
                if retryable_method and attempt < self._max_retries:
                    try:
                        wait = int(resp.headers.get('Retry-After', 2 ** attempt))
                    except (AttributeError, TypeError, ValueError):
                        wait = 2 ** attempt
                    time.sleep(max(0, min(wait, 30)))
                    continue
            return resp
        return None

    def begin(self):
        logging.info('Disabling Redmine issue-update emails for service synchronization')
        try:
            self.setupNotifications(False)
        except Exception:
            logging.exception('Unable to confirm Redmine notification suppression; restoring notifications defensively')
            self.setupNotifications(True)
            raise
        self._notifications_disabled = True

    def ensureNotificationsEnabled(self):
        logging.info('Confirming Redmine issue-update email notifications are enabled')
        self.setupNotifications(True)
        self._notifications_disabled = False
        
    def end(self, log, procServers, report=None):
        self.restoreNotifications()
        if self.logIssueId is not None:
            if report:
                self.saveStructuredReport(report)
            else:
                self.saveLog(log, procServers)

    def restoreNotifications(self):
        if not self._notifications_disabled:
            return
        logging.info('Re-enabling Redmine issue-update emails before publishing the QoS summary')
        self.setupNotifications(True)
        self._notifications_disabled = False

    def _sanitize_cell(self, value):
        """Remove characters that break Textile table formatting."""
        if not isinstance(value, str):
            value = str(value)
        value = self._redmine_safe_text(value)
        value = value.replace("|", "/")
        value = value.replace("\n", " ")
        value = value.replace("\r", "")
        value = value.strip()
        if len(value) > 200:
            value = value[:200] + "..."
        return value

    def _redmine_safe_text(self, value):
        """Return text compatible with Redmine databases using 3-byte UTF-8."""
        # Some Redmine installations still use MySQL's 3-byte ``utf8``
        # encoding.  Keep report data within the BMP so a service name or
        # check result containing an emoji cannot make the issue update fail
        # with a generic HTTP 500 response.
        return ''.join(char if ord(char) <= 0xFFFF else '?' for char in value)

    def _limit_description_size(self, description):
        """Keep issue descriptions below Redmine/MySQL TEXT size limits."""
        encoded = description.encode('utf-8')
        if len(encoded) <= self.maxDescriptionBytes:
            return description

        suffix = '\n\n_Report truncated because it exceeded the Redmine description size limit._'
        available = self.maxDescriptionBytes - len(suffix.encode('utf-8'))
        truncated = encoded[:available].decode('utf-8', errors='ignore')

        # Avoid ending halfway through a Textile table row.
        last_newline = truncated.rfind('\n')
        if last_newline >= 0:
            truncated = truncated[:last_newline]

        logging.warning(
            'Redmine log issue description is %d bytes; truncating it to at most %d bytes',
            len(encoded),
            self.maxDescriptionBytes,
        )
        return truncated + suffix

    def _format_redmine_id(self, redmine_id):
        """Render a Redmine issue reference as plain text for Redmine auto-linking."""
        if redmine_id in (None, ''):
            return ''
        return f'#{str(redmine_id)}'

    def _is_dev_domain(self, value):
        """Return True for development-like hostnames excluded from duplicate report rows."""
        if not value:
            return False
        if isinstance(value, str):
            text = value.lower()
        else:
            text = str(value).lower()

        excluded_markers = (
            'acdh-dev.',
            'acdh-ch-dev.',
            '-dev',
            'develop',
            'development',
            'review',
            'test',
            'master',
            'main',
        )
        return any(marker in text for marker in excluded_markers)

    def _extract_field(self, text, field_name):
        """Extract a field value from formatted text like '* Name: value'."""
        match = re.search(rf'\*?{field_name}:\*?\s*(\S+)', text)
        return match.group(1) if match else None

    def saveLog(self, log, procServers):
        """Save structured QoS report to Redmine log issue."""
        if self.logIssueId is None:
            return
        
        log = self.parseLog(log)
        
        # Categorize log entries by type
        missing_id = []      # services without Redmine ID
        duplicates = []      # duplicate Redmine IDs
        qos_results = []     # QoS check results
        other_errors = []    # uncategorized errors
        
        for entry in log:
            if len(entry) < 3:
                continue
            message = entry[2] if len(entry) > 2 else ''
            
            if 'not found' in message.lower() and 'backend record' in message.lower():
                missing_id.append(entry)
            elif 'duplication' in message.lower():
                duplicates.append(entry)
            elif any(check in message for check in ['ACDH Logo', 'Helpdesk', 'Imprint', 'Reachability', 'Accessibility']):
                qos_results.append(entry)
            else:
                other_errors.append(entry)
        
        desc = ''
        
        # Section 1: Missing Redmine ID
        if missing_id:
            desc += 'h2. Missing Redmine ID\n\n'
            desc += '|Severity|Namespace|Deployment|Message|\n'
            for entry in missing_id:
                msg = self._sanitize_cell(entry[2]) if len(entry) > 2 else ''
                # Extract namespace and deployment from message
                namespace = self._extract_field(msg, 'Namespace') or ''
                deployment = self._extract_field(msg, 'Name') or msg[:100]
                desc += '|' + '|'.join([
                    self._sanitize_cell(entry[0]),
                    namespace,
                    deployment,
                    msg[:150]
                ]) + '|\n'
        
        # Section 2: Duplicates
        if duplicates:
            desc += '\nh2. Duplicate Redmine ID\n\n'
            desc += '|Redmine #|Details|\n'
            for entry in duplicates:
                msg = self._sanitize_cell(entry[2]) if len(entry) > 2 else ''
                # Extract Redmine issue number from message
                match = re.search(r'record (\d+)', msg)
                issue_num = match.group(1) if match else '?'
                desc += '|' + self._format_redmine_id(issue_num) + '|' + msg[:200] + '|\n'
        
        # Section 3: QoS Checks
        if qos_results:
            desc += '\nh2. QoS Checks\n\n'
            desc += '|Service|Check|Status|Details|\n'
            for entry in qos_results:
                msg = self._sanitize_cell(entry[2]) if len(entry) > 2 else ''
                # Parse "app_name - Check: details"
                parts = msg.split(' - ', 1)
                service = parts[0] if len(parts) > 1 else ''
                check_info = parts[1] if len(parts) > 1 else msg
                check_parts = check_info.split(': ', 1)
                check_name = check_parts[0] if len(check_parts) > 0 else ''
                details = check_parts[1] if len(check_parts) > 1 else ''
                desc += '|' + '|'.join([
                    service[:50],
                    check_name[:50],
                    self._sanitize_cell(entry[0]),
                    details[:150]
                ]) + '|\n'
        
        # Section 4: Other errors
        if other_errors:
            desc += '\nh2. Other Issues\n\n'
            desc += '|Severity|Message|\n'
            for entry in other_errors:
                msg = self._sanitize_cell(entry[2]) if len(entry) > 2 else ''
                desc += '|' + self._sanitize_cell(entry[0]) + '|' + msg[:200] + '|\n'
        
        if not desc:
            desc = 'No issues found.'
        
        desc = self._limit_description_size(self._redmine_safe_text(str(desc)))
        data = {'issue': {
            'description': desc,
            'due_date': str(datetime.date.today())
        }}
        url = '%s/issues/%s.json' % (self.baseUrl, str(self.logIssueId))
        resp = self._send('put', url, json=data)
        if resp is None or (resp.status_code != 200 and resp.status_code != 204):
            logging.error('Log issue update failed: %s', resp.text if resp else 'No response')

    def saveStructuredReport(self, report):
        """Save structured QoS report to Redmine log issue."""
        desc = ''

        # Section 1: Missing Redmine ID
        missing = [
            m for m in report.get('missing_id', [])
            if 'review' not in str(m.get('name') or '').lower()
        ]
        if missing:
            desc += 'h2. Missing Redmine ID\n\n'
            desc += '|Project|Users|Namespace|Deployment|Endpoint|\n'
            for m in missing:
                desc += '|%s|%s|%s|%s|%s|\n' % (
                    self._sanitize_cell(m.get('project', '')),
                    self._sanitize_cell(m.get('users_short', '')),
                    self._sanitize_cell(m.get('namespace', '')),
                    self._sanitize_cell(m.get('name', '')),
                    self._sanitize_cell(m.get('endpoint', '')),
                )

        # Section 2: Duplicated Redmine ID
        dupes = report.get('duplicates', [])
        if dupes:
            filtered_dupes = [
                d for d in dupes
                if not any(
                    self._is_dev_domain(d.get(field, ''))
                    for field in ('endpoint', 'endpoint_1', 'endpoint_2', 'domain', 'domain_1', 'domain_2')
                )
                and not any(
                    '-dev' in str(d.get(field) or '').rsplit('@', 1)[-1].lower()
                    for field in ('name_1', 'name_2')
                )
            ]
            if filtered_dupes:
                desc += '\nh2. Duplicated Redmine ID\n\n'
                desc += '|Redmine ID|Project|Users|Namespace|Deployment 1|Deployment 2|\n'
                for d in filtered_dupes:
                    desc += '|%s|%s|%s|%s|%s|%s|\n' % (
                        self._format_redmine_id(d.get('redmine_id', '')),
                        self._sanitize_cell(d.get('project', '')),
                        self._sanitize_cell(d.get('users_short', '')),
                        self._sanitize_cell(d.get('namespace_1', '')),
                        self._sanitize_cell(d.get('name_1', '')),
                        self._sanitize_cell(d.get('name_2', '')),
                    )

        # Section 3: QoS Checks (only services with at least one issue)
        qos = report.get('qos', [])
        if qos:
            qos_with_issues = []
            for q in qos:
                service_name = str(q.get('name') or '').lower()
                if 'rest-in-peace' in service_name or 'jobs' in service_name:
                    continue
                endpoint = q.get('endpoint') or ''
                if '://' not in endpoint:
                    endpoint = '//' + endpoint
                parsed_endpoint = urllib.parse.urlsplit(endpoint)
                hostname = parsed_endpoint.hostname or ''
                if any(marker in hostname for marker in ('review', 'noske', 'hpirker', 'acdh-dev.oeaw.ac.at')):
                    continue
                if any(
                    c.get('status', '') in ('FAIL', 'WARN', 'ERROR', 'SKIP')
                    for c in q.get('checks', [])
                ):
                    qos_with_issues.append((q, parsed_endpoint.netloc.rsplit('@', 1)[-1]))
            if qos_with_issues:
                desc += '\nh2. QoS Checks\n\n'
                desc += '|_. Redmine ID|_. Service|_. Domain|_. Type|_. Reachable|_. Logo|_. Helpdesk|_. Imprint|_. Accessibility|\n'
                for q, domain in qos_with_issues:
                    checks = q.get('checks', [])
                    checks_map = {c['check']: c for c in checks}

                    def icon(check_name):
                        if check_name not in checks_map:
                            return '-'
                        s = checks_map[check_name].get('status', '')
                        d = checks_map[check_name].get('details', '')
                        if s == 'PASS':
                            return '✓'
                        elif s == 'FAIL':
                            details = self._sanitize_cell(d)
                            if details:
                                return f'✗ {escape(details[:120], quote=False)}'
                            return '✗'
                        elif s == 'WARN':
                            details = self._sanitize_cell(d)
                            if details:
                                if 'max_retries_exceeded' in details.lower() or 'circuit_breaker_open' in details.lower():
                                    return '⚠️ Unreachable'
                                return '!/images/warning.png! ' + escape(details[:120], quote=False)
                            return '!/images/warning.png!'
                        elif s == 'SKIP':
                            provider = checks_map[check_name].get('bot_protection')
                            if provider:
                                provider = escape(self._sanitize_cell(provider), quote=False)
                                return f'Bot Protection ({provider})'
                            return '-'
                        elif s == 'ERROR':
                            details = self._sanitize_cell(d)
                            if details:
                                return f'⚙ {escape(details[:120], quote=False)}'
                            return '⚙'
                        return '-'

                    def reachable_icon():
                        r = checks_map.get('Reachability', {})
                        s = r.get('status', '')
                        d = r.get('details', '')
                        if s == 'PASS':
                            return '✓'
                        elif s == 'FAIL':
                            details = self._sanitize_cell(d)
                            if details:
                                return f'✗ {escape(details[:30], quote=False)}'
                            return '✗'
                        elif s == 'SKIP':
                            provider = r.get('bot_protection')
                            if provider:
                                provider = escape(self._sanitize_cell(provider), quote=False)
                                return f'Bot Protection ({provider})'
                            if d:
                                return '- ' + escape(self._sanitize_cell(d)[:30], quote=False)
                            return '-'
                        return '-'

                    stype = q.get('service_type', 'Unknown')

                    if stype == 'Backend':
                        row = '|%s|%s|%s|Backend|%s|-|-|-|-|' % (
                            self._format_redmine_id(q.get('redmine_id', '')),
                            self._sanitize_cell(q.get('name', '')),
                            self._sanitize_cell(domain),
                            reachable_icon(),
                        )
                    else:
                        row = '|%s|%s|%s|%s|%s|%s|%s|%s|%s|' % (
                            self._format_redmine_id(q.get('redmine_id', '')),
                            self._sanitize_cell(q.get('name', '')),
                            self._sanitize_cell(domain),
                            self._sanitize_cell(stype),
                            reachable_icon(),
                            icon('ACDH Logo'),
                            icon('Helpdesk Email'),
                            icon('Imprint Page'),
                            icon('Accessibility'),
                        )
                    desc += row + '\n'

        # Section 4: Other Issues (filtered from noise)
        others = report.get('other_errors', [])
        noise_patterns = ['circuit breaker', '(attempt ', 'transient http', 'timeout for',
                          'client error for', 'name or service not known', 'max_retries']
        others = [o for o in others if not any(p in o.lower() for p in noise_patterns)]
        if others:
            desc += '\nh2. Other Issues\n\n'
            desc += '|Message|\n'
            for o in others:
                desc += '|%s|\n' % self._sanitize_cell(o)[:200]

        if not desc:
            desc = 'No issues found.'

        desc = self._limit_description_size(self._redmine_safe_text(desc))
        logging.info(
            'Updating Redmine log issue #%s with a %d-byte description',
            self.logIssueId,
            len(desc.encode('utf-8')),
        )
        data = {'issue': {'description': desc}}
        resp = self._send(
            'put',
            '%s/issues/%d.json' % (self.baseUrl, self.logIssueId),
            json=data,
            retry=False,
        )
        if resp is None:
            logging.error('Log issue update failed: No response')
            return False
        elif resp.status_code not in (200, 204):
            logging.error('Log issue update failed: %d %s', resp.status_code, resp.text)
            return False
        logging.info('QoS summary issue #%s updated; this is the single notification-enabled update', self.logIssueId)
        return True

    def parseLog(self, log):
        log = log.strip()[1:].split('\n#')
        severity = [(i[0:i.find(':')]).strip() for i in log] # from 1 to :
        server = [(i[(i.find('[') + 1):i.find(']')]).strip() if i.find(']') > 0 else '' for i in log] # from [ to ]
        message = [(i[(i.find(']') + 1):(i.find('{') if i.find('{') > 0 else None)]).strip() for i in log] # from ] to {
        data = [(i[(i.find('{') - 1):]).strip() if i.find('{') > 0 else '' for i in log] # after {
        return list(zip(severity, server, message, data))

    def parseRedmineDescription(self, desc):
        desc = ('\n' + desc.strip()).split('\n|')[2:]
        desc = [[j.strip() for j in (i.strip()[0:-1]).split('|')] for i in desc]
        return desc

    def createRecord(self, data) -> IRecord:
        reqData = {'issue': {
            'subject': 'Automatically created service issue for %s@%s' % (data['name'], data['server']),
            'tracker_id': self.defaultTrackerId,
            'project_id': self.defaultProjectId,
            'status_id': self.defaultStatus,
            'priority_id': self.defaultPrority,
            'custom_fields': [
                {'id': self.customFields['server']['id'], 'value': data['server']}
            ]
        }}
        resp = self._send('post', self.baseUrl + '/issues.json', json=reqData)
        if resp is None or resp.status_code != 201:
            raise RecordCreationFailed(reqData, resp)

        respData = resp.json()['issue']
        url = '%s/issues/%s.json' % (self.baseUrl, str(respData['id']))
        record = RedmineRecord(url, self, respData)
        record.update(data)
        
        return record

    def findRecord(self, data) -> IRecord:
        if not data.get('id'):
            raise RecordNotFound()
        url = '%s/issues/%s.json' % (self.baseUrl, str(data['id']))
        resp = self._send('get', url)
        if resp is None:
            raise RecordError('Unable to fetch Redmine issue %s' % data['id'])
        if resp.status_code == 404:
            raise RecordNotFound()
        if resp.status_code != 200:
            raise RecordError(str(resp.status_code) + ' ' + resp.text + ' (ID ' + str(data['id']) + ')')
        return RedmineRecord(url, self, resp.json()['issue'])

    def setupNotifications(self, on):
        resp = self._send('get', self.baseUrl + '/login')
        if resp is None or resp.status_code != 200:
            raise RecordError('[Redmine] Unable to load login page for notification setup')

        loginForm = resp.text.replace('\n', '')
        authToken = re.sub('.*input type="hidden" name="authenticity_token" value="([^"]*)".*', '\\1', loginForm)
        if not self.username or not self.password:
            raise RecordError(
                'Redmine username and password are required for notification setup. API key authentication is used for API calls, but login/notification setup still requires username/password.'
            )
        if authToken != loginForm:
            resp = self._send(
                'post',
                self.baseUrl + '/login',
                cookies=resp.cookies,
                data={'authenticity_token': authToken, 'username': self.username, 'password': self.password},
            )
            if resp is None or resp.status_code != 200:
                raise RecordError('[Redmine] Login failed during notification setup')

        resp = self._send('get', self.baseUrl + '/settings?tab=notifications', cookies=resp.cookies)
        if resp is None or resp.status_code != 200:
            raise RecordError('[Redmine] Unable to load notification settings page')

        form = re.sub('</form>.*', '', re.sub('^.*<form action="/settings/edit[?]tab=notifications"[^>]*>', '', resp.text.replace('\n', '')))

        issueUpdateRe = '<input type="checkbox" name="settings\\[notified_events\\]\\[\\]" value="issue_updated"[^/]*checked="checked"[^/]*/>'
        if not on:
            form = re.sub(issueUpdateRe, '', form)
        elif re.search(issueUpdateRe, form) is None:
            form += '<input type="checkbox" name="settings[notified_events][]" value="issue_updated" checked="checked" />'

        chbs = form.split('<input type="checkbox"')[1:]
        chbs = ['checked="checked"' in i for i in chbs]
        form = re.split('<input|<textarea', form)[1:]
        formFields = [re.sub('^.*name="([^"]*)".*$', '\\1', i) for i in form]
        formValues = [re.sub('^.*>([^<]*)</textarea>.*$', '\\1', i) if re.search('</textarea>', i) else re.sub('^.*value="([^"]*)".*$', '\\1', i) for i in form]

        data = ''
        nChb = -1
        for i in range(len(formValues)):
            if re.search('type="checkbox"', form[i]):
                nChb += 1
                if not chbs[nChb]:
                    continue
            data += urllib.parse.quote(formFields[i], safe='') + '=' + urllib.parse.quote(formValues[i], safe='') + '&'
        resp = self._send(
            'post',
            self.baseUrl + '/settings/edit?tab=notifications',
            cookies=resp.cookies,
            data=data,
        )
        if resp is None or resp.status_code != 200:
            raise RecordError(f'setting up Redmine notifications failed with {resp.status_code if resp else "no response"}')

class RedmineRecord(IRecord):

    expectedTrackerName = 'Service'
    mapping = {
        'backendConnection': 'backend_connection', 
        'name':              'container_name', 
        'project':           'project_name',
        'users':             'ssh_users',
        'techStack':         'tech_stack'
    }

    url = None
    id = None
    data = None
    redmine = None

    def __init__(self, url, redmine, data=None):
        self.url = url
        self.id = int(re.sub('^.*/([0-9]+)([.]json)?$', '\\1', url))
        self.redmine = redmine
        self.data = data
        
        if data is not None and 'tracker' in data and data['tracker']['name'] != RedmineRecord.expectedTrackerName:
            raise RecordError('Redmine issue %d has a wrong tracker %s' % (self.id, data['tracker']['name']))

    def update(self, newData):
        # same Redmine issue can't be updated with different services within the same day
        #   (as this indicates many services might use same Redmine issue)
        if self.data is None:
            resp = self.redmine._send('get', self.url)
            if resp is None or resp.status_code != 200:
                raise RecordError('Unable to load Redmine issue %d before update' % self.id)
            self.data = resp.json()['issue']
        lastUpdate = [i['value'] for i in self.data['custom_fields'] if i['name'] == 'qos_update_date']
        if len(lastUpdate) > 0 and lastUpdate[0] == str(datetime.date.today()) and 'server' in newData and 'name' in newData:
            curServer = self.getCustomField(self.data, 'server') or ''
            curName = self.getCustomField(self.data, 'name') or ''
            if curServer + '@' + curName != newData['server'] + '@' + newData['name']:
                raise RecordDuplicated(self.id, newData, {'name': curName, 'server': curServer})
        
        # prepare request data
        relations = []
        reqData = {'custom_fields': []}
        newData['qos_update_date'] = str(datetime.date.today())
        
        if 'inContainerApps' in newData and newData['inContainerApps'] is not None:
            try: 
                for inId, inCfg in newData['inContainerApps'].items():
                    try:
                        app = self.redmine.findRecord({'id': inId})
                        relations.append({'id': inId, 'type': 'relates'})
                        app.update({'id': inId, 'Service categories': [self.redmine.inContainerAppCategory]})
                    except RecordNotFound:
                        logging.error('[%s] Redmine issue %d inContainerApps refers to a non-existing Redmine issue %s' % (newData['server'], self.id, str(inId)))
                del newData['inContainerApps']
            except AttributeError:
                logging.error('[%s] Incorrect inContainerApps in %s' % (newData['server'], json.dumps(newData)))
        
        for name, value in newData.items():
            if value is not None:
                key = RedmineRecord.mapping[name] if name in RedmineRecord.mapping else name
                if key in self.redmine.customFields:
                    reqData['custom_fields'].append({'id': self.redmine.customFields[key]['id'], 'value': value})
                else:
                    reqData[key] = value
 
        def normalized(value):
            if isinstance(value, list):
                return sorted(str(item) for item in value)
            return '' if value is None else str(value)

        current_fields = {
            field['name']: field.get('value')
            for field in self.data.get('custom_fields', [])
        }
        field_names_by_id = {
            str(field['id']): name
            for name, field in self.redmine.customFields.items()
        }
        changed = any(
            normalized(current_fields.get(field_names_by_id.get(str(item['id']), ''))) != normalized(item['value'])
            for item in reqData['custom_fields']
        ) or any(
            normalized(self.data.get(key)) != normalized(value)
            for key, value in reqData.items()
            if key != 'custom_fields'
        )

        if changed:
            resp = self.redmine._send('put', self.url, json={'issue': reqData})
        else:
            resp = None
            logging.info('[Redmine] Issue #%d is unchanged; skipping update', self.id)

        if changed and (resp is None or resp.status_code not in (200, 204)):
            logging.debug(json.dumps({'issue': reqData}))
            raise RecordError('Redmine issue %d update failed with %s' % (int(self.id), 'no response' if resp is None else 'code %d and response "%s"' % (resp.status_code, resp.text)))
        if changed:
            logging.info('[Redmine] Updated service issue #%d with email notifications suppressed', self.id)
        
        if 'envType' in newData:
            envType = newData['envType'].lower()
            if envType in self.redmine.envTypes:
                relations.append({'id': self.redmine.envTypes[envType], 'type': 'relates'})
            else:
                logging.error('[%s] Redmine issue %d has unknown environment type %s' % (newData['server'], self.id, envType))

        for i in relations:
            resp = self.redmine._send('post', self.url.replace('.json', '/relations.json'), json={'relation': {'issue_to_id': i['id'], 'relation_type': i['type']}})
            if resp is None:
                logging.error('[%s] Redmine issue %d->%d relation creation failed: no response', newData.get('server'), self.id, int(i['id']))
                continue
            errors = resp.json().get('errors', []) if resp.status_code == 422 else []
            if resp.status_code == 422 and errors and errors[0] == 'Related issue has already been taken':
                continue
            if resp.status_code not in (200, 201, 204):
                logging.error('[%s] Redmine issue %d->%d relation creation failed with code %d: %s', newData.get('server'), self.id, int(i['id']), resp.status_code, resp.text)

    def getCustomField(self, data, field):
        if field in RedmineRecord.mapping:
           field = RedmineRecord.mapping[field]
        value = [i['value'] for i in data['custom_fields'] if i['name'] == field]
        return value[0] if len(value) > 0 else None
