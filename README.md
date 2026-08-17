# Book Data Scraping Assignment

This project collects book information for a list of ISBN numbers from three sources:

- Goodreads
- Amazon
- Open Library

The ISBN input file is `2602193008.csv`. The collected dataset is stored in the `data` folder.

## Folder Structure

```text
Assignment_1/
├── main.py
├── 2602193008.csv
├── README.md
├── requirements.txt
├── scraper.log
├── data/
│   ├── book_metadata/
│   ├── book_coverpage/
│   ├── book_blurb/
│   └── book_reviews/
└── All_Scripts_Used/      # local reference folder, ignored for GitHub
```

## Output Format

The `data` folder follows this structure:

- `data/book_metadata/goodreads_metadata.json`
- `data/book_metadata/amazon_metadata.json`
- `data/book_metadata/openlibrary_metadata.json`
- `data/book_coverpage/<isbn>_cp_<source>_<number>.<extension>`
- `data/book_blurb/<isbn>_b_<source>_1.txt`
- `data/book_reviews/<isbn>_r_<source>_<number>.txt`

## How To Run

Use Python 3.10 or newer. The script uses only the Python standard library, so no external packages are required. If desired, this command is still safe:

```bash
pip install -r requirements.txt
```

To verify the existing dataset and generate a fresh log:

```bash
python main.py
```

To scrape only a small sample:

```bash
python main.py --scrape --limit 5
```

To scrape selected sources:

```bash
python main.py --scrape --sources goodreads openlibrary
```

## Notes

- The default command is verification mode, so it does not change the existing `data` folder.
- Scraping mode is enabled only when `--scrape` is provided.
- The script skips ISBNs that already have metadata unless `--force` is used.
- `scraper.log` contains the latest run summary.

## Dataset Summary

The submitted `data` folder contains metadata, cover pages, blurbs, and reviews collected from the three sources listed above.
