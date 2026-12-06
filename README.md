# High-Signal Blogs

A reading index that ranks individual articles from 99 blogs across seven categories. Headless Codex scores article text against an editorial rubric. A local SQLite database tracks discovery and scoring so subsequent runs can reuse scores.

The site includes the [ranked pilot articles](data/article-pilot.json), the searchable blog directory, the 12-source reading portfolio, the discovery directories, and the reading-to-experiment prompts. The pilot ranked one article per category in one Codex call (30,876 input tokens and 1,399 output tokens). A replay returned the same ranking with zero model calls. A separate discovery pass attempted all 99 publishers and recorded 276 successful page checks and 16 failures. The bundled scores cover the seven pilot articles.

## Browse locally

```sh
git clone https://github.com/archit15singh/high-signal-blogs.git
cd high-signal-blogs
python3 -m http.server 8000 --bind 127.0.0.1
```

Open <http://127.0.0.1:8000>. The article view supports search, category filters, the articles discovered in the seven days before the snapshot, and a per-publication coverage report. A generated local snapshot takes precedence over the bundled pilot.

## Build and refresh the article index

Use Python 3.10+ and an authenticated Codex CLI. The pilot used `gpt-6-luna` with low reasoning effort. Model access depends on the account used by the runner.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
codex login status

# Discover URLs, extract text, and export current coverage with zero model calls.
.venv/bin/python -m scripts.rank_articles

# Score up to seven queued articles, then refresh the website snapshot.
.venv/bin/python -m scripts.rank_articles --skip-crawl --max-articles 7
```

For the historical backfill, repeat the discovery command until the queue has been worked through. Increase `--pages-per-source` for a larger allowance per crawl and repeat `--source ID` to work on specific blogs. A scoring run processes up to the explicitly specified `--max-articles`. It stops on the first scoring error and retains scores from completed batches. Review the call and token counters before raising that cap.

For a weekly refresh, use `--refresh` with both limits and **the same database**. The first refresh stores a baseline before fetching. Future refreshes can finish queued discoveries and changed articles since that baseline. Older unscored work stays in the backfill queue. For example, a seven-article weekly allowance would use:

```sh
.venv/bin/python -m scripts.rank_articles --refresh --pages-per-source 8 --max-articles 7
```

Run that command on a machine with Codex authentication. For macOS scheduling, use a LaunchAgent with the project directory as `WorkingDirectory`, absolute paths for Python and `--codex`, and a weekly `StartCalendarInterval`. The CLI writes a JSON run receipt to stdout. Retain the database at `~/.local/state/high-signal-blogs/articles.sqlite3` or pass an explicit `--db`. The export lives in `data/article-index.json`. Only the export belongs in a public deployment.

Use `--recheck` to make known URLs immediately eligible for a bounded pass. Old articles are normally revisited less often than feeds and archives. Use a run without `--refresh` to continue the historical backfill.

## How article discovery and scoring work

1. The crawler starts from each publisher’s catalog URL and configured feed, when available. It discovers advertised feeds, sitemaps, and archive links and saves the frontier across runs. It honors robots rules, uses HTTP validators where offered, and tracks unavailable pages. Coverage depends on the paths a publisher exposes. Paywalls, blocked pages, and JS-only archives can leave gaps.
2. The article extractor removes surrounding page text and normalizes whitespace. Scores are keyed by the text hash, rubric version, and chosen model. Matching text shares one score across URLs, with source links retained. New or changed text enters the queue. Very long articles use excerpts from the beginning, middle, and end.
3. Codex emits six anchored dimension scores and short notes on evidence and application. The Python runner validates every result and computes the weighted score. Changing the scoring prompt or model creates a distinct cache. The budget is a cap on articles submitted per invocation, with actual input, cached input, and output tokens reported by the CLI.

The older RSS digest is also available as a quick recent-post snapshot. Its [GitHub Actions workflow](https://github.com/archit15singh/high-signal-blogs/actions/workflows/digest.yml) produces a separate feed artifact.

## How rankings work

| Criterion | Weight |
| --- | ---: |
| Technical and intellectual depth | 25% |
| Practical applicability | 25% |
| Originality of insights | 15% |
| Evidence and empirical rigor | 15% |
| Long-term compounding value | 15% |
| Signal-to-noise ratio | 5% |

Category ranks, the first 15 overall ranks and their scores, and the reading allocation come from the original brief. Ranks 16–30 extend that brief with editorial judgments. Scores are heuristic summaries of the criteria above. Source quality, link availability, and publication frequency can change, and the rankings have no article-by-article audit behind them.

## Contribute

Edit [the catalog](data/catalog.json) to correct links, suggest sources, or refine the editorial rankings. Use the publisher’s own archive where possible. Add feeds to `data/feeds.json` using existing source IDs. Anthropic Engineering uses a [community-maintained feed](https://github.com/conoro/anthropic-engineering-rss-feed).

```sh
.venv/bin/python -m unittest discover -s tests -v
node --check app.js
```
