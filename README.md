# Quality of Service script (qos-script)

This repository contains a tool that discovers services in Kubernetes, runs website-level QoS checks, and keeps service metadata in Redmine.

## What this project does

- Discovers services by reading Kubernetes ingress resources.
- Checks reachability with HTTP, then renders frontend pages in headless Chromium.
- Writes formatted results back to Redmine, keeping service records up to date.
- Provides a small restore helper for historical Redmine issue restoration.

## How the main runner works

### `qos_runner.py`

This is the async runner and main entrypoint for service checks.

- It uses `utils/k8s_client.py` to discover ingresses in the cluster.
- It creates a shared `ResilientHttpClient` from `utils/http_client.py`.
- It uses the shared HTTP client for reachability and a shared Playwright browser for
  JavaScript-rendered content checks.
- It batches service execution by `runner.batch_size` and waits `runner.batch_delay` between batches.
- It handles individual service failures and continues processing remaining services.

### `scripts/qos-script-update-redmine`

This script is the current deployment wrapper used for Redmine synchronization.
It harvests Rancher/Rancher-derived services, runs QoS checks, formats a Redmine table, and updates Redmine issues.

## What is checked

The current QoS checks are implemented in `checks/`:

- `checks/bot_protection.py`
  - Detects Anubis, Cloudflare, hCaptcha, and generic human-verification
    challenges from HTTP headers and rendered page markers.
  - Marks every QoS criterion as skipped when protection prevents a conclusive
    check.

- `checks/logo_check.py`
  - Verifies an ACDH logo is present in the page source or image tags.
  - Uses configured `logo_patterns`.

- `checks/helpdesk_check.py`
  - Verifies the configured helpdesk email address appears in the page.
  - Checks both raw text and `mailto:` links.

- `checks/imprint_check.py`
  - Finds an imprint/legal-notice link in the page.
  - If a shared HTTP client is provided, it optionally fetches the link to verify reachability.

- `checks/accessibility_check.py`
  - Performs basic accessibility heuristics:
    - `lang` attribute on `<html>`
    - `<title>` tag content
    - at least one `<h1>` tag
    - viewport meta tag
    - `<img>` tags with `alt`
    - form inputs with label or aria labeling
    - a link to an accessibility statement

## Configuration

Configuration is centralized in `config.yaml` and loaded by `config.py`.

### `config.yaml` sections

- `checks`
  - `helpdesk_email`: email to look for in helpdesk checks.
  - `logo_patterns`: list of strings to search for in logo HTML.
  - `imprint_keywords`: list of keywords used to find imprint/legal links.
  - `accessibility_statement_keywords`: list of keywords used to find an
    accessibility-statement link.

- `http`
  - `requests_per_second`: global HTTP request rate for the shared client.
  - `max_concurrent`: HTTP concurrency limit.
  - `timeout_seconds`: request timeout.
  - `max_retries`: retry count for transient HTTP failures.
  - `verify_tls`: verify service TLS certificates by default.
  - `max_response_bytes`: maximum response body read for a QoS check.

- `k8s`
  - `requests_per_second`: rate limit for Kubernetes API calls.

- `runner`
  - `batch_size`: number of services processed per batch.
  - `batch_delay`: seconds to wait between batches.

- `redmine`
  - `url`: Redmine base URL (default: `http://redmine.redmine.svc.cluster.local:3000`).
  - `request_interval_seconds`: delay between Redmine backend requests.
  - `timeout_seconds`: timeout for Redmine requests.
  - `max_retries`: retries for safe Redmine GET/PUT operations.
  - `max_description_bytes`: upper bound for the QoS summary description.

### Environment variable overrides

The following variables can override values from `config.yaml`:

- `QOS_HELPDESK_EMAIL`
- `QOS_LOGO_PATTERNS`
- `QOS_IMPRINT_KEYWORDS`
- `QOS_ACCESSIBILITY_STATEMENT_KEYWORDS`
- `QOS_HTTP_REQUESTS_PER_SECOND`
- `QOS_HTTP_MAX_CONCURRENT`
- `QOS_HTTP_TIMEOUT_SECONDS`
- `QOS_HTTP_MAX_RETRIES`
- `QOS_HTTP_VERIFY_TLS`
- `QOS_HTTP_MAX_RESPONSE_BYTES`
- `QOS_K8S_REQUESTS_PER_SECOND`
- `QOS_BATCH_SIZE`
- `QOS_BATCH_DELAY`
- `QOS_REDMINE_REQUEST_INTERVAL_SECONDS`
- `QOS_REDMINE_URL`
- `QOS_REDMINE_TIMEOUT_SECONDS`
- `QOS_REDMINE_MAX_RETRIES`
- `QOS_REDMINE_MAX_DESCRIPTION_BYTES`

## Usage

Install dependencies:

```bash
pip install -r requirements.txt
playwright install chromium
```

Run the async runner directly:

```bash
python3 qos_runner.py
```

Run the deployed Redmine sync script. Credentials are read from environment variables so they do not need to appear in the process command line:

```bash
export RANCHER_URL="https://rancher.example/v3"
export RANCHER_TOKEN="..."
export REDMINE_API_KEY="..."
export REDMINE_USER="qosScript"
export REDMINE_PSWD="..."
python3 scripts/qos-script-update-redmine --rancher
```

Basic Auth can be used for API requests when no API key is configured:

```bash
REDMINE_API_KEY= python3 scripts/qos-script-update-redmine --rancher
```

Note: The Redmine URL is read from `config.yaml` by default. To override it via command line:

```bash
python3 scripts/qos-script-update-redmine --redmineUrl "https://custom-redmine-url" --rancher --rancherUrl "https://rancher.example/v3" --rancherToken "$RANCHER_TOKEN" --redmineApiKey "$REDMINE_API_KEY"
```

Run in read-only mode:

```bash
python3 scripts/qos-script-update-redmine --rancher --readOnly --rancherUrl "https://rancher.example/v3" --rancherToken "$RANCHER_TOKEN"
```

## GitHub environment variables

For GitHub Actions or CI deployments, configure these environment variables:

- `RANCHER_TOKEN`: Rancher API token used to harvest service metadata.
- `REDMINE_API_KEY`: Redmine API key used for REST API requests when present.
- `REDMINE_USER`: Redmine username used for Basic Auth and notification control.
- `REDMINE_PSWD`: Redmine password used for Basic Auth and notification control.

If `REDMINE_API_KEY` is set, the script uses token-based authentication for REST calls. Update mode still requires `REDMINE_USER` and `REDMINE_PSWD` because stock Redmine has no REST parameter for suppressing mail on individual issue updates.

## Redmine authentication

Redmine integration supports two authentication methods:

1. **API Key (recommended)**: Use `--redmineApiKey` or `$REDMINE_API_KEY` environment variable for token-based authentication.
2. **Basic Auth (fallback)**: Use `--redmineUser` and `--redminePswd` (or `$REDMINE_PSWD`) if no API key is provided.

Authentication priority is: API Key first, then Basic Auth. If an API key is available, it will be used automatically.

### Email notification sequence

To avoid one email per synchronized service, the update script uses this sequence:

1. Run Rancher discovery and QoS checks while Redmine notification settings remain unchanged.
2. Disable issue-update email notifications.
3. Update all service issues.
4. Restore issue-update email notifications in a `finally` block.
5. Update the QoS summary issue once, producing the single notification-enabled email.

If notification suppression cannot be confirmed, service updates are aborted. The final summary PUT is deliberately not retried because retrying an ambiguously completed request could produce duplicate emails.

At startup, the script also confirms that notifications are enabled, repairing stale state from an earlier interrupted run. SIGTERM and SIGINT are converted into controlled shutdowns so Kubernetes termination executes the restoration block. A SIGKILL or node failure cannot be made transactional without Redmine-side notification-suppression support.

### Pod logs

Logs are streamed to stdout with timestamps and include discovery counts, project progress, QoS batches, per-endpoint results, Redmine update progress, notification state changes, and final status. `--verbose` adds safe diagnostic details but does not dump raw Rancher workload or ingress objects.

## Legacy restore helper

- `scripts/qos-script-restore-from-redmine`
  - Reads local host `config.json` files under `/home`.
  - Fetches Redmine issue history and restores service aliases and backend connection details.
  - Supports both API key and Basic Auth authentication.

Example with API key (uses URL from config.yaml):

```bash
python3 scripts/qos-script-restore-from-redmine --redmineApiKey "$REDMINE_API_KEY" --homeDir /home
```

Example with Basic Auth (uses URL from config.yaml):

```bash
python3 scripts/qos-script-restore-from-redmine --redmineUser qosScript --redminePswd "$REDMINE_PSWD" --homeDir /home
```

Or override the Redmine URL via command line:

```bash
python3 scripts/qos-script-restore-from-redmine --redmineUrl https://custom-redmine-url --redmineApiKey "$REDMINE_API_KEY" --homeDir /home
```

## Architecture notes

- `utils/http_client.py` manages a single shared `aiohttp.ClientSession`.
- `utils/page_renderer.py` manages a shared headless Chromium instance and creates
  an isolated browser context for each service page.
- `utils/rate_limiter.py` implements token-bucket rate limiting.
- `utils/k8s_client.py` implements Kubernetes API throttling and pagination.
- `acdhQos/backend.py` contains the Redmine backend helper with request throttling and improved error handling.

## Deployment notes

The repository also contains GitHub Actions and deployment configuration, typically deploying the update script in a CronJob.
The deployment uses the Redmine sync wrapper `scripts/qos-script-update-redmine` and runtime secrets like `REDMINE_PSWD` and `RANCHER_TOKEN`.
