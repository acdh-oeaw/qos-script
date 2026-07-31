import asyncio
import logging
from dataclasses import dataclass, field
from typing import List

logger = logging.getLogger(__name__)


@dataclass
class RenderedPage:
    """DOM snapshot and browser-computed assets used by the QoS checks."""

    html: str
    background_images: List[str] = field(default_factory=list)


class PlaywrightPageRenderer:
    """Reuse one headless Chromium process while isolating service pages."""

    def __init__(self, timeout_seconds: int = 30, max_concurrent: int = 5, verify_tls: bool = True):
        self.timeout_ms = timeout_seconds * 1000
        self._semaphore = asyncio.Semaphore(max_concurrent)
        self._playwright = None
        self._browser = None
        self._timeout_error = None
        self._startup_error = None
        self.verify_tls = verify_tls

    async def __aenter__(self):
        # Import lazily so non-browser unit tests can run before browser setup.
        from playwright.async_api import TimeoutError as PlaywrightTimeoutError
        from playwright.async_api import async_playwright

        self._timeout_error = PlaywrightTimeoutError
        self._playwright = await async_playwright().start()
        try:
            self._browser = await self._playwright.chromium.launch(headless=True)
        except Exception as exc:
            self._startup_error = exc
            logger.exception(
                "Chromium could not be started; frontend content checks will be marked as errors"
            )
            await self._playwright.stop()
            self._playwright = None
        return self

    async def __aexit__(self, *args):
        if self._browser:
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    async def render(self, url: str) -> RenderedPage:
        if self._startup_error is not None:
            raise RuntimeError(
                f"Chromium startup failed: {type(self._startup_error).__name__}: {self._startup_error}"
            ) from self._startup_error
        if not self._browser:
            raise RuntimeError("PlaywrightPageRenderer must be used as an async context manager")

        async with self._semaphore:
            context = await self._browser.new_context(
                ignore_https_errors=not self.verify_tls,
                user_agent="ACDH-QoS-Check/1.0",
            )
            page = await context.new_page()
            try:
                await page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.timeout_ms,
                )
                try:
                    await page.wait_for_load_state(
                        "networkidle",
                        timeout=min(self.timeout_ms, 5000),
                    )
                except self._timeout_error:
                    # Some SPAs keep analytics or polling requests open forever.
                    # Their current DOM is still preferable to the initial HTTP HTML.
                    logger.warning(
                        "Network did not become idle for %s; checking the rendered DOM",
                        url,
                    )
                html = await page.content()
                background_images = await page.locator("*").evaluate_all(
                    """elements => elements
                        .map(element => getComputedStyle(element).backgroundImage)
                        .filter(value => value && value !== "none")"""
                )
                return RenderedPage(
                    html=html,
                    background_images=list(dict.fromkeys(background_images)),
                )
            finally:
                await context.close()
