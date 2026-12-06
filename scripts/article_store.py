"""Persistent crawl frontier, article versions, scoring cache, and coverage."""
import hashlib
import json
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS pages (
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    kind TEXT NOT NULL,
    due REAL NOT NULL DEFAULT 0,
    checked REAL,
    etag TEXT,
    modified TEXT,
    status TEXT NOT NULL DEFAULT 'queued',
    error TEXT,
    published TEXT,
    PRIMARY KEY (source, url)
);
CREATE INDEX IF NOT EXISTS pages_due ON pages(source, due);
CREATE TABLE IF NOT EXISTS bodies (
    hash TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS articles (
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    published TEXT,
    hash TEXT NOT NULL REFERENCES bodies(hash),
    discovered REAL NOT NULL,
    changed REAL NOT NULL,
    PRIMARY KEY (source, url)
);
CREATE INDEX IF NOT EXISTS articles_hash ON articles(hash);
CREATE TABLE IF NOT EXISTS scores (
    hash TEXT NOT NULL REFERENCES bodies(hash),
    version TEXT NOT NULL,
    model TEXT NOT NULL,
    result TEXT NOT NULL,
    scored REAL NOT NULL,
    PRIMARY KEY (hash, version, model)
);
CREATE TABLE IF NOT EXISTS article_metadata (
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    published TEXT,
    author TEXT,
    summary TEXT,
    tags TEXT,
    discovered REAL NOT NULL,
    changed REAL NOT NULL,
    PRIMARY KEY (source, url)
);
CREATE TABLE IF NOT EXISTS metadata_scores (
    fingerprint TEXT NOT NULL,
    version TEXT NOT NULL,
    model TEXT NOT NULL,
    priority INTEGER NOT NULL,
    rationale TEXT NOT NULL,
    scored REAL NOT NULL,
    PRIMARY KEY (fingerprint, version, model)
);
CREATE TABLE IF NOT EXISTS settings (
    name TEXT PRIMARY KEY,
    value REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ranking_runs (
    id INTEGER PRIMARY KEY,
    model TEXT NOT NULL,
    version TEXT NOT NULL,
    started REAL NOT NULL,
    calls INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cached_input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0
);
"""

PRIORITY = {"seed": 0, "feed": 1, "article": 2, "archive": 3, "sitemap": 4, "candidate": 5}


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    if "published" not in {row["name"] for row in db.execute("PRAGMA table_info(pages)")}:
        with db:
            db.execute("ALTER TABLE pages ADD COLUMN published TEXT")
    return db


def enqueue(db, source, links, dates=None):
    dates = dates or {}
    db.executemany("""
        INSERT INTO pages (source, url, kind, published) VALUES (?, ?, ?, ?)
        ON CONFLICT (source, url) DO UPDATE SET
            kind = CASE WHEN excluded.kind = 'article' AND pages.kind IN ('candidate', 'archive')
                        THEN 'article' ELSE pages.kind END,
            due = CASE WHEN excluded.published > COALESCE(pages.published, '')
                            OR (excluded.kind = 'article' AND pages.kind IN ('candidate', 'archive'))
                       THEN 0 ELSE pages.due END,
            published = COALESCE(excluded.published, pages.published)
    """, ((source, url, kind, dates.get(url)) for url, kind in links))

def due_pages(db, source, now, limit, seen, archive_turn=False):
    rows = db.execute("""
        SELECT * FROM pages WHERE source = ? AND due <= ?
        ORDER BY due, url
    """, (source, now))
    eligible = (row for row in rows if row["url"] not in seen)

    def key(row):
        priority = PRIORITY[row["kind"]]
        if archive_turn and row["checked"] is None and row["kind"] in {"archive", "sitemap", "candidate"}:
            priority -= 4
        if row["checked"] is not None:
            return priority, True, row["due"], row["checked"], row["url"]
        day = (row["published"] or "").replace("-", "")
        return priority, False, -int(day or "0"), row["due"], row["url"]

    return sorted(eligible, key=key)[:limit]


def content_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def save_article(db, source, url, article, now):
    digest = content_hash(article.text)
    db.execute("INSERT OR IGNORE INTO bodies VALUES (?, ?, ?)", (digest, article.text, now))
    db.execute("""
        INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (source, url) DO UPDATE SET
            title = excluded.title,
            published = COALESCE(excluded.published, articles.published),
            hash = excluded.hash,
            changed = CASE WHEN excluded.hash <> articles.hash THEN excluded.changed ELSE articles.changed END
    """, (source, url, article.title, article.published, digest, now, now))
    return digest


def refresh_baseline(db, now):
    with db:
        db.execute("INSERT OR IGNORE INTO settings VALUES ('refresh_since', ?)", (now,))
    return db.execute("SELECT value FROM settings WHERE name = 'refresh_since'").fetchone()["value"]


def pending(db, version, model, source_ids, limit, changed_since=0):
    if not limit:
        return []
    source_filter = ", ".join("?" for _ in source_ids)
    return db.execute(f"""
        WITH choices AS (
            SELECT a.hash, a.title, a.source, a.published, a.discovered,
                   ROW_NUMBER() OVER (PARTITION BY a.hash ORDER BY a.discovered, a.url, a.source) AS copy
            FROM articles a
            LEFT JOIN scores s ON s.hash = a.hash AND s.version = ? AND s.model = ?
            WHERE s.hash IS NULL AND a.changed >= ? AND a.source IN ({source_filter})
        ), fair_queue AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY source ORDER BY published DESC, discovered, hash) AS position
            FROM choices WHERE copy = 1
        )
        SELECT fair_queue.*, bodies.text FROM fair_queue JOIN bodies USING (hash)
        ORDER BY position, source LIMIT ?
    """, (version, model, changed_since, *source_ids, limit)).fetchall()


def save_scores(db, version, model, rows, now):
    db.executemany("INSERT OR IGNORE INTO scores VALUES (?, ?, ?, ?, ?)", (
        (row["id"], version, model, json.dumps(row, ensure_ascii=False), now)
        for row in rows
    ))


def export(db, catalog, weights, version, model, now, format_time):
    scores = db.execute("""
        SELECT a.*, s.result, s.scored
        FROM articles a JOIN scores s ON a.hash = s.hash
        WHERE s.version = ? AND s.model = ?
        ORDER BY a.discovered, a.source, a.url
    """, (version, model))
    sources = {source["id"]: source for source in catalog["sources"]}
    articles = {}
    for row in scores:
        if row["source"] not in sources:
            continue
        source = sources[row["source"]]
        if row["hash"] not in articles:
            result = json.loads(row["result"])
            articles[row["hash"]] = {
                "title": row["title"], "url": row["url"], "source": source["name"],
                "categories": [], "publications": [], "published": row["published"],
                "discovered": format_time(row["discovered"]), "scored": format_time(row["scored"]),
                "score": round(sum(result[key] * weight for key, weight in weights.items()) / 5, 1),
                "dimensions": {key: result[key] for key in weights},
                "rationale": result["rationale"], "evidence": result["evidence"], "application": result["application"],
            }
        item = articles[row["hash"]]
        if source["category"] not in item["categories"]:
            item["categories"].append(source["category"])
        item["publications"].append({"name": source["name"], "url": row["url"]})
    ranked = sorted(articles.values(), key=lambda item: (-item["score"], item["title"].casefold(), item["url"]))
    coverage = {
        source["id"]: {"source": source["name"], "category": source["category"], "checked": 0,
                       "queued": 0, "failed": 0, "discovered": 0, "scored": 0}
        for source in catalog["sources"]
    }
    for row in db.execute("SELECT source, status, COUNT(*) AS count FROM pages GROUP BY source, status"):
        if row["source"] in coverage:
            key = {"queued": "queued", "error": "failed", "blocked": "failed"}.get(row["status"], "checked")
            coverage[row["source"]][key] += row["count"]
    for row in db.execute("""
        SELECT a.source, COUNT(*) AS discovered, COUNT(s.hash) AS scored
        FROM articles a LEFT JOIN scores s ON a.hash = s.hash AND s.version = ? AND s.model = ?
        GROUP BY a.source
    """, (version, model)):
        if row["source"] in coverage:
            coverage[row["source"]].update(discovered=row["discovered"], scored=row["scored"])
    return {"generated_at": format_time(now), "model": model, "rubric_version": version,
            "articles": ranked, "coverage": list(coverage.values())}
