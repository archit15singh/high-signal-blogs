# High-Signal Blogs

A ranked reading index for software engineers interested in AI, systems, technical leadership, product strategy, and research. It favors original work, practitioner experience, reproducible experiments, and ideas that hold up over time.

- Browse **99 sources across seven categories**. Search by author, publication, or topic.
- Compare the overall **Top 15 and Top 30**, or browse the full directory by category rank.
- Start with a **12-source reading portfolio** and eight directories for discovering more writers.
- Generate a **reading digest** that filters and deduplicates recent posts and explains why each item surfaced.

## Run locally

The site and digest use Python 3.10+ and a browser. They have no package dependencies.

```sh
git clone https://github.com/archit15singh/high-signal-blogs.git
cd high-signal-blogs
python3 -m http.server 8000 --bind 127.0.0.1
```

Open <http://127.0.0.1:8000>. To populate the digest, run this from the project directory in another terminal and reload the page.

```sh
python3 scripts/digest.py --days 30 --limit 15
```

The [Reading digest workflow](https://github.com/archit15singh/high-signal-blogs/actions/workflows/digest.yml) refreshes the snapshot daily and supports manual runs. Download the latest successful run’s `reading-digest` artifact, then extract `digest.json` into `data/` to view it in the index.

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

## How the digest works

The digest reads [configured RSS and Atom feeds](data/feeds.json) for a starter subset of the portfolio. Anthropic Engineering uses the [community-maintained feed](https://github.com/conoro/anthropic-engineering-rss-feed). The Amazon Builders’ Library and Paul Graham remain in the directory for manual reading.

The digest filters for recent posts with practical or research-oriented signals in the title or feed description. It combines those signals with recency and the source’s editorial score, then removes repeated URLs and strongly overlapping titles. Similar ideas with different titles can still appear, and the heuristic can miss good articles. The snapshot includes original links and reasons, with individual feed failures shown as warnings. If every feed fails, the job exits with an error and preserves the previous local snapshot.

## Contribute

Edit [the catalog](data/catalog.json) to correct links, suggest sources, or refine the editorial rankings. Use the publisher’s own archive where possible. Add feeds to `data/feeds.json` using existing source IDs.

```sh
python3 -m unittest discover -s tests -v
node --check app.js
```
