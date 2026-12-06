import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import article_store as store
from scripts.article_crawl import Article, Page, WEEK, harvest, parse_html, parse_xml
from scripts.article_score import DIMENSIONS, TEXT_FIELDS, score_pending, validate


def model_result(row):
    return {"id": row["hash"], **dict.fromkeys(DIMENSIONS, 4), **dict.fromkeys(TEXT_FIELDS, "Example.")}


class ArticlePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "index.sqlite3"
        self.db = store.connect(self.path)
        self.addCleanup(self.db.close)
        self.calls = []
        self.sources = [{"id": "one", "name": "One", "url": "https://one.example/blog/"}]
        self.base = self.sources[0]["url"]

    def score(self, cap=20, batch_size=5, fail=False, changed_since=0):
        def scorer(batch, **_):
            self.calls.append([row["hash"] for row in batch])
            if fail and len(self.calls) == 2:
                return None, {"input_tokens": 10}, "Timed out"
            return [model_result(row) for row in batch], {"input_tokens": 10}, None

        return score_pending(self.db, model="fixture-model", version="test-v1", instructions="",
                             sources=["one"], cap=cap, batch_size=batch_size, timeout=10, scorer=scorer,
                             changed_since=changed_since)

    def test_next_refresh_scores_only_the_edited_version_and_new_body(self):
        contents = {"one": "Original body", "two": "Second body"}
        fetched = []

        def publisher(row, _source, _robots):
            fetched.append(row["url"])
            if row["kind"] == "seed":
                return Page(self.base, {self.base + slug: "article" for slug in contents}, etag="archive")
            slug = row["url"].split("/")[-1]
            return Page(row["url"], article=Article(slug, contents[slug], "2026-12-06"), etag=slug)

        with patch("scripts.article_crawl.crawl_page", side_effect=publisher):
            now = 1_796_544_000
            harvest(self.db, self.sources, {}, 8, False, now)
            first, _ = self.score()
            self.assertEqual((first["scored"], first["model_calls"]), (2, 1))

            harvest(self.db, self.sources, {}, 8, True, now)
            unchanged, _ = self.score()
            self.assertEqual((unchanged["scored"], unchanged["model_calls"]), (0, 0))

            self.db.close()
            self.db = store.connect(self.path)
            try:
                contents.update(one="Material edit to the original", three="New body",
                                mirror="Second body")
                harvest(self.db, self.sources, {}, 8, False, now + WEEK + 1)
                refreshed, _ = self.score()
                self.assertEqual((refreshed["scored"], refreshed["model_calls"]), (2, 1))
                expected = {store.content_hash(contents[key]) for key in ("one", "three")}
                self.assertEqual(set(self.calls[-1]), expected)
                self.assertIn(self.base + "three", fetched)
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM scores").fetchone()[0], 4)
                snapshot = store.export(self.db, {"sources": [{**self.sources[0], "category": "ai"}]},
                                        dict(zip(DIMENSIONS, (25, 25, 15, 15, 15, 5))),
                                        "test-v1", "fixture-model", now, str)
                self.assertEqual(len(snapshot["articles"]), 3)
                self.assertEqual({item["score"] for item in snapshot["articles"]}, {80})
                self.assertIn(2, [len(item["publications"]) for item in snapshot["articles"]])
            finally:
                self.db.close()

    def test_batches_resume_after_failure_and_respect_cap(self):
        with self.db:
            for index in range(4):
                store.save_article(self.db, "one", f"{self.base}{index}",
                                   Article(f"Title {index}", f"Different content {index}", None), index)
        first, error = self.score(cap=3, batch_size=2, fail=True)
        self.assertEqual((first["scored"], first["model_calls"], first["input_tokens"]), (2, 2, 20))
        self.assertEqual(error, "Timed out")
        retry, _ = self.score(cap=1)
        self.assertEqual((retry["scored"], retry["model_calls"]), (1, 1))
        final, _ = self.score()
        self.assertEqual((final["scored"], final["model_calls"]), (1, 1))
        self.assertFalse(set(self.calls[0]) & set(self.calls[2]))

    def test_refresh_carries_new_work_without_drawing_from_the_backfill(self):
        with self.db:
            store.save_article(self.db, "one", self.base + "archived",
                               Article("Archived item", "Still unscored from backfill", None), 1)
            store.save_article(self.db, "one", self.base + "edited",
                               Article("Old original", "A previously discovered version", None), 2)
        since = store.refresh_baseline(self.db, 10)
        with self.db:
            store.save_article(self.db, "one", self.base + "edited",
                               Article("Edited", "A material edit", None), 11)
            store.save_article(self.db, "one", self.base + "new",
                               Article("New", "An article first seen by the refresh", None), 11)
        first, _ = self.score(cap=1, changed_since=since)
        self.assertEqual(first["scored"], 1)
        self.assertEqual(store.refresh_baseline(self.db, 20), 10)
        second, _ = self.score(changed_since=since)
        self.assertEqual(second["scored"], 1)
        replay, _ = self.score(changed_since=since)
        self.assertEqual(replay["model_calls"], 0)
        backfill, _ = self.score()
        self.assertEqual(backfill["scored"], 1)
        self.assertEqual(self.calls[-1], [store.content_hash("Still unscored from backfill")])

    def test_feed_promotes_archive_candidates_and_prefers_recent_posts(self):
        with self.db:
            store.enqueue(self.db, "one", [(self.base + "first", "candidate")])
            store.enqueue(self.db, "one", [(self.base + "first", "article"), (self.base + "second", "article")],
                          {self.base + "first": "2026-11-01", self.base + "second": "2026-12-01"})
        pages = store.due_pages(self.db, "one", 1, 2, set())
        self.assertEqual([row["kind"] for row in pages], ["article", "article"])
        self.assertEqual(pages[0]["url"], self.base + "second")

    def test_output_validation_rejects_invented_and_out_of_range_scores(self):
        batch = [{"hash": "known"}]
        with self.assertRaises(ValueError):
            validate(json.dumps({"articles": [model_result({"hash": "fabricated"})]}), batch)
        with self.assertRaises(ValueError):
            validate(json.dumps({"articles": [dict(model_result(batch[0]), depth=6)]}), batch)


class DiscoveryTests(unittest.TestCase):
    def test_site_archive_feed_and_gzipped_sitemap(self):
        base = "https://one.example/blog/"
        archive = b"""<html><head><link rel="alternate" type="application/atom+xml" href="/atom.xml">
        <link rel="next" href="/blog/page/2/"></head>
        <body><article><h2><a href="/blog/an-actual-post">A post</a></h2></article>
        <a href="https://external.example/advertisement">Ad</a></body></html>"""
        listing = parse_html(archive, base, base, "seed")
        self.assertEqual(listing.links, {
            "https://one.example/atom.xml": "feed", base + "page/2/": "archive",
            base + "an-actual-post": "candidate",
        })
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
        <link rel="self" href="/atom.xml"/><link href="/blog/an-actual-post?utm_source=feed"/>
        <published>2026-12-01T00:00:00Z</published></entry></feed>"""
        links, dates = parse_xml(atom, base, base)
        self.assertEqual(links[base + "an-actual-post"], "article")
        self.assertEqual(dates[base + "an-actual-post"], "2026-12-01")
        sitemap = gzip.compress(b"""<urlset><url><loc>https://one.example/blog/old-post</loc>
                   </url><url><loc>https://external.example/bad</loc></url></urlset>""")
        self.assertEqual(parse_xml(sitemap, base, base)[0], {base + "old-post": "candidate"})

    def test_full_page_extraction_excludes_menu_and_comments(self):
        passage = (
            "The experiment varied cache eviction thresholds while holding request concurrency constant. "
            "Each run replayed the same traffic trace and recorded its tail latency and hit ratio. "
            "The results show that the average hit ratio hides a failure mode during bursts. "
        )
        html = f"""<html><head><title>Cache eviction under load</title>
        <meta property="og:type" content="article"></head><body>
        <nav>Unrelated menu item</nav><article><h1>Cache eviction under load</h1>
        <p>{passage}</p><p>{passage}</p><p>{passage}</p></article>
        <footer>A footer promotion</footer></body></html>"""
        url = "https://example.org/blog/eviction"
        page = parse_html(html.encode(), url, "https://example.org/blog/", "article")
        self.assertEqual(page.article.title, "Cache eviction under load")
        self.assertIn("holding request concurrency constant", page.article.text)
        self.assertNotIn("Unrelated menu item", page.article.text)
