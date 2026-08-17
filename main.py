"""Unified book-data scraper for the Programming Lab assignment.

The script uses one CSV of ISBN numbers and stores output in the assignment
folders:

    data/book_metadata/
    data/book_coverpage/
    data/book_blurb/
    data/book_reviews/

By default it verifies the already collected dataset and writes scraper.log.
Use --scrape when you want to collect or refresh data from the web.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import time
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parent
DEFAULT_CSV = ROOT / "2602193008.csv"
DEFAULT_DATA_DIR = ROOT / "data"
DEFAULT_LOG = ROOT / "scraper.log"
SOURCES = ("goodreads", "amazon", "openlibrary")


@dataclass
class BookRecord:
    isbn13: str
    source: str
    metadata: dict[str, Any] = field(default_factory=dict)
    blurb: str = ""
    reviews: list[str] = field(default_factory=list)
    cover_urls: list[str] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape or verify book metadata, covers, blurbs and reviews."
    )
    parser.add_argument("--csv", default=str(DEFAULT_CSV), help="CSV file containing ISBN numbers.")
    parser.add_argument("--data-dir", default=str(DEFAULT_DATA_DIR), help="Output dataset folder.")
    parser.add_argument("--log-file", default=str(DEFAULT_LOG), help="Path for the run log.")
    parser.add_argument(
        "--sources",
        nargs="+",
        choices=SOURCES,
        default=list(SOURCES),
        help="Sources to use. Default: goodreads amazon openlibrary.",
    )
    parser.add_argument("--limit", type=int, help="Only process the first N ISBNs.")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between web requests.")
    parser.add_argument("--reviews", type=int, default=25, help="Maximum reviews to save per book/source.")
    parser.add_argument(
        "--scrape",
        action="store_true",
        help="Actually scrape sources. Without this flag, the script verifies existing data only.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="In scrape mode, refresh files even when metadata for an ISBN already exists.",
    )
    return parser.parse_args()


def configure_logging(log_file: Path) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        handlers=[
            logging.FileHandler(log_file, mode="w", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def normalise_isbn(raw: str) -> str | None:
    value = re.sub(r"[^0-9Xx]", "", raw)
    if len(value) == 13 and value.isdigit() and isbn13_check_digit(value[:12]) == value[-1]:
        return value
    if len(value) == 10 and is_valid_isbn10(value):
        stem = "978" + value[:9]
        return stem + isbn13_check_digit(stem)
    return None


def is_valid_isbn10(value: str) -> bool:
    total = 0
    for index, char in enumerate(value):
        if char.upper() == "X" and index == 9:
            digit = 10
        elif char.isdigit():
            digit = int(char)
        else:
            return False
        total += (10 - index) * digit
    return total % 11 == 0


def isbn13_check_digit(stem: str) -> str:
    total = sum((1 if index % 2 == 0 else 3) * int(digit) for index, digit in enumerate(stem))
    return str((10 - (total % 10)) % 10)


def load_isbns(csv_path: Path) -> list[str]:
    isbns: list[str] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(2048)
        handle.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample) if sample.strip() else csv.excel
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(handle, dialect=dialect)
        if reader.fieldnames:
            column = choose_isbn_column(reader.fieldnames)
            for row_number, row in enumerate(reader, start=2):
                isbn = normalise_isbn(row.get(column, ""))
                if isbn:
                    isbns.append(isbn)
                else:
                    logging.warning("Skipping invalid ISBN at CSV row %s", row_number)
        else:
            handle.seek(0)
            for row_number, row in enumerate(csv.reader(handle, dialect=dialect), start=1):
                if row:
                    isbn = normalise_isbn(row[0])
                    if isbn:
                        isbns.append(isbn)
                    else:
                        logging.warning("Skipping invalid ISBN at CSV row %s", row_number)
    return list(dict.fromkeys(isbns))


def choose_isbn_column(fieldnames: list[str]) -> str:
    simplified = {re.sub(r"[^a-z0-9]", "", name.lower()): name for name in fieldnames}
    for key in ("isbn13", "isbn", "isbnnumber"):
        if key in simplified:
            return simplified[key]
    return fieldnames[0]


def ensure_data_folders(data_dir: Path) -> None:
    for folder in ("book_metadata", "book_coverpage", "book_blurb", "book_reviews"):
        (data_dir / folder).mkdir(parents=True, exist_ok=True)


def metadata_path(data_dir: Path, source: str) -> Path:
    return data_dir / "book_metadata" / f"{source}_metadata.json"


def load_metadata(data_dir: Path, source: str) -> dict[str, Any]:
    path = metadata_path(data_dir, source)
    if not path.exists():
        return {}
    raw_text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError:
        return load_concatenated_metadata(raw_text, path)
    if isinstance(data, dict):
        return data
    if isinstance(data, list):
        result: dict[str, Any] = {}
        for item in data:
            if isinstance(item, dict):
                isbn = str(item.get("ISBN-13") or item.get("isbn13") or "")
                if isbn:
                    result[isbn] = item
        return result
    return {}


def load_concatenated_metadata(raw_text: str, path: Path) -> dict[str, Any]:
    """Read files that contain multiple JSON objects appended in one file."""
    decoder = json.JSONDecoder()
    index = 0
    records: dict[str, Any] = {}
    chunks = 0
    length = len(raw_text)
    while index < length:
        while index < length and raw_text[index].isspace():
            index += 1
        if index >= length:
            break
        try:
            chunk, next_index = decoder.raw_decode(raw_text, index)
        except json.JSONDecodeError:
            logging.warning("Could not fully parse metadata file: %s", path)
            break
        chunks += 1
        if isinstance(chunk, dict):
            records.update(chunk)
        elif isinstance(chunk, list):
            for item in chunk:
                if isinstance(item, dict):
                    isbn = str(item.get("ISBN-13") or item.get("isbn13") or "")
                    if isbn:
                        records[isbn] = item
        index = next_index
    if chunks > 1:
        logging.info("Read %s appended JSON block(s) from %s", chunks, path.name)
    return records


def save_metadata(data_dir: Path, source: str, isbn: str, record: dict[str, Any]) -> None:
    records = load_metadata(data_dir, source)
    records[isbn] = record
    metadata_path(data_dir, source).write_text(
        json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", unescape(value)).strip()


def http_get(url: str, *, accept: str = "text/html", timeout: int = 30) -> bytes:
    request = Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
            ),
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    with urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_json(url: str) -> dict[str, Any]:
    return json.loads(http_get(url, accept="application/json").decode("utf-8"))


def fetch_html(url: str) -> str:
    return http_get(url).decode("utf-8", errors="replace")


def find_first(patterns: list[str], html: str) -> str:
    for pattern in patterns:
        match = re.search(pattern, html, flags=re.IGNORECASE | re.DOTALL)
        if match:
            return clean_text(re.sub("<[^>]+>", " ", match.group(1)))
    return "NA"


def extract_json_ld(html: str) -> list[dict[str, Any]]:
    blocks = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    result: list[dict[str, Any]] = []
    for block in blocks:
        try:
            parsed = json.loads(unescape(block.strip()))
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            result.append(parsed)
        elif isinstance(parsed, list):
            result.extend(item for item in parsed if isinstance(item, dict))
    return result


def scrape_openlibrary(isbn: str, review_limit: int) -> BookRecord:
    data = fetch_json(f"https://openlibrary.org/isbn/{isbn}.json")
    authors = []
    for author in data.get("authors", []) or []:
        key = author.get("key")
        if key:
            try:
                author_data = fetch_json(f"https://openlibrary.org{key}.json")
                authors.append(author_data.get("name", "NA"))
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
                continue
    works = data.get("works") or []
    blurb = ""
    if works and works[0].get("key"):
        try:
            work_data = fetch_json(f"https://openlibrary.org{works[0]['key']}.json")
            description = work_data.get("description", "")
            if isinstance(description, dict):
                description = description.get("value", "")
            blurb = clean_text(str(description))
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError):
            blurb = ""

    cover_urls = []
    if data.get("covers"):
        cover_id = data["covers"][0]
        cover_urls.append(f"https://covers.openlibrary.org/b/id/{cover_id}-L.jpg")

    metadata = {
        "ISBN-13": isbn,
        "Author(s)": ", ".join(authors) if authors else "NA",
        "Title": data.get("title", "NA"),
        "Publisher": ", ".join(data.get("publishers", []) or []) or "NA",
        "Origin / Country of publication": ", ".join(data.get("publish_places", []) or []) or "NA",
        "Date of publication": data.get("publish_date", "NA"),
        "Language": "NA",
        "Genre": ", ".join(data.get("subjects", [])[:8]) if data.get("subjects") else "NA",
    }
    return BookRecord(isbn, "openlibrary", metadata, blurb, [], cover_urls[:1])


def scrape_goodreads(isbn: str, review_limit: int) -> BookRecord:
    search_html = fetch_html(f"https://www.goodreads.com/search?q={quote_plus(isbn)}")
    link_match = re.search(r'href="(/book/show/[^"]+)"', search_html)
    html = search_html
    if link_match:
        html = fetch_html("https://www.goodreads.com" + link_match.group(1).split("?")[0])

    json_books = [item for item in extract_json_ld(html) if item.get("@type") in {"Book", ["Book"]}]
    book = json_books[0] if json_books else {}
    authors = book.get("author") or []
    if isinstance(authors, dict):
        authors = [authors]
    author_text = ", ".join(a.get("name", "") for a in authors if isinstance(a, dict) and a.get("name"))

    reviews = [
        clean_text(match)
        for match in re.findall(r'"reviewBody"\s*:\s*"([^"]+)"', html)[:review_limit]
    ]
    image = book.get("image") or find_first([r'<meta property="og:image" content="([^"]+)"'], html)
    metadata = {
        "ISBN-13": isbn,
        "Author(s)": author_text or "NA",
        "Title": book.get("name") or find_first([r'<meta property="og:title" content="([^"]+)"'], html),
        "Publisher": book.get("publisher") or "NA",
        "Origin / Country of publication": "NA",
        "Date of publication": book.get("datePublished") or "NA",
        "Language": book.get("inLanguage") or "NA",
        "Genre": "NA",
    }
    return BookRecord(isbn, "goodreads", metadata, "", reviews, [image] if image != "NA" else [])


def scrape_amazon(isbn: str, review_limit: int) -> BookRecord:
    html = fetch_html(f"https://www.amazon.in/s?k={quote_plus(isbn)}&i=stripbooks")
    link_match = re.search(r'href="(/[^"]*/dp/[A-Z0-9]{10}[^"]*)"', html)
    if link_match:
        html = fetch_html("https://www.amazon.in" + link_match.group(1).split("?")[0])

    title = find_first(
        [
            r'<span[^>]+id=["\']productTitle["\'][^>]*>(.*?)</span>',
            r'<meta property="og:title" content="([^"]+)"',
        ],
        html,
    )
    author = find_first([r'<span class="author[^"]*"[^>]*>.*?<a[^>]*>(.*?)</a>'], html)
    publisher = find_first([r"Publisher\s*</span>\s*<span[^>]*>(.*?)</span>"], html)
    publication_date = find_first([r"Publication date\s*</span>\s*<span[^>]*>(.*?)</span>"], html)
    blurb = find_first(
        [
            r'<div[^>]+id=["\']bookDescription_feature_div["\'][^>]*>(.*?)</div>\s*</div>',
            r'<div[^>]+id=["\']productDescription["\'][^>]*>(.*?)</div>',
        ],
        html,
    )
    image = find_first([r'<img[^>]+id=["\']landingImage["\'][^>]+src=["\']([^"\']+)'], html)
    reviews = [
        clean_text(match)
        for match in re.findall(r'<span[^>]+data-hook=["\']review-body["\'][^>]*>(.*?)</span>', html, re.DOTALL)[
            :review_limit
        ]
    ]
    genre = find_first([r'<a[^>]+class=["\'][^"\']*a-link-normal a-color-tertiary[^"\']*["\'][^>]*>(.*?)</a>'], html)
    metadata = {
        "ISBN-13": isbn,
        "Author(s)": author,
        "Title": title,
        "Publisher": publisher,
        "Origin / Country of publication": "NA",
        "Date of publication": publication_date,
        "Language": "NA",
        "Genre": genre,
    }
    return BookRecord(isbn, "amazon", metadata, blurb if blurb != "NA" else "", reviews, [image] if image != "NA" else [])


def save_record(data_dir: Path, record: BookRecord, review_limit: int) -> None:
    save_metadata(data_dir, record.source, record.isbn13, record.metadata)
    if record.blurb:
        blurb_path = data_dir / "book_blurb" / f"{record.isbn13}_b_{record.source}_1.txt"
        blurb_path.write_text(record.blurb, encoding="utf-8")
    for index, review in enumerate(record.reviews[:review_limit], start=1):
        review_path = data_dir / "book_reviews" / f"{record.isbn13}_r_{record.source}_{index}.txt"
        review_path.write_text(review, encoding="utf-8")
    for index, url in enumerate(record.cover_urls[:1], start=1):
        try:
            suffix = Path(url.split("?", 1)[0]).suffix.lower()
            if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
                suffix = ".jpg"
            cover_path = data_dir / "book_coverpage" / f"{record.isbn13}_cp_{record.source}_{index}{suffix}"
            cover_path.write_bytes(http_get(url, accept="image/*"))
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            logging.warning("%s cover download failed for %s: %s", record.source, record.isbn13, exc)


def existing_metadata_isbns(data_dir: Path, source: str) -> set[str]:
    return set(load_metadata(data_dir, source))


def scrape_dataset(args: argparse.Namespace, isbns: list[str], data_dir: Path) -> None:
    ensure_data_folders(data_dir)
    scrapers = {
        "goodreads": scrape_goodreads,
        "amazon": scrape_amazon,
        "openlibrary": scrape_openlibrary,
    }
    for source in args.sources:
        already_done = existing_metadata_isbns(data_dir, source)
        logging.info("Starting %s for %s ISBN(s)", source, len(isbns))
        for number, isbn in enumerate(isbns, start=1):
            if not args.force and isbn in already_done:
                logging.info("[%s] %s/%s %s already exists; skipped", source, number, len(isbns), isbn)
                continue
            try:
                record = scrapers[source](isbn, args.reviews)
                save_record(data_dir, record, args.reviews)
                logging.info("[%s] %s/%s %s saved", source, number, len(isbns), isbn)
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
                logging.warning("[%s] %s/%s %s failed: %s", source, number, len(isbns), isbn, exc)
            if args.delay > 0:
                time.sleep(args.delay)


def count_matching(directory: Path, pattern: str) -> int:
    return sum(1 for _ in directory.glob(pattern)) if directory.exists() else 0


def verify_dataset(data_dir: Path, isbns: list[str], sources: list[str]) -> dict[str, Any]:
    report: dict[str, Any] = {
        "csv_isbn_count": len(isbns),
        "data_dir": str(data_dir),
        "sources": {},
        "totals": {},
    }
    requested = set(isbns)
    for source in sources:
        metadata = load_metadata(data_dir, source)
        metadata_isbns = set(metadata)
        report["sources"][source] = {
            "metadata_records": len(metadata),
            "metadata_records_from_csv": len(metadata_isbns & requested),
            "cover_files": count_matching(data_dir / "book_coverpage", f"*_cp_{source}_*.*"),
            "blurb_files": count_matching(data_dir / "book_blurb", f"*_b_{source}_1.txt"),
            "review_files": count_matching(data_dir / "book_reviews", f"*_r_{source}_*.txt"),
        }

    report["totals"] = {
        "metadata_files": count_matching(data_dir / "book_metadata", "*.json"),
        "cover_files": count_matching(data_dir / "book_coverpage", "*.*"),
        "blurb_files": count_matching(data_dir / "book_blurb", "*.txt"),
        "review_files": count_matching(data_dir / "book_reviews", "*.txt"),
    }
    return report


def log_report(report: dict[str, Any]) -> None:
    logging.info("CSV ISBN count: %s", report["csv_isbn_count"])
    logging.info("Dataset folder: %s", report["data_dir"])
    for source, details in report["sources"].items():
        logging.info(
            "%s: %s metadata records (%s from CSV), %s covers, %s blurbs, %s reviews",
            source,
            details["metadata_records"],
            details["metadata_records_from_csv"],
            details["cover_files"],
            details["blurb_files"],
            details["review_files"],
        )
    logging.info(
        "Totals: %s metadata JSON file(s), %s cover file(s), %s blurb file(s), %s review file(s)",
        report["totals"]["metadata_files"],
        report["totals"]["cover_files"],
        report["totals"]["blurb_files"],
        report["totals"]["review_files"],
    )


def main() -> int:
    args = parse_args()
    csv_path = Path(args.csv).resolve()
    data_dir = Path(args.data_dir).resolve()
    log_file = Path(args.log_file).resolve()
    configure_logging(log_file)

    logging.info("Unified book scraper started")
    logging.info("CSV file: %s", csv_path)
    if not csv_path.exists():
        logging.error("CSV file not found: %s", csv_path)
        return 2

    isbns = load_isbns(csv_path)
    if args.limit:
        isbns = isbns[: args.limit]
    if not isbns:
        logging.error("No valid ISBN numbers found.")
        return 2

    if args.scrape:
        logging.info("Scrape mode enabled")
        scrape_dataset(args, isbns, data_dir)
    else:
        logging.info("Verification mode enabled; existing data will not be changed")

    report = verify_dataset(data_dir, isbns, list(args.sources))
    log_report(report)
    logging.info("Unified book scraper finished")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
