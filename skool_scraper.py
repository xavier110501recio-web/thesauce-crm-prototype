import argparse
import csv
import json
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error
from collections import deque

BASE = "https://www.skool.com"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}
NEXT_DATA_RE = re.compile(
    r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.DOTALL
)


class RateLimiter:
    """Sliding-window limiter: at most `max_calls` per `period` seconds."""

    def __init__(self, max_calls: int, period: float):
        self.max_calls = max_calls
        self.period = period
        self.calls: deque[float] = deque()

    def wait(self) -> None:
        now = time.monotonic()
        while self.calls and now - self.calls[0] > self.period:
            self.calls.popleft()
        if len(self.calls) >= self.max_calls:
            sleep_for = self.period - (now - self.calls[0])
            if sleep_for > 0:
                time.sleep(sleep_for)
            now = time.monotonic()
            while self.calls and now - self.calls[0] > self.period:
                self.calls.popleft()
        self.calls.append(time.monotonic())


def http_get(url: str, limiter: RateLimiter, max_retries: int = 4) -> str:
    backoff = 2.0
    for attempt in range(max_retries):
        limiter.wait()
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < max_retries - 1:
                retry_after = float(e.headers.get("Retry-After", backoff))
                print(
                    f"  HTTP {e.code} from {url} — backing off {retry_after}s",
                    file=sys.stderr,
                )
                time.sleep(retry_after)
                backoff *= 2
                continue
            raise
        except urllib.error.URLError as e:
            if attempt < max_retries - 1:
                print(f"  URLError {e} — retry in {backoff}s", file=sys.stderr)
                time.sleep(backoff)
                backoff *= 2
                continue
            raise
    raise RuntimeError(f"exhausted retries for {url}")


def fetch_props(params: dict, limiter: RateLimiter) -> dict:
    url = f"{BASE}/?{urllib.parse.urlencode({k: v for k, v in params.items() if v})}"
    html = http_get(url, limiter)
    m = NEXT_DATA_RE.search(html)
    if not m:
        raise RuntimeError(f"__NEXT_DATA__ not found at {url}")
    return json.loads(m.group(1))["props"]["pageProps"]


def list_categories(limiter: RateLimiter) -> list[dict]:
    return fetch_props({}, limiter).get("categories", [])


def resolve_category(name_or_id: str, limiter: RateLimiter) -> str:
    if re.fullmatch(r"[0-9a-f]{32}", name_or_id):
        return name_or_id
    cats = list_categories(limiter)
    needle = name_or_id.lower().strip()
    for c in cats:
        cname = c["name"].lower()
        if needle == cname or needle in cname:
            return c["id"]
    available = ", ".join(c["name"] for c in cats)
    raise SystemExit(
        f"category {name_or_id!r} not found. Available: {available}"
    )


def parse_price(raw: str | None) -> str:
    if not raw:
        return "Free"
    try:
        d = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return raw
    amount = d.get("amount", 0) / 100
    cur = d.get("currency", "usd").upper()
    interval = d.get("recurring_interval")
    return f"{amount:.2f} {cur}" + (f"/{interval}" if interval else "")


def normalize(entry: dict) -> dict:
    g = entry["group"]
    md = g.get("metadata", {})
    return {
        "rank": entry.get("rank"),
        "id": g.get("id"),
        "slug": g.get("name"),
        "name": md.get("displayName"),
        "description": (md.get("description") or "").strip(),
        "members": md.get("totalMembers"),
        "price": parse_price(md.get("displayPrice")),
        "logo": md.get("logoUrl"),
        "url": f"{BASE}/{g.get('name')}/about",
        "tags": ",".join(entry.get("tags", []) or []),
    }


def scrape(
    query: str | None,
    category_id: str | None,
    max_pages: int | None,
    limiter: RateLimiter,
) -> list[dict]:
    out: list[dict] = []
    seen_ids: set[str] = set()
    page = 1
    while True:
        if max_pages and page > max_pages:
            break
        props = fetch_props({"q": query, "c": category_id, "p": page}, limiter)
        groups = props.get("groups", [])
        if not groups:
            break
        new_count = 0
        for entry in groups:
            row = normalize(entry)
            if row["id"] in seen_ids:
                continue
            seen_ids.add(row["id"])
            out.append(row)
            new_count += 1
        total = props.get("numGroups", 0)
        print(
            f"page {page}: +{new_count} new ({len(out)} total / {total} reported)",
            file=sys.stderr,
        )
        if new_count == 0:
            break
        if total and len(out) >= total:
            break
        page += 1
    return out


def write_output(rows: list[dict], path: str | None, fmt: str) -> None:
    if fmt == "csv":
        f = open(path, "w", newline="", encoding="utf-8") if path else sys.stdout
        try:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else [])
            writer.writeheader()
            writer.writerows(rows)
        finally:
            if path:
                f.close()
    else:
        text = json.dumps(rows, indent=2, ensure_ascii=False)
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        else:
            print(text)


def main() -> None:
    p = argparse.ArgumentParser(
        description="Scrape Skool community discovery listings.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
Examples:
  python3 skool_scraper.py --list-categories
  python3 skool_scraper.py -c Tech -p 5 -f csv -o tech.csv
  python3 skool_scraper.py -q python -o python_groups.json
  python3 skool_scraper.py --rate 10 -o all_groups.json

Constraints:
  - --query and --category cannot be combined (Skool returns HTTP 400).
  - Output rows have keys: rank, id, slug, name, description, members,
    price, logo, url, tags. Price is "Free" or "<amount> <CUR>[/<interval>]".
  - Default rate: 20 requests/minute. Backs off on HTTP 429/503.
  - Exit 0 on success, 2 on bad CLI args, 1 on unrecoverable HTTP error.
  - Logs progress to stderr; data goes to stdout (or --output).
""",
    )
    p.add_argument("-q", "--query", help="search query (e.g. 'python')")
    p.add_argument(
        "-c",
        "--category",
        help="category name (e.g. 'Tech') or 32-char category id",
    )
    p.add_argument(
        "-p",
        "--pages",
        type=int,
        help="max pages to fetch (default: all)",
    )
    p.add_argument(
        "--rate",
        type=int,
        default=20,
        help="max requests per minute (default: 20)",
    )
    p.add_argument(
        "-o",
        "--output",
        help="output file path (default: stdout)",
    )
    p.add_argument(
        "-f",
        "--format",
        choices=["json", "csv"],
        default="json",
        help="output format (default: json)",
    )
    p.add_argument(
        "--list-categories",
        action="store_true",
        help="print available categories and exit",
    )
    args = p.parse_args()

    if args.query and args.category:
        p.error("--query and --category cannot be combined (Skool returns HTTP 400)")

    limiter = RateLimiter(max_calls=args.rate, period=60.0)

    if args.list_categories:
        for c in list_categories(limiter):
            print(f"{c['id']}  {c['name']}")
        return

    category_id = resolve_category(args.category, limiter) if args.category else None
    rows = scrape(args.query, category_id, args.pages, limiter)
    write_output(rows, args.output, args.format)
    print(f"done: {len(rows)} rows", file=sys.stderr)


if __name__ == "__main__":
    main()
