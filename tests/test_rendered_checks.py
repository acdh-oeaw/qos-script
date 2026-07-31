import unittest

from checks.rendered_checks import render_and_check_page, run_checks_on_rendered_page
from qos_runner import run_checks_for_service
from utils.page_renderer import RenderedPage
from utils.page_renderer import PlaywrightPageRenderer


class FakeHttpClient:
    def __init__(self, response=None):
        self.response = response or {
            "status": 200,
            "text": "",
            "error": None,
            "skipped": False,
        }

    async def get(self, url):
        return self.response


class FakeRenderer:
    def __init__(self, rendered_page=None, error=None):
        self.rendered_page = rendered_page
        self.error = error
        self.urls = []

    async def render(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        return self.rendered_page


class RenderedChecksTests(unittest.IsolatedAsyncioTestCase):
    async def test_renderer_reports_browser_startup_failure_per_service(self):
        renderer = PlaywrightPageRenderer()
        renderer._startup_error = RuntimeError('browser executable missing')

        with self.assertRaisesRegex(RuntimeError, 'Chromium startup failed'):
            await renderer.render('https://example.invalid')

    async def test_checks_use_browser_rendered_dom_and_computed_backgrounds(self):
        rendered_page = RenderedPage(
            html="""
                <html lang="en">
                  <head>
                    <title>Rendered application</title>
                    <meta name="viewport" content="width=device-width">
                  </head>
                  <body>
                    <h1>Application</h1>
                    <a href="mailto:acdh-helpdesk@oeaw.ac.at">Helpdesk</a>
                    <a href="/imprint">Imprint</a>
                    <a href="/accessibility-statement">Accessibility</a>
                  </body>
                </html>
            """,
            background_images=[
                'url("https://cdn.example.invalid/acdh-ch-logo.svg")',
            ],
        )
        renderer = FakeRenderer(rendered_page=rendered_page)

        checks = await render_and_check_page(
            renderer,
            "https://spa.example.invalid",
            FakeHttpClient(),
        )

        self.assertEqual(renderer.urls, ["https://spa.example.invalid"])
        self.assertEqual(
            [check["status"] for check in checks],
            ["PASS", "PASS", "PASS", "PASS"],
        )
        self.assertIn("background image", checks[0]["details"])

    async def test_browser_failure_marks_all_content_checks_as_errors(self):
        renderer = FakeRenderer(error=RuntimeError("chromium unavailable"))

        with self.assertLogs('checks.rendered_checks', level='WARNING'):
            checks = await render_and_check_page(
                renderer,
                "https://spa.example.invalid",
                FakeHttpClient(),
            )

        self.assertEqual(len(checks), 4)
        self.assertTrue(all(check["status"] == "ERROR" for check in checks))
        self.assertTrue(
            all("chromium unavailable" in check["details"] for check in checks)
        )

    async def test_accessibility_statement_is_checked_in_rendered_html(self):
        rendered_page = RenderedPage(
            html="""
                <html lang="en">
                  <head>
                    <title>Application</title>
                    <meta name="viewport" content="width=device-width">
                  </head>
                  <body><h1>Application</h1></body>
                </html>
            """
        )

        checks = await run_checks_on_rendered_page(
            rendered_page,
            "https://spa.example.invalid",
            FakeHttpClient(),
        )

        accessibility = checks[-1]
        self.assertEqual(accessibility["status"], "WARN")
        self.assertIn("No accessibility statement link found", accessibility["details"])

    async def test_runner_keeps_http_reachability_separate_from_browser_content(self):
        rendered_page = RenderedPage(
            html="""
                <html lang="en">
                  <head>
                    <title>Rendered application</title>
                    <meta name="viewport" content="width=device-width">
                  </head>
                  <body>
                    <h1>Application</h1>
                    <img src="/acdh-logo.svg" alt="ACDH">
                    <a href="mailto:acdh-helpdesk@oeaw.ac.at">Helpdesk</a>
                    <a href="/imprint">Imprint</a>
                    <a href="/accessibility">Accessibility</a>
                  </body>
                </html>
            """
        )
        renderer = FakeRenderer(rendered_page=rendered_page)
        http_client = FakeHttpClient(
            {
                "status": 200,
                "text": "<html><body><div id='__nuxt'></div></body></html>",
                "error": None,
                "skipped": False,
            }
        )

        result = await run_checks_for_service(
            http_client,
            renderer,
            "https://spa.example.invalid",
            "spa",
            False,
        )

        self.assertEqual(result["checks"][0]["check"], "Reachability")
        self.assertEqual(result["checks"][0]["status"], "PASS")
        self.assertEqual(renderer.urls, ["https://spa.example.invalid"])
        self.assertTrue(
            all(check["status"] == "PASS" for check in result["checks"][1:])
        )

    async def test_http_bot_protection_skips_checks_without_rendering(self):
        renderer = FakeRenderer(error=AssertionError("renderer should not be called"))
        http_client = FakeHttpClient(
            {
                "status": 403,
                "text": "<html><title>Just a moment...</title></html>",
                "headers": {"CF-Ray": "123456789-VIE"},
                "error": "HTTP 403",
                "skipped": False,
            }
        )

        result = await run_checks_for_service(
            http_client,
            renderer,
            "https://protected.example.invalid",
            "protected",
            False,
        )

        self.assertEqual(renderer.urls, [])
        self.assertEqual(len(result["checks"]), 5)
        self.assertTrue(
            all(check["status"] == "SKIP" for check in result["checks"])
        )
        self.assertTrue(
            all(
                check["bot_protection"] == "Cloudflare"
                for check in result["checks"]
            )
        )

    async def test_rendered_bot_protection_skips_reachability_and_content(self):
        renderer = FakeRenderer(
            rendered_page=RenderedPage(
                html="""
                    <html>
                      <title>Human verification</title>
                      <body><div class="h-captcha"></div></body>
                    </html>
                """
            )
        )
        http_client = FakeHttpClient(
            {
                "status": 200,
                "text": "<html><body><div id='app'></div></body></html>",
                "headers": {},
                "error": None,
                "skipped": False,
            }
        )

        result = await run_checks_for_service(
            http_client,
            renderer,
            "https://protected.example.invalid",
            "protected",
            False,
        )

        self.assertEqual(len(result["checks"]), 5)
        self.assertTrue(
            all(check["status"] == "SKIP" for check in result["checks"])
        )
        self.assertTrue(
            all(check["bot_protection"] == "hCaptcha" for check in result["checks"])
        )


if __name__ == "__main__":
    unittest.main()
