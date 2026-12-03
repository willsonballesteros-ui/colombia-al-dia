"""Verify the reader's entry point on the live Busco Autos news portal."""
from html.parser import HTMLParser
import shutil
import subprocess
import tempfile
from urllib.parse import urljoin

PORTAL = "https://busco-autos.pages.dev/noticias/"


class NewsPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = set()
        self.media = set()
        self.text = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "template"):
            self.hidden += 1
        if tag in ("video", "source", "audio", "img") and not self.hidden:
            src = dict(attrs).get("src")
            if src:
                self.media.add(urljoin(PORTAL, src))
        if tag == "a" and not self.hidden:
            href = dict(attrs).get("href")
            if href:
                self.links.add(urljoin(PORTAL, href).split("#")[0])

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template") and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def check_reader_access(dom, edition_page, items, video, media):
    page = NewsPage()
    page.feed(dom)
    # The full edition at this exact URL is independently checked by verify_web.
    if edition_page in page.links:
        return
    visible = " ".join(" ".join(page.text).split())
    if not all(n["title"] in visible for n in items):
        raise RuntimeError("BUSCO_AUTOS_EDITION_NOT_VISIBLE")
    if not all(n["source_url"] in page.links for n in items):
        raise RuntimeError("BUSCO_AUTOS_SOURCE_LINKS_MISSING")
    if not all(url in page.media or url in page.links for url in [video, *media]):
        raise RuntimeError("BUSCO_AUTOS_MEDIA_MISSING")


def verify_portal(edition_page, items, video, media):
    browser = shutil.which("google-chrome") or shutil.which("chromium")
    if not browser:
        raise RuntimeError("BUSCO_AUTOS_BROWSER_UNAVAILABLE")
    with tempfile.TemporaryDirectory() as profile:
        result = subprocess.run(
            [browser, "--headless", "--disable-gpu", "--disable-dev-shm-usage",
             "--user-data-dir=" + profile, "--virtual-time-budget=20000",
             "--dump-dom", PORTAL],
            capture_output=True, text=True, timeout=45, check=True,
        )
    check_reader_access(result.stdout, edition_page, items, video, media)
