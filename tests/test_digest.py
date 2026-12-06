from datetime import datetime, timezone
import unittest

from scripts.digest import candidates, parse_feed, shortlist


class DigestTests(unittest.TestCase):
    def test_rss_and_atom_entries_parse_to_same_article(self):
        rss = b"""<rss><channel><item><title>Evaluation &amp; practice</title>
          <link>https://example.com/posts/evals?utm_source=rss&amp;edition=2#heading</link>
          <pubDate>Sun, 06 Dec 2026 08:00:00 GMT</pubDate>
        </item></channel></rss>"""
        atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry>
          <title>Evaluation &amp; practice</title>
          <link rel="self" href="feed.xml"/><link href="/posts/evals?edition=2"/>
          <published>2026-12-06T08:00:00Z</published><updated>2026-12-07T08:00:00Z</updated>
        </entry></feed>"""
        expected = ("Evaluation & practice", "https://example.com/posts/evals?edition=2",
                    datetime(2026, 12, 6, 8, tzinfo=timezone.utc), "")
        for xml in (rss, atom):
            with self.subTest(xml=xml):
                self.assertEqual(list(parse_feed(xml, "https://example.com/feed.xml")), [expected])

    def test_non_article_entries_are_ignored(self):
        atom = b"""<feed><entry><title>Missing date</title><link href="/post"/></entry>
          <entry><title>Bad URL</title><link href="javascript:alert(1)"/>
          <updated>2026-12-06T08:00:00Z</updated></entry></feed>"""
        self.assertEqual(list(parse_feed(atom, "https://example.com/feed.xml")), [])

    def test_rank_filter_and_deduplicate_across_feeds(self):
        now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)
        items = [
            ("Evaluation of agent memory in production", "https://one.example/post", now, "Benchmarks"),
            ("Evaluation of agent memory in production!", "https://two.example/post", now, ""),
            ("Another evaluation", "http://one.example/post/", now, ""),
            ("Weekly roundup: evaluation", "https://one.example/news", now, ""),
            ("Article without a topic match", "https://one.example/other", now, ""),
            ("Our first experiment", "https://one.example/old", now.replace(month=10), ""),
            ("Migration and reliability", "https://one.example/migration", now, ""),
        ]
        rows = shortlist(candidates(items, "Example", 98, now, 30), 10)
        self.assertEqual([row["title"] for row in rows],
                         ["Evaluation of agent memory in production", "Migration and reliability"])
        self.assertTrue(rows[0]["reasons"])
