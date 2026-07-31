from typing import Any, Dict, Iterable, List, Mapping, Optional

CONTENT_CHECK_NAMES = (
    "ACDH Logo",
    "Helpdesk Email",
    "Imprint Page",
    "Accessibility",
)
ALL_CHECK_NAMES = ("Reachability", *CONTENT_CHECK_NAMES)


def detect_bot_protection(
    html: str = "",
    headers: Optional[Mapping[str, str]] = None,
    status_code: int = 0,
) -> Optional[str]:
    """Return the detected bot-protection provider, if any."""
    normalized_headers = {
        str(name).lower(): str(value).lower()
        for name, value in (headers or {}).items()
    }

    # Cloudflare headers also appear on normal successful CDN responses. Treat
    # them as a challenge only when the HTTP response itself is unsuccessful.
    if status_code >= 400 and (
        "cf-ray" in normalized_headers
        or "cloudflare" in normalized_headers.get("server", "")
    ):
        return "Cloudflare"
    if any(
        "anubis" in name or "anubis" in value
        for name, value in normalized_headers.items()
    ):
        return "Anubis"

    normalized_html = (html or "").lower()
    if not normalized_html:
        return None

    if any(
        marker in normalized_html
        for marker in (
            "anubis",
            "anubis_challenge",
            "anubis_version",
            "/x/cmd/anubis",
        )
    ):
        return "Anubis"

    if any(
        marker in normalized_html
        for marker in (
            "cf-browser-verification",
            "cf-chl-",
            "cf-turnstile",
            "ray id",
        )
    ):
        return "Cloudflare"

    if any(
        marker in normalized_html
        for marker in (
            "hcaptcha",
            "h-captcha",
            "assets.hcaptcha.com",
        )
    ):
        return "hCaptcha"

    if (
        "checking your browser" in normalized_html
        or "just a moment" in normalized_html
    ):
        return "Cloudflare"
    if "please verify you are a human" in normalized_html:
        return "Unknown"
    if (
        "proof-of-work challenge" in normalized_html
        or "proof of work challenge" in normalized_html
    ):
        return "Unknown"

    return None


def make_bot_protection_results(
    provider: str,
    check_names: Iterable[str] = ALL_CHECK_NAMES,
) -> List[Dict[str, Any]]:
    details = f"Blocked by bot protection ({provider})"
    return [
        {
            "check": check_name,
            "status": "SKIP",
            "details": details,
            "bot_protection": provider,
        }
        for check_name in check_names
    ]


def bot_protection_from_results(checks: Iterable[Dict[str, Any]]) -> Optional[str]:
    for check in checks:
        provider = check.get("bot_protection")
        if provider:
            return str(provider)
    return None
