import logging
from typing import Any, Dict, List

from checks.accessibility_check import check_accessibility
from checks.bot_protection import (
    CONTENT_CHECK_NAMES,
    detect_bot_protection,
    make_bot_protection_results,
)
from checks.helpdesk_check import check_helpdesk_email
from checks.imprint_check import check_imprint_page
from checks.logo_check import check_acdh_logo
from utils.page_renderer import RenderedPage

logger = logging.getLogger(__name__)


async def run_checks_on_rendered_page(
    rendered_page: RenderedPage,
    url: str,
    http_client: Any,
) -> List[Dict[str, Any]]:
    """Run all content-dependent QoS checks against a rendered DOM snapshot."""
    html = rendered_page.html
    return [
        check_acdh_logo(
            html=html,
            url=url,
            background_images=rendered_page.background_images,
        ),
        check_helpdesk_email(html=html),
        await check_imprint_page(html=html, url=url, http_client=http_client),
        check_accessibility(html=html, url=url),
    ]


async def render_and_check_page(
    renderer: Any,
    url: str,
    http_client: Any,
) -> List[Dict[str, Any]]:
    """Render a service page and turn browser failures into check results."""
    try:
        rendered_page = await renderer.render(url)
    except Exception as exc:
        logger.warning("Browser rendering failed for %s: %s", url, exc)
        details = f"Browser rendering failed: {type(exc).__name__}: {exc}"
        return [
            {"check": check_name, "status": "ERROR", "details": details}
            for check_name in (
                "ACDH Logo",
                "Helpdesk Email",
                "Imprint Page",
                "Accessibility",
            )
        ]
    bot_protection = detect_bot_protection(html=rendered_page.html)
    if bot_protection:
        logger.info("Bot protection detected for %s: %s", url, bot_protection)
        return make_bot_protection_results(
            bot_protection,
            check_names=CONTENT_CHECK_NAMES,
        )
    return await run_checks_on_rendered_page(rendered_page, url, http_client)
