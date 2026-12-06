"""Discover public HTML articles from feeds, sitemaps, and publisher archives."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import gzip
import io
import ipaddress
import json
import re
import socket
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser
import xml.etree.ElementTree as ET

from lxml import etree, html
import trafilatura

from scripts import article_store as store
from scripts.article_metadata import Metadata, record_metadata
from scripts.digest import MAX_BYTES, canonical_url, clean_text, timestamp

AGENT = "HighSignalBlogs/2.0"
WEEK = 7 * 24 * 3600
LIST_PATH = re.compile(r"(?:^|/)(?:(?:archives?|category|categories|articles?|posts?|blog|engineering|research|essays|writing|analyses)|page/\d+)/?$", re.I)
DATED_PATH = re.compile(r"(?:^|/)(?:19|20)\d{2}(?:[-/]|$)")
ARTICLE_PATH = re.compile(r"(?:^|/)(?:blog|blogs|engineering|research|articles?|posts?|essays|writing|archives?|analyses|security-labs)/[^/]", re.I)
SKIP_PATH = re.compile(r"(?:^|/)(?:tags?|topics?|authors?|users?|glossary|signin|careers?|jobs?|docs?|assets?|login|signup|subscribe|privacy|terms|events|shop|contact|about|speaking|services|login|newsletter)(?:/|$)|\.(?:pdf|jpg|jpeg|gif|png|svg|zip|mp[34]|webp|css|js)$", re.I)
http_lock = Lock()
next_request = defaultdict(float)


@dataclass(frozen=True)
class Article:
    title: str
    text: str
    published: str | None


@dataclass
class Page:
    url: str
    links: dict = field(default_factory=dict)
    article: Article | None = None
    status: str = "checked"
    error: str | None = None
    etag: str | None = None
    modified: str | None = None
    dates: dict = field(default_factory=dict)
    metadata: dict = field(default_factory=dict)


def hostname(url):
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def same_site(url, seed):
    return bool(hostname(url) and hostname(url) == hostname(seed))


def cleaned_url(base, target):
    if not target.strip():
        return ""
    try:
        result = canonical_url(urljoin(base, target.strip()))
        parts = urlsplit(result)
        if (parts.scheme, parts.port) in {("https", 443), ("http", 80)}:
            return urlunsplit((parts.scheme, parts.netloc.rsplit(":", 1)[0], parts.path, parts.query, ""))
        return result
    except ValueError:
        return ""


def public_url(url):
    parts = urlsplit(url)
    if not canonical_url(url) or parts.port not in {None, 80, 443}:
        raise ValueError("Only public HTTP(S) pages are supported")
    answers = socket.getaddrinfo(parts.hostname, parts.port or 443, type=socket.SOCK_STREAM)
    if not answers or any(not ipaddress.ip_address(answer[4][0]).is_global for answer in answers):
        raise ValueError("Publisher URL must resolve to a public address")


class PublicRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, validators=None):
    public_url(url)
    with http_lock:
        host = hostname(url)
        now = time.monotonic()
        start = max(now, next_request[host])
        next_request[host] = start + .5
    time.sleep(max(0, start - now))
    headers = {"User-Agent": AGENT}
    if validators:
        if validators["etag"]:
            headers["If-None-Match"] = validators["etag"]
        if validators["modified"]:
            headers["If-Modified-Since"] = validators["modified"]
    request = Request(url, headers=headers)
    try:
        with build_opener(PublicRedirects).open(request, timeout=10) as response:
            payload = response.read(MAX_BYTES + 1)
            if len(payload) > MAX_BYTES:
                raise ValueError("Publisher response exceeds 4 MiB")
            return response.geturl(), payload, response.headers
    except HTTPError as error:
        if error.code == 304:
            return url, None, error.headers
        raise


class Robots:
    def __init__(self):
        self.cache = {}

    def get(self, url):
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        if root not in self.cache:
            parser = RobotFileParser()
            parser.set_url(root + "/robots.txt")
            try:
                _, payload, _ = fetch(parser.url)
                parser.parse(payload.decode("utf-8", "replace").splitlines())
            except HTTPError as error:
                if error.code in {401, 403, 429} or error.code >= 500:
                    parser.disallow_all = True
                else:
                    parser.allow_all = True
            except (OSError, ValueError):
                parser.disallow_all = True
            self.cache[root] = parser
        return self.cache[root]


def scoped_path(url, seed):
    route = urlsplit(seed).path.rstrip("/")
    if not route or "." in route.rsplit("/", 1)[-1]:
        return True
    path = urlsplit(url).path
    return path == route or path.startswith(route + "/")


def link_kind(url, seed, explicit=False):
    path = urlsplit(url).path
    if SKIP_PATH.search(path) or not path.strip("/"):
        return None
    if DATED_PATH.search(path):
        return "candidate"
    if LIST_PATH.search(path) or re.search(r"(?:[?&])(?:page|paged|offset)=\d+", url):
        return "archive"
    if explicit or ARTICLE_PATH.search(path) or scoped_path(url, seed):
        return "candidate"
    return None


def parse_xml(payload, url, seed, metadata=None):
    if payload.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as archive:
            payload = archive.read(MAX_BYTES + 1)
        if len(payload) > MAX_BYTES:
            raise ValueError("Decompressed sitemap exceeds 4 MiB")
    tree = ET.fromstring(payload)
    for node in tree.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    links, dates = {}, {}
    if tree.tag == "sitemapindex":
        for entry in tree.findall("./sitemap/loc"):
            target = cleaned_url(url, entry.text or "")
            if target and (same_site(target, seed) or same_site(target, url)):
                if not re.search(r"(?:tag|author|product|event|categor|topic)[-_]?sitemap", target, re.I):
                    links[target] = "sitemap"
    elif tree.tag == "urlset":
        for entry in tree.findall("./url/loc"):
            target = cleaned_url(url, entry.text or "")
            if same_site(target, seed) and (kind := link_kind(target, seed)):
                links[target] = kind
    elif tree.tag in {"rss", "feed", "RDF"}:
        for entry in tree.findall("./channel/item") + tree.findall("./item") + tree.findall("./entry"):
            for node in entry.findall("link"):
                if node.get("rel", "alternate") == "alternate":
                    target = cleaned_url(url, node.get("href") or node.text or "")
                    if same_site(target, seed) and not SKIP_PATH.search(urlsplit(target).path):
                        links[target] = "article"
                        raw_date = next((entry.findtext(key) for key in ("published", "pubDate", "date")
                                         if entry.findtext(key)), "")
                        if date := timestamp(raw_date):
                            dates[target] = date.date().isoformat()
                        if metadata is not None:
                            title = clean_text(entry.findtext("title") or "")
                            summary = clean_text(entry.findtext("summary") or entry.findtext("description") or "")
                            author = (entry.findtext("author/name") or entry.findtext("creator")
                                      or entry.findtext("author"))
                            tags = tuple(node.get("term") or node.text or "" for node in entry.findall("category"))
                            if title:
                                metadata[target] = Metadata(title, dates.get(target), author, summary, tags)
                        break
        for node in tree.findall("link") + tree.findall("./channel/link"):
            if node.get("rel") == "next" and node.get("href"):
                target = cleaned_url(url, node.get("href"))
                if same_site(target, url):
                    links[target] = "feed"
    else:
        raise ValueError("Publisher returned an unsupported XML document")
    return links, dates


def html_metadata(tree):
    def values(*keys):
        return [node.get("content") for node in tree.xpath("//head/meta[@content]")
                if (node.get("name") or node.get("property")) in keys]

    title = next(iter(values("og:title", "twitter:title", "citation_title")), None)
    title = title or next(iter(tree.xpath("//article//h1/text() | //head/title/text()")), None)
    if not title:
        return None
    date = next(iter(values("article:published_time", "citation_publication_date")), None)
    author = ", ".join(values("author", "citation_author")) or None
    summary = next(iter(values("og:description", "description")), None)
    tags = tuple(values("article:tag"))
    return Metadata(title, date, author, summary, tags)


def parse_html(payload, url, seed, kind, *, metadata_only=False):
    tree = html.fromstring(payload)
    path = urlsplit(url).path
    if kind in {"article", "candidate"} and SKIP_PATH.search(path):
        return Page(url)
    typed_article = bool(tree.xpath(
        '//meta[@property="og:type" and @content="article"] | //article[.//h1]'
        '| //meta[@property="article:published_time"] | //meta[@name="citation_title"]'
        '| //script[@type="application/ld+json" and (contains(., "BlogPosting") or contains(., "NewsArticle"))]'
    ))
    canonical = tree.xpath('//link[@rel="canonical"]/@href')
    primary = cleaned_url(url, canonical[0]) if canonical else url
    if not same_site(primary, url):
        primary = url
    if kind == "candidate" and primary.rstrip("/") == seed.rstrip("/"):
        return Page(url)
    if kind == "article" or (kind == "candidate" and (typed_article or DATED_PATH.search(path))):
        if metadata_only:
            item = html_metadata(tree)
            if item:
                return Page(primary, metadata={primary: item})
            return Page(url, status="error", error="Article title unavailable")
        metadata = tree.xpath('//script[@type="application/ld+json"]/text()')
        if any(re.search(r'"isAccessibleForFree"\s*:\s*(?:false|"false")', value, re.I) for value in metadata):
            return Page(url, status="error", error="Publisher marked the article as subscriber-only")
        record = trafilatura.bare_extraction(payload, url=url, favor_precision=True, with_metadata=True,
                                             include_comments=False)
        if record and record.text and record.title:
            body = " ".join(record.text.split())
            if len(body.split()) < 500 and re.search(
                r"this (?:post|article) is (?:for (?:paid|paying) subscribers|subscriber.only)"
                r"|to (?:continue|read the full (?:post|article)),? (?:please )?subscribe"
                r"|this content is (?:available |exclusive )?(?:to|for) (?:plus |paying |paid )?subscribers",
                body, re.I,
            ):
                return Page(url, status="error", error="Readable text is restricted to subscribers")
            if len(body.split()) >= 40:
                return Page(primary, article=Article(" ".join(record.title.split()), body, record.date))
        if kind == "article" or typed_article:
            return Page(url, status="error", error="Readable article body or title unavailable")
    links = {}
    for node in tree.xpath('//link[@rel="alternate"][@href]'):
        if node.get("type") in {"application/rss+xml", "application/atom+xml"}:
            target = cleaned_url(url, node.get("href"))
            if target:
                links[target] = "feed"
    if kind in {"seed", "archive"}:
        for node in tree.xpath('//a[@href] | //link[@rel="next"][@href]'):
            target = cleaned_url(url, node.get("href"))
            if not same_site(target, url) or target == primary:
                continue
            relation = node.get("rel", "").split()
            label = " ".join(node.text_content().split()).casefold()
            is_listing = {"next", "prev"}.intersection(relation) or label in {
                "archive", "archives", "all posts", "older posts", "older", "next", "more posts", "blog",
            }
            if is_listing and not SKIP_PATH.search(urlsplit(target).path):
                links[target] = "archive"
            elif inferred := link_kind(target, seed, explicit=bool(node.xpath("ancestor::article"))):
                links.setdefault(target, inferred)
    return Page(primary, links)


def crawl_page(row, source, robots, *, metadata_only=False):
    url, kind = row["url"], row["kind"]
    try:
        policy = robots.get(url)
        if not policy.can_fetch(AGENT, url):
            return Page(url, status="blocked", error="Publisher robots policy restricted this URL")
        current, payload, headers = fetch(url, row)
        current = cleaned_url(url, current)
        if payload is None:
            return Page(current, status="not_modified")
        if kind in {"feed", "sitemap"} or payload.lstrip().startswith((b"<?xml", b"<rss", b"<feed")):
            metadata = {} if metadata_only else None
            links, dates = parse_xml(payload, current, source["url"], metadata)
            result = Page(current, links, dates=dates, metadata=metadata or {})
        else:
            result = parse_html(payload, current, source["url"], kind, metadata_only=metadata_only)
        if kind == "seed":
            parts = urlsplit(current)
            advertised = robots.get(current).site_maps() or [f"{parts.scheme}://{parts.netloc}/sitemap.xml"]
            for target in advertised:
                if same_site(target, current):
                    result.links.setdefault(target, "sitemap")
        result.etag = headers.get("ETag")
        result.modified = headers.get("Last-Modified")
        return result
    except (OSError, ValueError, ET.ParseError, etree.LxmlError, EOFError) as error:
        return Page(url, status="error", error=f"{type(error).__name__}: {error}"[:300])


def harvest(db, sources, configured_feeds, pages_per_source, force, now, *, metadata_only=False):
    sources = {source["id"]: source for source in sources}
    policies = {key: Robots() for key in sources}
    visited = {key: set() for key in sources}
    with db:
        for key, source in sources.items():
            seeds = [(cleaned_url(source["url"], source["url"]), "seed")]
            if key in configured_feeds:
                seeds.append((configured_feeds[key], "feed"))
            store.enqueue(db, key, seeds)
            if force:
                db.execute("UPDATE pages SET due = 0 WHERE source = ?", (key,))
    total = defaultdict(int)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for slot in range(pages_per_source):
            rows = []
            for key in sources:
                rows.extend(store.due_pages(db, key, now, 1, visited[key], archive_turn=slot % 3 == 2))
            if not rows:
                break
            crawl_options = {"metadata_only": True} if metadata_only else {}
            futures = [pool.submit(crawl_page, row, sources[row["source"]], policies[row["source"]], **crawl_options)
                       for row in rows]
            for row, future in zip(rows, futures):
                key = row["source"]
                visited[key].add(row["url"])
                result = future.result()
                with db:
                    store.enqueue(db, key, result.links.items(), result.dates)
                    kind = row["kind"]
                    for url, item in result.metadata.items():
                        if url == result.url and kind in {"candidate", "article"}:
                            # Feed fields are the stable first choice. Pages can fill gaps.
                            existing = db.execute("SELECT * FROM article_metadata WHERE source=? AND url=?",
                                                  (key, url)).fetchone()
                            if existing:
                                item = Metadata(existing["title"] or item.title,
                                                existing["published"] or item.published,
                                                existing["author"] or item.author,
                                                existing["summary"] or item.summary,
                                                tuple(json.loads(existing["tags"])) if existing["tags"] else item.tags)
                            kind = "article"
                        record_metadata(db, key, url, item, now)
                    if result.article:
                        article = result.article
                        if row["published"]:
                            article = Article(article.title, article.text, row["published"])
                        store.save_article(db, key, result.url, article, now)
                        kind = "article"
                    if result.status in {"error", "blocked"}:
                        delay = WEEK
                        etag, modified = None, None
                    else:
                        delay = WEEK * (4 if kind in {"article", "candidate", "sitemap"} else 1)
                        if kind == "article":
                            stored = db.execute("SELECT published FROM articles WHERE source = ? AND url = ?",
                                                (key, result.url)).fetchone()
                            if stored and stored["published"]:
                                try:
                                    published = datetime.fromisoformat(stored["published"]).replace(tzinfo=timezone.utc)
                                    if now - published.timestamp() < WEEK * 4:
                                        delay = WEEK
                                except ValueError:
                                    pass
                        etag, modified = result.etag, result.modified
                        if result.status == "not_modified":
                            etag, modified = row["etag"], row["modified"]
                    db.execute("""
                        UPDATE pages SET kind = ?, due = ?, checked = ?, etag = ?, modified = ?, status = ?, error = ?
                        WHERE source = ? AND url = ?
                    """, (kind, now + delay, now, etag, modified, result.status, result.error, key, row["url"]))
                total[result.status] += 1
    return dict(total)
