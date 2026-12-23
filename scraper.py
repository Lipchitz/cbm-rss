#!/usr/bin/env python3
"""Generate a full-text RSS feed for the Central Bank of Myanmar.

Source: https://www.cbm.gov.mm/news (News & Announcements, Drupal views
listing, 20 items per page). Article bodies are extracted from the main
content region; PDF attachments are linked in the item body (some FX data
notices are PDF-only). Standard library only.

Note: the site's built-in /rss.xml only carries exchange-rate nodes with
the date as title, so it is not usable as a news feed.
"""

import html
import io
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from html.parser import HTMLParser
from xml.sax.saxutils import escape

BASE = "https://www.cbm.gov.mm"
LIST_URLS = [f"{BASE}/news", f"{BASE}/news?page=1"]
MAX_ITEMS = 40
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
}
ROW_RE = re.compile(
    r'views-field-title"><span class="field-content">'
    r'<a href="([^"]+)"[^>]*>([^<]+)</a>.*?datetime="([^"]+)"',
    re.S,
)
FILE_RE = re.compile(r'href="([^"]+\.(?:pdf|docx?|xlsx?))"', re.I)


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="ignore")


class MainTextExtractor(HTMLParser):
    """Text inside <main id="block-cbm-content"> only."""

    SKIP = {"script", "style", "head"}
    BLOCK = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "table"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._in_main = 0
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "main" and attr.get("id") == "block-cbm-content":
            self._in_main = 1
            return
        if not self._in_main:
            return
        if tag in self.SKIP:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag == "main" and self._in_main:
            self._in_main = 0
            return
        if not self._in_main:
            return
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._in_main and not self._skip:
            self.parts.append(data)

    def text(self) -> str:
        lines = []
        for ln in "".join(self.parts).splitlines():
            ln = re.sub(r"[ \t\u3000]+", " ", ln).strip()
            if ln:
                lines.append(ln)
        return "\n".join(lines)


def scrape_list() -> list:
    items, seen = [], set()
    for list_url in LIST_URLS:
        print(f"Fetching {list_url}")
        page = fetch(list_url)
        for href, title, dt in ROW_RE.findall(page):
            url = urllib.parse.urljoin(BASE, href)
            if url in seen:
                continue
            seen.add(url)
            try:
                date = datetime.fromisoformat(dt)
            except ValueError:
                continue
            items.append({
                "title": html.unescape(title).strip(),
                "url": url,
                "date": date,
            })
    items.sort(key=lambda x: x["date"], reverse=True)
    print(f"  got {len(items)} items")
    return items[:MAX_ITEMS]


def pdf_text(url: str) -> str:
    """Extract text from a PDF attachment if pypdf is available."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        req = urllib.request.Request(url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = resp.read()
        reader = PdfReader(io.BytesIO(data))
        pages = [(p.extract_text() or "").strip() for p in reader.pages]
        return "\n".join(p for p in pages if p)
    except Exception as e:
        print(f"  pdf extract failed {url}: {e}", file=sys.stderr)
        return ""


def add_full_text(item: dict) -> None:
    try:
        page = fetch(item["url"])
        parser = MainTextExtractor()
        parser.feed(page)
        text = parser.text()
        # Drop the repeated title / post-date header lines.
        lines = [ln for ln in text.splitlines()
                 if ln != item["title"] and not ln.startswith("Post Date")]
        text = "\n".join(lines).strip()
        files = []
        for href in FILE_RE.findall(page):
            file_url = urllib.parse.urljoin(BASE, href).replace("/index.php/", "/")
            if file_url not in files:
                files.append(file_url)
        for file_url in files:
            if file_url.lower().endswith(".pdf"):
                extracted = pdf_text(file_url)
                if extracted:
                    text += "\n\n【附件全文】\n" + extracted
            text += "\n\n附件：" + file_url
    except Exception as e:
        print(f"  full text failed {item['url']}: {e}", file=sys.stderr)
        text = ""
    item["content"] = text[:20000] or (
        f"全文抓取失败，请点击原文链接查看：{item['url']}")


def build_rss(items: list, output_path: str) -> None:
    now = format_datetime(datetime.now(timezone(timedelta(hours=6, minutes=30))))
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">',
        "<channel>",
        "<title>缅甸中央银行 News &amp; Announcements</title>",
        f"<link>{BASE}/news</link>",
        "<description>自动抓取缅甸中央银行新闻与公告，包含全文</description>",
        "<language>en</language>",
        f"<lastBuildDate>{now}</lastBuildDate>",
    ]
    for item in items:
        body_html = "<br/>".join(escape(ln) for ln in item["content"].splitlines())
        out += [
            "<item>",
            f"<title>{escape(item['title'])}</title>",
            f"<link>{escape(item['url'])}</link>",
            f'<guid isPermaLink="true">{escape(item["url"])}</guid>',
            f"<pubDate>{format_datetime(item['date'])}</pubDate>",
            f"<description>{escape(item['content'][:300])}</description>",
            f"<content:encoded><![CDATA[{body_html}]]></content:encoded>",
            "</item>",
        ]
    out += ["</channel>", "</rss>", ""]
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print(f"RSS generated at {output_path} with {len(items)} items.")


def main() -> int:
    try:
        items = scrape_list()
    except Exception as e:
        print(f"Error scraping list: {e}", file=sys.stderr)
        return 1
    if not items:
        print("No items scraped; refusing to overwrite feed.", file=sys.stderr)
        return 1
    for item in items:
        add_full_text(item)
    build_rss(items, "docs/rss.xml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
