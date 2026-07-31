from bs4 import BeautifulSoup

from typing import Iterable

from config import config


def check_acdh_logo(
    html: str,
    url: str = "",
    background_images: Iterable[str] = (),
) -> dict:
    """Check the rendered DOM and computed backgrounds for an ACDH logo."""
    result = {"check": "ACDH Logo", "status": "FAIL", "details": ""}
    try:
        soup = BeautifulSoup(html, "html.parser")
        logo_patterns = [
            pattern.lower()
            for pattern in config.get("checks", {}).get("logo_patterns", [])
        ]

        for img in soup.find_all("img"):
            src = (img.get("src") or "").lower()
            alt = (img.get("alt") or "").lower()
            cls = " ".join(img.get("class") or []).lower()
            for pattern in logo_patterns:
                if pattern in src or pattern in alt or pattern in cls:
                    result["status"] = "PASS"
                    result["details"] = f"Found logo pattern '{pattern}' in image"
                    return result

        for svg in soup.find_all("svg"):
            svg_markup = str(svg).lower()
            for pattern in logo_patterns:
                if pattern in svg_markup:
                    result["status"] = "PASS"
                    result["details"] = f"Found logo pattern '{pattern}' in SVG"
                    return result

        for background_image in background_images:
            normalized_background = background_image.lower()
            for pattern in logo_patterns:
                if pattern in normalized_background:
                    result["status"] = "PASS"
                    result["details"] = (
                        f"Found logo pattern '{pattern}' in a background image"
                    )
                    return result

        page_text = html.lower()
        for pattern in logo_patterns:
            if pattern in page_text:
                result["status"] = "PASS"
                result["details"] = f"Pattern '{pattern}' found in page source"
                return result

        result["details"] = "No ACDH logo found"
    except Exception as e:
        result["status"] = "ERROR"
        result["details"] = str(e)
    return result
