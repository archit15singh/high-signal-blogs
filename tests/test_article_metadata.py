import json
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from scripts import article_metadata as meta
from scripts import article_store as store
from scripts.article_crawl import Article, parse_html, parse_xml
from scripts.article_score import DEFAULT_MODEL, DIMENSIONS, TEXT_FIELDS


class MetadataTests(TestCase):
    def test_metadata_batch_reuses_full_text_and_unchanged_scores(self):
        catalog = {"sources": [{"id": "blog", "name": "Engineering Blog", "rank": 1,
                                "category": "ai", "strength": "Evaluation"}],
                   "master": [{"id": "blog", "score": 93}]}
        calls = []

        def fake_model(batch, **_):
            self.assertTrue(all("text" not in row and "evidence" not in row for row in batch))
            calls.append(batch)
            return [{"id": row["id"], "priority": 76, "rationale": "Specific methodology."}
                    for row in batch], {}, None

        with TemporaryDirectory() as directory, closing(store.connect(Path(directory) / "store.db")) as db:
            with db:
                original = store.save_article(db, "blog", "https://example.org/original",
                                              Article("Original review", "Existing body", None), 1)
                store.save_scores(db, "full-v1", DEFAULT_MODEL, [
                    {"id": original, **dict.fromkeys(DIMENSIONS, 4), **dict.fromkeys(TEXT_FIELDS, "Original notes")}
                ], 1)
                store.save_article(db, "blog", "https://example.org/unreviewed",
                                   Article("Existing article", "Private body excluded", None), 2)
                meta.record_metadata(db, "blog", "https://example.org/new",
                                     meta.Metadata("New article", "2026-12-06", "Lee", "Short context.", ("evals",)), 3)
            meta.import_articles(db)
            opts = dict(model=DEFAULT_MODEL, sources={"blog"}, since=0, cap=30,
                        batch_size=30, timeout=10, binary="codex", scorer=fake_model)
            first, error = meta.run(db, catalog, "full-v1", **opts)
            self.assertIsNone(error)
            self.assertEqual((first["scored"], len(calls)), (2, 1))
            self.assertEqual(calls[0][0]["editorial_reputation"], 93)
            self.assertEqual(calls[0][0]["byline"], "Lee")
            cached, _ = meta.run(db, catalog, "full-v1", **opts)
            self.assertEqual(cached["model_calls"], 0)
            with db:
                meta.record_metadata(db, "blog", "https://example.org/new",
                                     meta.Metadata("New article", author="Updated byline"), 4)
            refreshed, _ = meta.run(db, catalog, "full-v1", **opts)
            self.assertEqual(refreshed["scored"], 1)
            snapshot = meta.export(db, catalog, dict(zip(DIMENSIONS, (25, 25, 15, 15, 15, 5))),
                                   "full-v1", DEFAULT_MODEL, str)
            self.assertEqual(len(snapshot["articles"]), 3)
            self.assertEqual(snapshot["articles"][0]["score_basis"], "full-text")
            self.assertEqual(snapshot["articles"][0]["evidence"], "Original notes")
            self.assertEqual(snapshot["metadata_pending"], 0)

    def test_metadata_crawl_uses_feed_and_page_fields(self):
        base = "https://example.org/blog/"
        feed = b"""<feed><entry><title>Practice and evaluation</title><link href="post"/>
        <author><name>Lee</name></author><category term="Testing"/>
        <summary>Small controlled trials</summary></entry></feed>"""
        captured = {}
        parse_xml(feed, base, base, captured)
        self.assertEqual(captured[base + "post"],
                         meta.Metadata("Practice and evaluation", None, "Lee", "Small controlled trials", ("Testing",)))
        page = b"""<html><head><meta property="og:title" content="Practice and evaluation">
        <meta property="article:published_time" content="2026-12-06">
        <meta name="description" content="An evaluation practice"></head>
        <body>Body that should not be extracted</body></html>"""
        with patch("scripts.article_crawl.trafilatura.bare_extraction", side_effect=AssertionError):
            result = parse_html(page, base + "post", base, "article", metadata_only=True)
        self.assertEqual(result.metadata[base + "post"].summary, "An evaluation practice")
        self.assertIsNone(result.article)

    def test_batch_uses_compact_ids_and_restores_persistent_fingerprints(self):
        def run(data, schema, decode, **_):
            self.assertEqual(data, [{"id": "1", "title": "One"}])
            return decode(json.dumps({"articles": [
                {"id": "1", "priority": 75, "rationale": "Useful benchmarks"}
            ]})), {}, None

        with patch("scripts.article_metadata.run_codex", side_effect=run):
            rows, _, error = meta.score_batch([{"id": "long-fingerprint", "title": "One"}])
        self.assertIsNone(error)
        self.assertEqual(rows[0]["id"], "long-fingerprint")

    def test_rejects_invalid_priority_or_incomplete_batch(self):
        for result in ([{"id": "item", "priority": 101, "rationale": "Invalid"}], []):
            with self.assertRaises(ValueError):
                meta.validate(json.dumps({"articles": result}), [{"id": "item"}])
