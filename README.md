# RockTheMountain Wayback Bulk Pull

This workspace contains a downloader that pulls archived captures of `rockthemountain.com` from the Internet Archive Wayback Machine.

Default target range is **2000 through 2009**.

## Files

- `wayback_pull.py`: main downloader script
- `downloads/`: output directory created at runtime
- `downloads/download_state.jsonl`: resume state (one JSON line per finished item)
- `downloads/errors.log`: failures that can be retried

## What it downloads

The script queries the Wayback CDX index for all status `200` captures for:

- `rockthemountain.com/*`
- and (by default) all subdomains using `matchType=domain`

It then downloads each capture from Wayback in raw (`id_`) mode so saved files are direct archived responses.

It also supports recursive crawling per seed snapshot (follow links and asset references from the page) so you can fetch far more than only `index.html`.

If a linked file is missing at the exact seed timestamp, the script automatically asks Wayback for the closest archived timestamp for that URL and downloads that version.

## Quick Start

```bash
python3 wayback_pull.py
```

That command uses:

- `--domain rockthemountain.com`
- `--from-year 2000`
- `--to-year 2009`
- subdomains included
- all captures (no digest collapsing)
- crawl disabled unless `--crawl-depth` is set

## Full Snapshot Spider Mode

To spider each seed capture and pull linked pages/assets:

```bash
python3 wayback_pull.py --max 10 --crawl-depth 3 --crawl-max-pages 2000
```

Meaning:

- `--max 10`: use 10 seed captures from CDX
- `--crawl-depth 3`: follow links up to depth 3 for each seed
- `--crawl-max-pages 2000`: cap pages/assets per seed to avoid runaway pulls

The helper script `run_wayback_pull.sh` now enables crawl mode by default.

For unstable Wayback periods (connection refused / throttling), use stronger retries and pacing:

```bash
./run_wayback_pull.sh --max 10 --crawl-depth 3 --crawl-max-pages 3000 --request-delay 0.5 --http-retries 12 --cdx-retries 16
```

## Recommended First Run (small sample)

```bash
python3 wayback_pull.py --max 25 --workers 4
```

After confirming output looks right, run full:

```bash
python3 wayback_pull.py --workers 6
```

## Useful Options

Only exact domain (no subdomains):

```bash
python3 wayback_pull.py --no-subdomains
```

Reduce duplicates by content digest:

```bash
python3 wayback_pull.py --collapse-digest
```

Dry run (list actions, do not download):

```bash
python3 wayback_pull.py --dry-run --max 50
```

Dry-run crawl sample:

```bash
python3 wayback_pull.py --dry-run --max 3 --crawl-depth 2 --crawl-max-pages 200
```

Reliability tuning flags:

- `--request-delay 0.25`: sleep before each archived-file request
- `--http-retries 8`: retries for archived-file requests
- `--http-timeout 60`: timeout for archived-file requests
- `--cdx-retries 12`: retries for CDX index calls
- `--cdx-timeout 60`: timeout for CDX index calls

Custom output path:

```bash
python3 wayback_pull.py --output /path/to/archive-output
```

## Resume Behavior

The downloader is resumable. If interrupted, rerun the same command and it will skip completed `(timestamp, original)` items based on `download_state.jsonl`.

## Notes

- Wayback responses can be slow; failures are logged and can be retried by rerunning.
- Full 2000-2009 pulls can be large and may take significant time/disk.
