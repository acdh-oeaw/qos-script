import unittest

from checks.bot_protection import (
    detect_bot_protection,
    make_bot_protection_results,
)


class BotProtectionDetectionTests(unittest.TestCase):
    def test_detects_cloudflare_from_headers(self):
        provider = detect_bot_protection(
            headers={
                "Server": "cloudflare",
                "CF-Ray": "123456789-VIE",
            },
            status_code=403,
        )

        self.assertEqual(provider, "Cloudflare")

    def test_does_not_treat_normal_cloudflare_cdn_response_as_challenge(self):
        provider = detect_bot_protection(
            html='<html><body>Application</body></html>',
            headers={'Server': 'cloudflare', 'CF-Ray': '123456789-VIE'},
            status_code=200,
        )

        self.assertIsNone(provider)

    def test_detects_anubis_from_source_markers(self):
        provider = detect_bot_protection(
            html="""
                <html>
                  <head><title>Anubis</title></head>
                  <body data-anubis-challenge="proof-of-work"></body>
                </html>
            """
        )

        self.assertEqual(provider, "Anubis")

    def test_detects_hcaptcha_from_rendered_markup(self):
        provider = detect_bot_protection(
            html='<div class="h-captcha">Please verify you are a human</div>'
        )

        self.assertEqual(provider, "hCaptcha")

    def test_detects_generic_cloudflare_challenge_title(self):
        provider = detect_bot_protection(
            html="<html><title>Just a moment...</title></html>"
        )

        self.assertEqual(provider, "Cloudflare")

    def test_bot_protection_results_are_skipped_not_failed(self):
        results = make_bot_protection_results("Cloudflare")

        self.assertEqual(len(results), 5)
        self.assertTrue(all(result["status"] == "SKIP" for result in results))
        self.assertTrue(
            all(result["bot_protection"] == "Cloudflare" for result in results)
        )


if __name__ == "__main__":
    unittest.main()
