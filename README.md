# b3-data-collector

![CI](https://github.com/gustavobjorgefo/b3-data-collector/actions/workflows/ci.yml/badge.svg)

**Automated collection, archival, and read-access for B3 (Brazilian stock exchange) market data — BDI reports and tick-by-tick trades, downloaded to Amazon S3 and readable back as pandas DataFrames.**

---

## Overview

B3 (Brasil, Bolsa, Balcão) publishes market data through its [Daily Bulletin](https://www.b3.com.br/en_us/market-data-and-indices/data-services/market-data/reports/daily-bulletin/chapters-of-the-daily-bulletin/) — dozens of reports covering equities, fixed income, options, and securities lending — plus a tick-by-tick trade feed for equities and derivatives.

The tick-by-tick feed is the most valuable of these for quantitative research, but it comes with a practical constraint: **B3 only keeps the last 20 trading days available for public download.** After that window closes, the data is gone unless someone has already saved it. B3 does offer a paid, institutional-grade data service, but it isn't available to retail investors or individuals — and third-party vendors selling historical tick data are typically expensive, with no easy way to verify data quality against the source.

A look at public GitHub projects for B3 data collection turns up mostly narrow, single-purpose scripts — a one-off downloader for a specific report, or a script tied to one date range or one use case. `b3-data-collector` aims for something broader: a single, maintained pipeline covering the full range of daily BDI reports *and* both tick-by-tick feeds, with automated scheduling, tests, archival, and a read-access layer built in from the start — not a script you run once and adapt by hand each time.

`b3-data-collector` solves the retention problem with a small, reliable daily pipeline: download the reports and tick data as soon as they're published, validate them, and archive them to S3 — before the 20-day window closes. Once a day of data is archived, it's archived for good, and readable back into a DataFrame with a single function call — no need to re-download or re-process anything.

---

## Part of a Larger Ecosystem

This project was originally built as the data-ingestion layer for two other personal projects, where reliable historical B3 data is a shared dependency:

- **[ibexQuant](#)** — quantitative research infrastructure for strategy backtesting and live trading.
- **[DerivsLab](#)** — a research environment for derivatives pricing, volatility modeling, and portfolio-level risk simulation.

Rather than duplicate ingestion logic in both, it was extracted into this standalone repository — usable on its own, with no dependency on either parent project. Both projects consume this library's `reader` subpackage directly, rather than re-implementing S3 access or report parsing.

---

## Scope and Status

| Area | Status | Description |
|---|---|---|
| BDI reports — collection | Implemented | Download and archive to S3 for all enabled reports in the catalog (fixed income, securities lending, indices, and more). |
| Tick-by-tick — collection (RV / DERIV) | Implemented | Download → extract → partition → upload pipeline; both the raw ZIP archive *and* the final tick-level Parquet are archived to S3. |
| Read-access layer (`reader`) | Implemented | `read_bdi_report()` and `read_tick_by_tick()` pull already-collected data back from S3 into a single DataFrame, across one date or a range; `read_di_over_history()` does the same for the yearly DI over files; `fetch_*_file()` and `read_tick_by_tick_metadata()` give the raw files and the ticks provenance, one date at a time. |
| BDI report parsers | In progress | Six parsers checked against every archived file (`InstrumentsDerivatives`, `InstrumentsEquities`, `ConsolidatedTradesDerivatives`, `DIover`, `INDEXES`, `OpenPositionsEquities`), plus the DI over history since 1986, out of 60+ reports in the catalog. `BTBLoanBalance` has an older parser that fails on the archived files (see the CHANGELOG, Known issues). Adding a parser for a new report is a small, self-contained, well-documented task — see Roadmap. |
| Scheduling | Implemented | Daily entrypoint scripts (`run_daily.py`), designed for cron / Task Scheduler. |
| Notifications | Not included | Removed from this public version to avoid exposing email/SMTP configuration surface — see Roadmap. |

---

## Repository Structure

```text
b3-data-collector/
├── src/
│   └── b3_data_collector/
│       ├── config.py           Environment-based settings (AWS credentials, bucket)
│       ├── paths.py            Local path resolution for downloads/raw/ticks
│       ├── common.py           Shared date-resolution helpers, S3 client/upload/download
│       │                       helpers, and status vocabulary (StageStatus) — reused by
│       │                       bdi/, tick_by_tick/, and reader/
│       ├── bdi/                 BDI report ingestion (catalog, client, uploader, pipeline)
│       │                       and parsing (parsers/ — one parser per report, by api_name)
│       ├── tick_by_tick/        Tick-by-tick ingestion (downloader, extractor, partitioner,
│       │                       pipeline) for both the RV and DERIV feeds
│       └── reader/              Read-access layer — pulls already-collected CSV/Parquet
│                               data back from S3 into pandas DataFrames
├── tests/                    Unit and integration tests (pytest + moto + requests-mock)
├── examples/                 Runnable examples using real (trimmed) sample data
├── scripts/                  One-off developer tooling (test fixture builder)
├── docs/                     Simplified BDI report catalog reference
├── data/                     Local working directory, last ~4 weeks only (gitignored)
└── logs/                     Local log output (gitignored)
```

---

## Architecture

**BDI reports — collection.** One HTTP call per report per date, uploaded directly to S3:

```text
B3 BDI export API  ->  fetch_report_csv()  ->  upload_csv()  ->  S3
                        (bdi/_client.py)       (bdi/_uploader.py)
```

**BDI reports — yearly archive.** Some reports (DI over so far) can be requested for a whole calendar year in one call. That history is archived apart from the daily files, under `b3/bdi/yearly/{section}/{api_name}/{api_name}-{YYYY}.csv`, with a JSON manifest next to each file (source request, download time, SHA-256, S3 version, row count, first and last date). The bytes are checked before anything is uploaded — known layouts only, dates inside the year and on weekdays, first and last date, coverage — and a year already archived is never replaced: a new download becomes a new S3 version, and only if it adds rows. See `bdi/_yearly_archive.py` and [`docs/bdi/di_over_history.md`](docs/bdi/di_over_history.md).

**Tick-by-tick — collection.** A four-stage pipeline per feed (RV / DERIV). The raw ZIP is archived as-is, and replaced only by B3's later, fuller file (the old copy is kept under `superseded/`; see [`docs/tick_recheck_runbook.md`](docs/tick_recheck_runbook.md)); the raw intermediate Parquet is disposable (reproducible from the ZIP at any time), never leaves local disk and is deleted as soon as the ticks Parquet is written; only the final, canonical ticks Parquet is archived to S3, alongside the ZIP:

```text
B3 distribution ZIP  ->  download  ->  extract  ->  partition  ->  upload ticks
                          (raw ZIP       (normalised   (tick-level    Parquet to S3
                           to S3)         Parquet,       Parquet)      (Hive-partitioned
                                          local only)                  by year)
```

**BDI parsers — strict layout.** Parsers built on `bdi/parsers/_common.read_bdi_table` declare each report's schema (B3 header text, canonical name and type of every column) and check the file against it: exact header, the footer when the report has one, exact field count, `Nenhum resultado` as an empty table, and only `-` or empty as null. Reports made of key/value blocks instead of a table (`INDEXES`) use `bdi/parsers/_blocks.read_bdi_blocks`, strict in the same way on their structure. Anything else fails the day with `BDIFormatError` instead of shifting columns or nulling values. Contracts: [`docs/bdi/`](docs/bdi/) (instrument registries, derivatives consolidated trades, DI over, indexes and open positions so far).

**Tick-by-tick — Parquet contract.** The ticks Parquet in S3 follows a versioned contract, shared by both feeds: column order and types, a `timestamp` in `America/Sao_Paulo`, the raw B3 time kept in `time_raw`, rows in TXT order, and provenance in the Parquet footer (ZIP SHA-256, TXT row count, schema version, collector version and commit). A date whose TXT breaks the contract fails instead of being published. See [`docs/tick_by_tick_parquet_contract.md`](docs/tick_by_tick_parquet_contract.md).

**Republish recheck.** B3 sometimes republishes a day's tick ZIP later with more rows. After the pipeline, the daily run re-checks every weekday of the last 27 days: one HEAD per archived day compares B3's size with ours, and a changed file is downloaded, built aside, and swapped in only if it has at least as many rows, with the old pair kept and any interrupted swap finished by the next run. The run exits 1 when a date is refused (B3's file has fewer rows) or fails. See `tick_by_tick/recheck.py` and [`docs/tick_recheck_runbook.md`](docs/tick_recheck_runbook.md).

**Local retention.** After each daily run, `tick_by_tick/_retention.py` deletes local ZIP and ticks files older than 28 days (`LOCAL_RETENTION_DAYS` in `run_daily.py`), but only once each file is confirmed in S3 — anything that failed to upload stays on disk for a later retry. Files whose names don't match the pipeline's own naming are never touched.

**Read access.** The `reader` subpackage is the inverse of collection — it never talks to B3 directly, only to S3:

```text
S3 (CSV or Parquet)  ->  reader/_client.py  ->  bdi/parsers/ (BDI only)  ->  DataFrame
                         (download bytes,        (per-report parsing;
                          same partition keys     tick-by-tick has a single
                          used at upload time)     canonical schema, no
                                                    parsing needed)
```

Each collection stage records its own outcome (`SUCCESS` / `SKIPPED` / `UNAVAILABLE` / `FAILED`), aggregated into a run summary — so a single failed report or date doesn't stop the rest of the batch from processing. The reader mirrors this philosophy for missing data: a date with nothing in S3 is logged and skipped, not a hard failure — a partial DataFrame across a wide range is more useful than an all-or-nothing exception.

---

## Getting Started

### Requirements

- Python 3.10+
- Git
- An AWS account with an S3 bucket (only required for the upload and read steps — extraction and partitioning work without it)

### Setup

```bash
git clone https://github.com/gustavobjorgefo/b3-data-collector.git
cd b3-data-collector

python -m venv .venv

# Windows
.venv\Scripts\Activate.ps1
# macOS / Linux
source .venv/bin/activate

pip install -e .
pip install -r requirements-dev.txt
```

Copy `.env.example` to `.env` and fill in your AWS credentials and bucket name:

```text
AWS_ACCESS_KEY_ID=
AWS_SECRET_ACCESS_KEY=
AWS_S3_REGION=us-east-1
AWS_S3_BUCKET_B3=
```

**Archiving to a local folder instead of S3.** Set `B3_STORAGE_DIR` to an existing directory and every archive read and write goes there, under the same keys as in S3 (e.g. `<B3_STORAGE_DIR>/b3/tick_by_tick/rv/ticks/...`); the AWS variables are then unused. The folder is never created by the collector. On an NFS share, point it at a subdirectory of the export (not the mountpoint), so an unmounted share makes uploads fail instead of writing to the local disk, and mount the share `soft` so an unreachable server returns an error instead of hanging the run.

### Credentials

The library reads four variables: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_S3_REGION` (default `us-east-1`) and `AWS_S3_BUCKET_B3`. Variables already set in the process environment take precedence over the `.env` file.

The `.env` is looked up only at the root of this repository's checkout. When the collector is installed as a dependency of another project, that file does not exist, so the variables must come from the environment, either:

- set once for your Windows user (open a new terminal afterwards):

  ```powershell
  [Environment]::SetEnvironmentVariable("AWS_ACCESS_KEY_ID", "<value>", "User")
  ```

  and the same for the other three names; or
- loaded by the consuming project into `os.environ` (e.g. its own `load_dotenv()`) **before** the first `import b3_data_collector`, since settings are read once, at import.

### Using it from another project

Install it pinned to a release tag, so the consuming project (e.g. `ibexQuant`, `DerivsLab`) always gets the same code:

```bash
pip install "b3-data-collector @ git+https://github.com/gustavobjorgefo/b3-data-collector.git@v0.5.0"
```

or, in that project's `pyproject.toml`:

```toml
dependencies = [
    "b3-data-collector @ git+https://github.com/gustavobjorgefo/b3-data-collector.git@v0.5.0",
]
```

Only names exported by `b3_data_collector.reader` (and the pipelines' entry points) are public; modules starting with `_` may change without notice.

### Running the collection pipelines

```python
from datetime import date
from b3_data_collector.bdi.pipeline import run_bdi_pipeline
from b3_data_collector.tick_by_tick.pipeline import run_pipeline
from b3_data_collector.tick_by_tick._feed import FeedType

# BDI reports for a single date
run_bdi_pipeline(dates="2026-06-30")

# Tick-by-tick, equities feed, over a date range
run_pipeline(dates=("2026-06-01", "2026-06-30"), feed=FeedType.RV)
```

Or schedule the daily entrypoints (`bdi/run_daily.py`, `tick_by_tick/run_daily.py`) via cron or Windows Task Scheduler — see the docstrings in each file for exact scheduling recommendations.

### Archiving whole years of a BDI report

Run by hand, one request per year (DI over is the only report declared so far):

```bash
python -m b3_data_collector.bdi.run_yearly 1986-2025                   # closed years
python -m b3_data_collector.bdi.run_yearly 2026                        # current year, so far
python -m b3_data_collector.bdi.run_yearly 2026 --new-version          # download again; adds a version
python -m b3_data_collector.bdi.run_yearly 2026 --new-version --allow-revisions
```

Years already archived are skipped without a download. With `--new-version`, identical bytes are skipped and new bytes become a new S3 version of the same key (the bucket must have versioning enabled); a download that changes or drops archived rows stops and prints the differences, unless `--allow-revisions` is given. A file B3 sends in an unknown layout is not uploaded: it is kept in `data/bdi_yearly_rejected/` and the year is reported as failed. The exit code is 1 when any year failed. Log: `logs/b3_bdi_yearly.log`.

### Rebuilding the ticks Parquet from the archive

`run_pipeline` downloads from B3, which only keeps the last 20 trading days. To rewrite older ticks files — for example after a change to the [Parquet contract](docs/tick_by_tick_parquet_contract.md) — rebuild them from the ZIPs archived in S3:

```bash
python -m b3_data_collector.tick_by_tick.backfill --dry-run        # what would run
python -m b3_data_collector.tick_by_tick.backfill                  # both feeds, every archived date
python -m b3_data_collector.tick_by_tick.backfill --verify-only    # check S3 against the contract
```

It processes one date at a time, deletes the local files as it goes, writes a CSV report to `logs/`, skips dates already written by the same commit (so an interrupted run can just be restarted), and ends by checking the footer of every ticks Parquet in S3. Don't run it at the same time as the daily pipeline.

### Reading already-collected data

```python
from b3_data_collector.reader import read_bdi_report, read_tick_by_tick
from b3_data_collector.tick_by_tick import FeedType

# A BDI report, over a date range — requires a registered parser (see below)
df = read_bdi_report("DIover", dates=("2026-11-02", "2026-11-30"))

# Tick-by-tick, equities feed, a single date
df = read_tick_by_tick(FeedType.RV, dates="2026-06-30")
```

Dates with nothing archived in S3 yet (not collected, or a holiday/weekend) are logged as a warning and skipped, rather than raising — you get back whatever exists for the range requested. `read_bdi_report` adds a leading `report_date` column: the date requested (the one in the S3 key), as a time-zone-naive `datetime64[ns]`.

The DI over history since 1986 (one archived file per calendar year) reads into the same columns and dtypes as `read_bdi_report("DIover", ...)`, so the two concatenate as they are:

```python
from b3_data_collector.reader import read_di_over_history, read_di_over_history_manifest

history = read_di_over_history((1986, 2025))      # a year, a list, or an inclusive range
manifest = read_di_over_history_manifest(1998)    # source, download time, SHA-256, S3 version
```

Each year's CSV is checked against the SHA-256 in its manifest. Before 1998 there is no daily factor and the rates are not % p.a.: see [`docs/bdi/di_over_history.md`](docs/bdi/di_over_history.md).

To keep the raw files, for example in a local cache with a manifest, fetch one date at a time:

```python
from b3_data_collector.reader import (
    fetch_bdi_report_file,
    fetch_tick_by_tick_file,
    read_tick_by_tick_metadata,
)
from b3_data_collector.tick_by_tick import FeedType

fetched = fetch_tick_by_tick_file(FeedType.DERIV, "2026-06-30", "cache/deriv/2026-06-30.parquet")
fetched.path, fetched.s3_key, fetched.version_id, fetched.sha256, fetched.size_bytes

fetch_bdi_report_file("InstrumentsDerivatives", "2026-06-30", "cache/bdi/2026-06-30.csv")

provenance = read_tick_by_tick_metadata(FeedType.DERIV, "2026-06-30")  # footer only
provenance.row_count, provenance.source_zip_sha256
```

- The `fetch_*_file` functions always download and replace the destination atomically (temporary file in the same folder, then `os.replace`); deciding whether to skip an existing file is up to the caller. They return a `FetchedFile`; `version_id` is `None` unless bucket versioning is on.
- `read_tick_by_tick_metadata` reads only the Parquet footer, through two ranged GETs (the second conditional on the first one's ETag), and returns a `TicksProvenance` (fields in the [Parquet contract](docs/tick_by_tick_parquet_contract.md)). A file without provenance raises `ValueError`; a file overwritten between the two GETs raises `S3ObjectChangedError`, and calling again is enough.
- Reading needs only `s3:GetObject`: no function asks S3 for a specific object version.
- `read_bdi_report` raises `BDIFormatError` (with report, date, column, line and value) when a date's file exists but does not match its parser's declared layout; only a missing file is skipped with a warning.
- These single-date functions raise `FileNotFoundError` only when the object does not exist. Credential, permission and network errors are raised as they are.

### Running tests

```bash
pytest -v
pytest --cov=b3_data_collector --cov-report=term-missing
```

105 tests, covering pure logic, network (mocked), S3 (mocked via `moto`), real-format file parsing, full pipeline integration, and the reader's read-back path.

---

## Examples

See [`examples/`](examples/) for two runnable scripts against real (trimmed) B3 data:

- **[`read_single_bdi_report.py`](examples/read_single_bdi_report.py)** — calls the library's own BDI parser registry (`b3_data_collector.bdi.parsers`) against a local sample CSV. The same parsers are used by `reader.read_bdi_report()` against bytes downloaded from S3 — this example just demonstrates the parsing step in isolation, without needing S3 access.
- **[`read_tick_by_tick_parquet.py`](examples/read_tick_by_tick_parquet.py)** — runs the real extraction/partitioning pipeline stages and reads the resulting tick-level Parquet.

## Report Catalog

The BDI catalog covers 60+ reports across fixed income, equities, options, and indices.

- [`docs/bdi/instruments_derivatives.md`](docs/bdi/instruments_derivatives.md) / [`docs/bdi/instruments_equities.md`](docs/bdi/instruments_equities.md) — parsed contract of the instrument registries: B3 header, glossary field and type of every column.
- [`docs/known_data_issues.md`](docs/known_data_issues.md) — problems in the stored data (BDI "no result" files on weekdays, incomplete tick days), with one CSV row per report and date.
- [`docs/bdi/consolidated_trades_derivatives.md`](docs/bdi/consolidated_trades_derivatives.md) — parsed contract of the derivatives consolidated trades, including the settlement price and the units per contract type.
- [`docs/bdi/di_over.md`](docs/bdi/di_over.md) — parsed contract of the DI over: the day the rate refers to versus when it becomes known, the daily factor and its relation to the Selic and to the official DI.
- [`docs/bdi/indexes.md`](docs/bdi/indexes.md) — parsed contract of the daily indexes report (one row per index): points rounded by B3 (not a source for returns), impossible constituent counts since 2026-11-16, repeated lines repaired on read.
- [`docs/bdi/open_positions_equities.md`](docs/bdi/open_positions_equities.md) — parsed contract of the open positions in listed derivatives (one row per instrument): which columns each segment fills, empty as zero versus `-` as not applicable, and the coverage of the archive (continuous only from 2026-11-23).
- [`docs/bdi/di_over_history.md`](docs/bdi/di_over_history.md) — the DI over history since 1986, archived one file per year: layouts, manifest, how the columns changed meaning over time, and the calendar before 2000.
- [`docs/reports_catalog.md`](docs/reports_catalog.md) — simplified reference table (report name in Portuguese/English, section, API identifier).
- [`docs/report_descriptions_en.md`](docs/report_descriptions_en.md) / [`docs/report_descriptions_pt.md`](docs/report_descriptions_pt.md) — a short description of what each report contains, in English and Portuguese.

---

## Roadmap

- **BDI report parsers** — most reports don't have a dedicated parser yet. Adding one is: create `bdi/parsers/_<report_name>.py` with a `read_<report_name>(source) -> pd.DataFrame` function decorated with `@register_parser("<ApiName>")`, following the shape of `_btb_loan_balance.py`, and import the module in `bdi/parsers/__init__.py` — that's the entire integration surface, since `reader.read_bdi_report()` and the
example script both dispatch through the same registry. A good first contribution.
- **Storage backend abstraction** — S3 is currently hardcoded as the only archival/read destination. A `StorageBackend` interface (S3, local disk, others) would let users choose where files are archived and read from, without modifying pipeline or reader code.
- **Notifications** — a lightweight, optional run-summary notifier (email or webhook), reintroduced without hardcoding any specific provider.
- **DERIV example** — a `read_tick_by_tick_parquet.py`-style example for the derivatives feed (`sample_deriv.zip` is already available in `examples/sample_data/`).

---

## Disclaimer

This repository is for research and educational purposes only. It is not affiliated with, endorsed by, or officially connected to B3 (Brasil, Bolsa, Balcão). Market data made available through this project originates from B3's own public Daily Bulletin; users are responsible for complying with B3's terms of use for any data collected. This project does not constitute financial advice.

---

## Status

`b3-data-collector` is an independent, actively maintained project, originally extracted from a larger personal quant research infrastructure. Feedback, questions, and contributions are welcome — feel free to open an issue.