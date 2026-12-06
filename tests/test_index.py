import json
import unittest

from scripts.digest import ROOT


class CatalogTests(unittest.TestCase):
    def test_catalog_references_and_ranks(self):
        catalog = json.loads((ROOT / "data/catalog.json").read_text(encoding="utf-8"))
        feeds = json.loads((ROOT / "data/feeds.json").read_text(encoding="utf-8"))
        sources = {source["id"]: source for source in catalog["sources"]}
        categories = {entry["id"] for entry in catalog["categories"]}
        self.assertEqual(len(catalog["sources"]), len(sources))
        self.assertTrue({source["category"] for source in sources.values()} <= categories)
        for category in categories:
            ranks = sorted(source["rank"] for source in sources.values() if source["category"] == category)
            self.assertEqual(ranks, list(range(1, len(ranks) + 1)))
        master = [entry["id"] for entry in catalog["master"]]
        self.assertEqual(len(master), 30)
        self.assertEqual(len(set(master)), 30)
        self.assertTrue(set(master) <= sources.keys())
        scores = [entry["score"] for entry in catalog["master"]]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertTrue(all(0 <= score <= 100 for score in scores))
        portfolio = catalog["portfolio"]
        picks = [source for group in portfolio for source in group["sources"]]
        self.assertEqual(len(picks), 12)
        self.assertEqual(len(set(picks)), 12)
        self.assertEqual(sum(group["share"] for group in portfolio), 100)
        for group in portfolio:
            self.assertTrue(all(sources[key]["category"] == group["category"] for key in group["sources"]))
        self.assertEqual(sum(entry["weight"] for entry in catalog["methodology"]), 100)
        self.assertTrue(feeds.keys() <= sources.keys())
        self.assertTrue(all(url.startswith("https://") for url in feeds.values()))
        self.assertTrue(all(key in sources for cluster in catalog["clusters"] for key in cluster["sources"]))
