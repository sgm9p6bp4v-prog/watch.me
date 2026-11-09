from html.parser import HTMLParser
from pathlib import Path
import struct

import pytest


ROOT = Path(__file__).resolve().parent.parent


class FaviconParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.icons = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "link" and "icon" in (attributes.get("rel") or "").lower().split():
            self.icons.append(attributes)


@pytest.mark.parametrize("page", ["web/index.html", "watch_me/previews/network-test.html"])
def test_page_uses_square_favicon(page):
    parser = FaviconParser()
    parser.feed((ROOT / page).read_text(encoding="utf-8"))
    parser.close()
    assert len(parser.icons) == 1
    icon = parser.icons[0]
    assert icon["href"] == "/assets/media/favicon.png?v=watch-me-favicon-2"
    assert icon["type"] == "image/png"
    assert icon["sizes"] == "512x512"


def test_favicon_png_is_square_rgba():
    with (ROOT / "web/media/favicon.png").open("rb") as favicon:
        header = favicon.read(33)
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack_from(">I4s", header, 8) == (13, b"IHDR")
    width, height, bit_depth, color_type, _, _, _ = struct.unpack_from(">IIBBBBB", header, 16)
    assert (width, height) == (512, 512)
    assert (bit_depth, color_type) == (8, 6)
