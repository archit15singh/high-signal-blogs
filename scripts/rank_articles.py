"""Discover, incrementally score, and export articles from the blog catalog."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys
import time

from scripts import article_metadata as metadata
from scripts import article_store as store
from scripts.article_crawl import harvest
from scripts.article_score import DEFAULT_MODEL, rubric, score_pending
from scripts.digest import ROOT, write_snapshot


def iso_time(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def main():
    default_state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=default_state / "high-signal-blogs/articles.sqlite3")
    parser.add_argument("--output", type=Path, default=ROOT / "data/article-index.json")
    parser.add_argument("--source", action="append", help="catalog source ID; repeat to limit the run")
    parser.add_argument("--pages-per-source", type=int, default=8)
    parser.add_argument("--max-articles", metavar="N", type=int, default=0,
                        help="cap on newly submitted articles; zero only crawls and exports")
    parser.add_argument("--full-text", action="store_true", help="explicitly opt into full-text scoring")
    parser.add_argument("--batch-size", type=int, help="default: 30 for metadata or 5 for full text")
    parser.add_argument("--codex-timeout", type=int, default=180)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--codex", default="codex", help="Codex CLI executable")
    parser.add_argument("--refresh", action="store_true",
                        help="score discoveries and edits after the first refresh began; skip older backlog")
    parser.add_argument("--skip-crawl", action="store_true", help="resume scoring or export stored results")
    parser.add_argument("--recheck", action="store_true", help="make known pages eligible before their next due date")
    args = parser.parse_args()
    batch_limit = 10 if args.full_text else 60
    batch_size = args.batch_size if args.batch_size is not None else (5 if args.full_text else 30)
    if args.pages_per_source < 1 or args.max_articles < 0 or not 1 <= batch_size <= batch_limit or args.codex_timeout < 1:
        parser.error(f"Expected positive page and timeout limits, batch size 1–{batch_limit}, and a nonnegative article cap")
    catalog = json.loads((ROOT / "data/catalog.json").read_text(encoding="utf-8"))
    configured_feeds = json.loads((ROOT / "data/feeds.json").read_text(encoding="utf-8"))
    known_sources = {source["id"]: source for source in catalog["sources"]}
    source_ids = list(dict.fromkeys(args.source or known_sources))
    if unknown := set(source_ids) - known_sources.keys():
        parser.error(f"Unknown source IDs: {', '.join(sorted(unknown))}")
    banner, weights, version = rubric(catalog)
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with args.db.with_suffix(args.db.suffix + ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another article index run is using this database.", file=sys.stderr)
            return 1
        with closing(store.connect(args.db)) as db:
            now = time.time()
            since = store.refresh_baseline(db, now) if args.refresh else 0
            if not args.full_text:
                metadata.import_articles(db)
            crawl = {} if args.skip_crawl else harvest(db, [known_sources[key] for key in source_ids],
                                                       configured_feeds, args.pages_per_source,
                                                       args.recheck, now, metadata_only=not args.full_text)
            print(json.dumps({"crawl": crawl, "scoring": "full-text" if args.full_text else "metadata"}), flush=True)
            if args.full_text:
                summary, error = score_pending(db, model=args.model, version=version, instructions=banner,
                                               sources=source_ids, cap=args.max_articles, batch_size=batch_size,
                                               timeout=args.codex_timeout, binary=args.codex, changed_since=since)
                snapshot = store.export(db, catalog, weights, version, args.model, time.time(), iso_time)
            else:
                summary, error = metadata.run(db, catalog, version, model=args.model, sources=set(source_ids),
                                              since=since, cap=args.max_articles, batch_size=batch_size,
                                              timeout=args.codex_timeout, binary=args.codex)
                snapshot = metadata.export(db, catalog, weights, version, args.model, iso_time)
                summary["metadata_pending"] = snapshot["metadata_pending"]
            write_snapshot(args.output, snapshot)
            print(json.dumps({**summary, "ranked_total": len(snapshot["articles"]),
                              "output": str(args.output)}, sort_keys=True))
    if error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
