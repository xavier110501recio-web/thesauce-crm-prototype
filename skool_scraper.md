# skool_scraper.py — agent reference

Internal tool. Scrapes the public Skool community discovery feed
(`https://www.skool.com/`) by extracting the embedded `__NEXT_DATA__` JSON
blob from each rendered page. Stdlib only (no `pip install` needed).

## When to use

- Building a list of Skool communities matching a search term or category.
- Snapshotting the top-N ranked communities (overall or per category).
- One-shot exports for analysis. Not a streaming/long-running service.

## Synopsis

```
python3 skool_scraper.py [-q QUERY] [-c CATEGORY] [-p PAGES]
                        [--rate RATE] [-o OUTPUT] [-f {json,csv}]
                        [--list-categories]
```

## Flags

| Flag | Type | Default | Notes |
|------|------|---------|-------|
| `-q`, `--query` | str | none | Free-text search (e.g. `python`). Mutually exclusive with `--category`. |
| `-c`, `--category` | str | none | Category name (case-insensitive substring match, e.g. `Tech`) **or** a 32-char hex category id. Use `--list-categories` to discover ids. |
| `-p`, `--pages` | int | all | Cap on pages fetched. Each page = up to 30 groups. Total pages: ~34 for the unfiltered feed (1000 groups), fewer for filtered queries. |
| `--rate` | int | 20 | Max requests per 60s (sliding window). Lower = gentler. |
| `-o`, `--output` | path | stdout | Write rows to a file instead of stdout. |
| `-f`, `--format` | `json` \| `csv` | `json` | `json` is a list of objects; `csv` has a header row. |
| `--list-categories` | flag | — | Print `<id>  <name>` per category and exit. |
| `-h`, `--help` | flag | — | Full help including examples. |

## Output schema

Every row (JSON object or CSV row) has these keys:

| Key | Type | Example |
|-----|------|---------|
| `rank` | int | `1` |
| `id` | str (32-char hex) | `44b2fb4fbc424b16b63d61010ec229b5` |
| `slug` | str | `thatpickleballschool` |
| `name` | str | `That Pickleball School` |
| `description` | str | `Learn strategies to play better pickleball...` |
| `members` | int | `1330` |
| `price` | str | `Free`, `49.00 USD/month`, `260.00 USD`, `7500.00 USD/year` |
| `logo` | str (URL) | `https://assets.skool.com/...` |
| `url` | str (URL) | `https://www.skool.com/thatpickleballschool/about` |
| `tags` | str | comma-separated tag list (often empty) |

## Examples

```bash
# Discover category ids
python3 skool_scraper.py --list-categories

# Top 150 Tech communities → CSV
python3 skool_scraper.py -c Tech -p 5 -f csv -o tech.csv

# Everything matching "python" → JSON to stdout (max ~3 pages of 81 results)
python3 skool_scraper.py -q python

# Full unfiltered scrape (~1000 rows), low rate to stay polite
python3 skool_scraper.py --rate 10 -o all_groups.json
```

## Behavior contract

- **Stdout** carries the data payload (or nothing if `--output` is set).
- **Stderr** carries one progress line per page: `page N: +K new (total/reported)`,
  plus retry/backoff notices and a final `done: N rows`.
- **Exit codes**: `0` success, `2` bad CLI args (e.g. `-q` and `-c` together,
  or unknown category name), `1` unrecoverable HTTP/network error after
  retries are exhausted.
- **De-duplication**: rows are de-duped by `id` across pages; loop terminates
  when a page yields zero new rows.
- **Determinism**: order is server-defined (rank ascending). Two consecutive
  runs may differ if Skool re-ranks.

## Constraints and gotchas

- **`-q` + `-c` is rejected.** Skool returns HTTP 400 when both are sent;
  the script blocks the combination at argparse time.
- **`numGroups` reports 1000 even for filtered category views** — it's a
  page-level cache, not the filter total. The dedupe + empty-page stop
  condition compensates; no overrun.
- **Search caps at ~80–100 results** per query in our observations
  (`numGroups` is honest in the search case).
- **Rate limit defaults are conservative.** A full 1000-row scrape at the
  default 20/min finishes in ~2 min; 10/min in ~4 min.
- **No auth, no cookies.** Only the public discovery feed is supported.
  Private group internals require login and are out of scope.
- **Category matching is substring**. `-c tech` matches `💻 Tech`. If
  multiple categories matched, the first wins — pass the explicit id to
  disambiguate.

## Failure modes and recovery

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| `HTTP 400` (any flag combo) | Skool rejected the query | Check for `-q` + `-c`; otherwise re-probe URL params (Skool may have changed). |
| `__NEXT_DATA__ not found` | Skool changed page structure | Inspect raw HTML; the regex in `NEXT_DATA_RE` may need updating. |
| Repeated `HTTP 429` | Rate limited | Lower `--rate` (e.g. `--rate 6`) or add `time.sleep` between runs. |
| Hangs on a page | Network timeout (30s) | Will retry up to 4× with exponential backoff. If it still fails, exit 1. |

## Calling from another script

```python
import json, subprocess
result = subprocess.run(
    ["python3", "skool_scraper.py", "-c", "Tech", "-p", "5", "-f", "json"],
    check=True, capture_output=True, text=True,
)
rows = json.loads(result.stdout)
```

Or import directly (if you control the Python environment):

```python
from skool_scraper import scrape, RateLimiter, resolve_category
limiter = RateLimiter(max_calls=20, period=60)
cat_id = resolve_category("Tech", limiter)
rows = scrape(query=None, category_id=cat_id, max_pages=5, limiter=limiter)
```
