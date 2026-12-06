#!/usr/bin/env python3
"""Build a ranked reading snapshot from a curated set of public RSS/Atom feeds."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TOPICS = {
    "Evidence": r"\b(benchmark\w*|measurements?|experiments?|evaluations?|evals?|reproduc\w*)\b",
    "Production practice": r"\b(incidents?|migrations?|postmortems?|case study|lessons learned)\b",
    "Systems design": r"\b(architectur\w*|correctness|consensus|observability|systems? design|distributed systems?)\b",
    "Agent engineering": r"\b(agentic|harness\w*|agent memory|context engineering|inference)\b",
}
LOW_SIGNAL = r"\b(weekly roundup|weekly news|sponsored|register now|release notes)\b"
MAX_BYTES = 4 * 1024 * 1024


def canonical_url(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username:
        return ""
    query = sorted(
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in {"fbclid", "gclid"}
    )
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path or "/", urlencode(query), ""))


def clean_text(text):
    return " ".join(unescape(re.sub(r"<[^>]*>", " ", text)).split())


def timestamp(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
        except (TypeError, ValueError, OverflowError):
            return None
    if not date.tzinfo:
        date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone.utc)


def parse_feed(payload, feed_url):
    root = ET.fromstring(payload)
    for node in root.iter():
        node.tag = node.tag.rsplit("}", 1)[-1]
    if root.tag not in {"rss", "feed", "RDF"} or (root.tag == "rss" and root.find("channel") is None):
        raise ValueError("Expected RSS or Atom XML")
    for entry in root.findall("./channel/item") + root.findall("./item") + root.findall("./entry"):
        title = clean_text(entry.findtext("title", ""))
        raw_date = next((entry.findtext(key) for key in ("published", "pubDate", "date", "updated")
                         if entry.findtext(key)), "")
        date = timestamp(raw_date)
        raw_url = next((node.get("href") or node.text for node in entry.findall("link")
                        if node.get("rel", "alternate") == "alternate"
                        and (node.get("href") or node.text)), "")
        url = canonical_url(urljoin(feed_url, raw_url.strip())) if raw_url.strip() else ""
        if title and url and date:
            description = entry.findtext("summary") or entry.findtext("description", "")
            yield title, url, date, clean_text(description)


def fetch_feed(entry):
    source, url = entry
    try:
        request = Request(url, headers={"User-Agent": "HighSignalBlogs/1.0 (RSS reader)"})
        with urlopen(request, timeout=12) as response:
            payload = response.read(MAX_BYTES + 1)
            resolved_url = response.geturl()
        if len(payload) > MAX_BYTES:
            raise ValueError("Feed is larger than 4 MiB")
        return source, list(parse_feed(payload, resolved_url)), None
    except (OSError, ValueError, ET.ParseError) as error:
        return source, [], f"{source}: {error}"


def candidates(items, source, editorial_score, now, days):
    for title, url, date, description in items:
        age = now - date
        if age < -timedelta(hours=24) or age > timedelta(days=days):
            continue
        text = f"{title} {description}"
        reasons = [label for label, pattern in TOPICS.items() if re.search(pattern, text, re.I)]
        if not reasons or re.search(LOW_SIGNAL, title, re.I):
            continue
        freshness = max(0, 7 - age.days) if age.days >= 0 else 7
        yield dict(title=title, url=url, published=date.isoformat(), source=source,
                   score=editorial_score // 5 + freshness + len(reasons) * 5,
                   reasons=reasons)


def shortlist(articles, limit):
    urls, titles, selected = set(), [], []
    def ranking_key(article):
        published = datetime.fromisoformat(article["published"])
        return -article["score"], -published.timestamp(), article["url"]

    for article in sorted(articles, key=ranking_key):
        parts = urlsplit(article["url"])
        url_key = parts.netloc, parts.path.rstrip("/"), parts.query
        title_key = set(re.findall(r"[^\W_]+", article["title"].casefold()))
        duplicate_title = any(
            previous == title_key
            or (len(previous & title_key) >= 5 and len(previous & title_key) / len(previous | title_key) >= .8)
            for previous in titles
        )
        if url_key in urls or duplicate_title:
            continue
        urls.add(url_key)
        titles.append(title_key)
        selected.append(article)
        if len(selected) == limit:
            break
    return selected


def write_snapshot(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace the existing snapshot only after the new JSON is fully written.
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as temp:
        temporary_path = Path(temp.name)
        try:
            json.dump(snapshot, temp, ensure_ascii=False, indent=2)
            temp.write("\n")
            temp.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=30, help="publication window (default: 30)")
    parser.add_argument("--limit", type=int, default=15, help="maximum number of picks (default: 15)")
    parser.add_argument("--output", type=Path, default=ROOT / "data/digest.json")
    args = parser.parse_args()
    if min(args.days, args.limit) < 1:
        parser.error("--days and --limit must be positive")

    catalog = json.loads((ROOT / "data/catalog.json").read_text(encoding="utf-8"))
    feeds = json.loads((ROOT / "data/feeds.json").read_text(encoding="utf-8"))
    names = {source["id"]: source["name"] for source in catalog["sources"]}
    scores = {entry["id"]: entry["score"] for entry in catalog["master"]}
    now = datetime.now(timezone.utc)
    articles, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for source, items, error in pool.map(fetch_feed, feeds.items()):
            if error:
                errors.append(error)
                print(error, file=sys.stderr)
                continue
            articles.extend(candidates(items, names[source], scores.get(source, 80), now, args.days))

    if len(errors) == len(feeds):
        print("No feeds succeeded. The previous snapshot was preserved.", file=sys.stderr)
        return 1

    snapshot = dict(generated_at=now.isoformat(), days=args.days, feeds_total=len(feeds),
                    feeds_ok=len(feeds) - len(errors), errors=errors, articles=shortlist(articles, args.limit))
    write_snapshot(args.output, snapshot)
    print(f"Wrote {len(snapshot['articles'])} picks from {snapshot['feeds_ok']}/{len(feeds)} feeds to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
