#!/usr/bin/env python3
"""Download archived captures for a domain from the Wayback Machine.

Default behavior targets rockthemountain.com from 2000 to 2009 and downloads
all status 200 captures discovered via the CDX API.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import random
import re
import threading
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urldefrag, urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

CDX_API = "https://web.archive.org/cdx/search/cdx"
WAYBACK_FETCH = "https://web.archive.org/web/{timestamp}id_/{original}"
WAYBACK_AVAILABLE = "https://archive.org/wayback/available"
USER_AGENT = "rtm-wayback-puller/1.0 (+https://web.archive.org/)"

_illegal_path_chars = re.compile(r"[^A-Za-z0-9._/-]+")
_css_url_re = re.compile(r"url\(([^)]+)\)", flags=re.IGNORECASE)
_html_attr_re = re.compile(
    r"(?:href|src|action|data|poster)=[\"']([^\"']+)[\"']",
    flags=re.IGNORECASE,
)


class DownloadState:
    def __init__(self, state_file: Path) -> None:
        self.state_file = state_file
        self._lock = threading.Lock()
        self.completed = set()  # set[(timestamp, original)]
        if self.state_file.exists():
            with self.state_file.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                        key = (obj["timestamp"], obj["original"])
                        self.completed.add(key)
                    except (ValueError, KeyError):
                        continue

    def has(self, timestamp: str, original: str) -> bool:
        return (timestamp, original) in self.completed

    def mark(self, timestamp: str, original: str, out_file: str, status: str) -> None:
        record = {
            "timestamp": timestamp,
            "original": original,
            "output": out_file,
            "status": status,
            "saved_at": int(time.time()),
        }
        with self._lock:
            self.completed.add((timestamp, original))
            with self.state_file.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=True) + "\n")


def http_get(url: str, timeout: int = 30, retries: int = 5, base_backoff: float = 1.0) -> bytes:
    last_err: Optional[Exception] = None
    for attempt in range(retries):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as err:  # noqa: BLE001
            last_err = err
            backoff = min(60, (base_backoff * (2 ** attempt)) + random.random())
            time.sleep(backoff)
    raise RuntimeError(f"Failed GET {url}: {last_err}")


def wayback_closest_timestamp(original: str, timestamp: str) -> Optional[str]:
    q = urlencode({"url": original, "timestamp": timestamp})
    raw = http_get(f"{WAYBACK_AVAILABLE}?{q}", timeout=30, retries=3)
    obj = json.loads(raw.decode("utf-8", errors="replace"))
    snapshots = obj.get("archived_snapshots", {})
    closest = snapshots.get("closest")
    if not closest:
        return None
    ts = closest.get("timestamp")
    if isinstance(ts, str) and ts:
        return ts
    return None


def cdx_num_pages(base_params: Dict[str, str], cdx_timeout: int, cdx_retries: int) -> int:
    params = dict(base_params)
    params["showNumPages"] = "true"
    q = urlencode(params)
    raw = http_get(
        f"{CDX_API}?{q}",
        timeout=cdx_timeout,
        retries=cdx_retries,
        base_backoff=2.0,
    ).decode("utf-8", errors="replace").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        # Fallback: assume one page and let downstream parse handle empty results.
        return 1


def cdx_page(
    base_params: Dict[str, str],
    page: int,
    cdx_timeout: int,
    cdx_retries: int,
) -> List[Dict[str, str]]:
    params = dict(base_params)
    params["page"] = str(page)
    q = urlencode(params)
    raw = http_get(
        f"{CDX_API}?{q}",
        timeout=cdx_timeout,
        retries=cdx_retries,
        base_backoff=2.0,
    ).decode("utf-8", errors="replace")
    rows = json.loads(raw)
    if not rows:
        return []
    header = rows[0]
    out: List[Dict[str, str]] = []
    for row in rows[1:]:
        out.append(dict(zip(header, row)))
    return out


def iter_cdx_rows(
    domain: str,
    year_from: int,
    year_to: int,
    include_subdomains: bool,
    collapse_digest: bool,
    cdx_timeout: int,
    cdx_retries: int,
) -> Iterable[Dict[str, str]]:
    base_params: Dict[str, str] = {
        "url": f"{domain}/*",
        "output": "json",
        "fl": "timestamp,original,mimetype,statuscode,digest,length",
        "filter": "statuscode:200",
        "from": str(year_from),
        "to": str(year_to),
        "limit": "10000",
    }

    if include_subdomains:
        base_params["matchType"] = "domain"

    if collapse_digest:
        base_params["collapse"] = "digest"

    pages = cdx_num_pages(base_params, cdx_timeout=cdx_timeout, cdx_retries=cdx_retries)
    for page in range(pages):
        rows = cdx_page(
            base_params,
            page,
            cdx_timeout=cdx_timeout,
            cdx_retries=cdx_retries,
        )
        if not rows:
            continue
        for row in rows:
            # Skip synthetic revisit placeholders.
            if row.get("mimetype") == "warc/revisit":
                continue
            original = row.get("original", "")
            if not (original.startswith("http://") or original.startswith("https://")):
                continue
            if not row.get("timestamp"):
                continue
            yield row


def safe_output_path(base_out: Path, timestamp: str, original: str, mimetype: str) -> Path:
    parsed = urlparse(original)
    host = parsed.netloc.lower().replace(":", "_")

    path = parsed.path or "/"
    if path.endswith("/"):
        path += "index.html"

    # If this looks like html but has no suffix, add one for easier browsing.
    name = Path(path).name
    if "." not in name and (mimetype.startswith("text/html") or mimetype == ""):
        path += ".html"

    safe = _illegal_path_chars.sub("_", path)
    safe = re.sub(r"/+", "/", safe)
    safe = safe.lstrip("/")
    if not safe:
        safe = "index.html"

    if parsed.query:
        qhash = hashlib.sha1(parsed.query.encode("utf-8")).hexdigest()[:10]
        p = Path(safe)
        safe = f"{p.stem}__q_{qhash}{p.suffix}"

    return base_out / timestamp / host / safe


def download_one(
    row: Dict[str, str],
    out_dir: Path,
    state: DownloadState,
    dry_run: bool,
    http_timeout: int,
    http_retries: int,
    request_delay: float,
) -> Tuple[bool, str]:
    timestamp = row["timestamp"]
    original = row["original"]
    mimetype = row.get("mimetype", "")

    if state.has(timestamp, original):
        return True, f"SKIP {timestamp} {original}"

    out_file = safe_output_path(out_dir, timestamp, original, mimetype)
    if out_file.exists() and out_file.stat().st_size > 0:
        state.mark(timestamp, original, str(out_file), "existing")
        return True, f"SKIP(existing) {timestamp} {original}"

    url = WAYBACK_FETCH.format(timestamp=timestamp, original=original)
    if dry_run:
        return True, f"DRY {url} -> {out_file}"

    try:
        if request_delay > 0:
            time.sleep(request_delay)
        data = http_get(
            url,
            timeout=http_timeout,
            retries=http_retries,
            base_backoff=1.5,
        )
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with out_file.open("wb") as f:
            f.write(data)
        state.mark(timestamp, original, str(out_file), "downloaded")
        return True, f"OK {timestamp} {original} -> {out_file}"
    except Exception as err:  # noqa: BLE001
        return False, f"ERR {timestamp} {original}: {err}"


def is_probably_html(data: bytes) -> bool:
    sample = data[:4096].lower()
    return b"<html" in sample or b"<!doctype html" in sample or b"<head" in sample


def is_probably_css(url: str, data: bytes) -> bool:
    lower_url = url.lower()
    if lower_url.endswith(".css"):
        return True
    sample = data[:1024].lower()
    return b"{" in sample and b"}" in sample and b"url(" in sample


def extract_links(base_url: str, data: bytes, parse_css: bool) -> List[str]:
    out: List[str] = []

    text = data.decode("utf-8", errors="ignore")
    for m in _html_attr_re.finditer(text):
        raw = m.group(1).strip()
        if not raw:
            continue
        out.append(urljoin(base_url, raw))

    if parse_css:
        for m in _css_url_re.finditer(text):
            raw = m.group(1).strip().strip('"\'')
            if not raw:
                continue
            out.append(urljoin(base_url, raw))

    return out


def should_follow_url(target_url: str, domain: str, include_subdomains: bool) -> bool:
    parsed = urlparse(target_url)
    if parsed.scheme not in ("http", "https"):
        return False

    host = parsed.netloc.lower().split(":", 1)[0]
    root = domain.lower()
    if include_subdomains:
        return host == root or host.endswith("." + root)
    return host == root


def normalize_url_for_queue(url: str) -> str:
    cleaned, _frag = urldefrag(url)
    return cleaned


def fetch_url(
    timestamp: str,
    original: str,
    out_dir: Path,
    state: DownloadState,
    dry_run: bool,
    http_timeout: int,
    http_retries: int,
    request_delay: float,
) -> Tuple[bool, str, Optional[bytes]]:
    out_file = safe_output_path(out_dir, timestamp, original, "")
    if state.has(timestamp, original):
        data: Optional[bytes] = None
        if out_file.exists() and out_file.stat().st_size > 0:
            try:
                data = out_file.read_bytes()
            except OSError:
                data = None
        return True, f"SKIP {timestamp} {original}", data

    if out_file.exists() and out_file.stat().st_size > 0:
        state.mark(timestamp, original, str(out_file), "existing")
        data: Optional[bytes] = None
        try:
            data = out_file.read_bytes()
        except OSError:
            data = None
        return True, f"SKIP(existing) {timestamp} {original}", data

    url = WAYBACK_FETCH.format(timestamp=timestamp, original=original)
    if dry_run:
        try:
            if request_delay > 0:
                time.sleep(request_delay)
            data = http_get(
                url,
                timeout=http_timeout,
                retries=http_retries,
                base_backoff=1.5,
            )
            return True, f"DRY {url} -> {out_file}", data
        except RuntimeError as err:
            msg = str(err)
            if "404" not in msg:
                return False, f"ERR {timestamp} {original}: {err}", None
            try:
                closest_ts = wayback_closest_timestamp(original, timestamp)
            except Exception as closest_err:  # noqa: BLE001
                return False, f"ERR {timestamp} {original}: {err}; closest lookup failed: {closest_err}", None
            if not closest_ts or closest_ts == timestamp:
                return False, f"ERR {timestamp} {original}: {err}", None
            fallback_url = WAYBACK_FETCH.format(timestamp=closest_ts, original=original)
            try:
                if request_delay > 0:
                    time.sleep(request_delay)
                data = http_get(
                    fallback_url,
                    timeout=http_timeout,
                    retries=http_retries,
                    base_backoff=1.5,
                )
                return (
                    True,
                    f"DRY(closest:{closest_ts}) {url} -> {safe_output_path(out_dir, closest_ts, original, '')}",
                    data,
                )
            except Exception as fallback_err:  # noqa: BLE001
                return (
                    False,
                    f"ERR {timestamp} {original}: {err}; closest {closest_ts} failed: {fallback_err}",
                    None,
                )

    try:
        fetch_ts = timestamp
        if request_delay > 0:
            time.sleep(request_delay)
        data = http_get(
            url,
            timeout=http_timeout,
            retries=http_retries,
            base_backoff=1.5,
        )
    except RuntimeError as err:
        # If exact timestamp is missing, retry against the closest archived capture.
        msg = str(err)
        if "404" not in msg:
            return False, f"ERR {timestamp} {original}: {err}", None
        try:
            closest_ts = wayback_closest_timestamp(original, timestamp)
        except Exception as closest_err:  # noqa: BLE001
            return False, f"ERR {timestamp} {original}: {err}; closest lookup failed: {closest_err}", None
        if not closest_ts or closest_ts == timestamp:
            return False, f"ERR {timestamp} {original}: {err}", None
        fallback_url = WAYBACK_FETCH.format(timestamp=closest_ts, original=original)
        try:
            if request_delay > 0:
                time.sleep(request_delay)
            data = http_get(
                fallback_url,
                timeout=http_timeout,
                retries=http_retries,
                base_backoff=1.5,
            )
            fetch_ts = closest_ts
            out_file = safe_output_path(out_dir, fetch_ts, original, "")
            out_file.parent.mkdir(parents=True, exist_ok=True)
            with out_file.open("wb") as f:
                f.write(data)
            state.mark(fetch_ts, original, str(out_file), "downloaded_closest")
            return (
                True,
                f"OK(closest:{fetch_ts}) {timestamp} {original} -> {out_file}",
                data,
            )
        except Exception as fallback_err:  # noqa: BLE001
            return (
                False,
                f"ERR {timestamp} {original}: {err}; closest {closest_ts} failed: {fallback_err}",
                None,
            )

    try:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        with out_file.open("wb") as f:
            f.write(data)
        state.mark(timestamp, original, str(out_file), "downloaded")
        return True, f"OK {timestamp} {original} -> {out_file}", data
    except Exception as err:  # noqa: BLE001
        return False, f"ERR {timestamp} {original}: {err}", None


def crawl_snapshot(
    row: Dict[str, str],
    out_dir: Path,
    state: DownloadState,
    dry_run: bool,
    domain: str,
    include_subdomains: bool,
    crawl_depth: int,
    crawl_max_pages: int,
    errors_path: Path,
    http_timeout: int,
    http_retries: int,
    request_delay: float,
) -> Tuple[int, int]:
    timestamp = row["timestamp"]
    seed_url = normalize_url_for_queue(row["original"])

    queue: List[Tuple[str, int]] = [(seed_url, 0)]
    seen = {seed_url}
    success = 0
    failed = 0

    while queue and (crawl_max_pages <= 0 or (success + failed) < crawl_max_pages):
        current, depth = queue.pop(0)
        ok, msg, data = fetch_url(
            timestamp,
            current,
            out_dir,
            state,
            dry_run,
            http_timeout=http_timeout,
            http_retries=http_retries,
            request_delay=request_delay,
        )
        print(msg)
        if ok:
            success += 1
        else:
            failed += 1
            with errors_path.open("a", encoding="utf-8") as ef:
                ef.write(msg + "\n")
            continue

        if depth >= crawl_depth:
            continue

        if data is None:
            continue

        parse_css = is_probably_css(current, data)
        if not is_probably_html(data) and not parse_css:
            continue

        for link in extract_links(current, data, parse_css=parse_css):
            candidate = normalize_url_for_queue(link)
            if candidate in seen:
                continue
            if not should_follow_url(candidate, domain, include_subdomains):
                continue
            seen.add(candidate)
            queue.append((candidate, depth + 1))

    return success, failed


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Wayback captures for a domain and date range."
    )
    parser.add_argument("--domain", default="rockthemountain.com")
    parser.add_argument("--from-year", type=int, default=2000)
    parser.add_argument("--to-year", type=int, default=2009)
    parser.add_argument("--output", default="downloads")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument(
        "--no-subdomains",
        action="store_true",
        help="Only fetch captures for the exact domain, not subdomains.",
    )
    parser.add_argument(
        "--collapse-digest",
        action="store_true",
        help="Only keep one capture per unique content digest.",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--max",
        type=int,
        default=0,
        help="Max number of captures to process (0 means all).",
    )
    parser.add_argument(
        "--crawl-depth",
        type=int,
        default=0,
        help="Recursively crawl links per snapshot to this depth (0 disables crawling).",
    )
    parser.add_argument(
        "--crawl-max-pages",
        type=int,
        default=0,
        help="Per-snapshot cap on crawled pages/assets (0 means unlimited).",
    )
    parser.add_argument(
        "--http-timeout",
        type=int,
        default=60,
        help="Timeout in seconds for Wayback content requests.",
    )
    parser.add_argument(
        "--http-retries",
        type=int,
        default=8,
        help="Retry attempts for Wayback content requests.",
    )
    parser.add_argument(
        "--cdx-timeout",
        type=int,
        default=60,
        help="Timeout in seconds for CDX API requests.",
    )
    parser.add_argument(
        "--cdx-retries",
        type=int,
        default=12,
        help="Retry attempts for CDX API requests.",
    )
    parser.add_argument(
        "--request-delay",
        type=float,
        default=0.25,
        help="Delay before each Wayback content request to reduce throttling.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    out_dir = Path(args.output).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    state = DownloadState(out_dir / "download_state.jsonl")
    errors_path = out_dir / "errors.log"

    include_subdomains = not args.no_subdomains

    rows = iter_cdx_rows(
        domain=args.domain,
        year_from=args.from_year,
        year_to=args.to_year,
        include_subdomains=include_subdomains,
        collapse_digest=args.collapse_digest,
        cdx_timeout=max(1, args.cdx_timeout),
        cdx_retries=max(1, args.cdx_retries),
    )

    total = 0
    ok = 0
    failed = 0

    if args.crawl_depth > 0:
        for row in rows:
            total += 1
            s_ok, s_fail = crawl_snapshot(
                row=row,
                out_dir=out_dir,
                state=state,
                dry_run=args.dry_run,
                domain=args.domain,
                include_subdomains=include_subdomains,
                crawl_depth=args.crawl_depth,
                crawl_max_pages=args.crawl_max_pages,
                errors_path=errors_path,
                http_timeout=max(1, args.http_timeout),
                http_retries=max(1, args.http_retries),
                request_delay=max(0.0, args.request_delay),
            )
            ok += s_ok
            failed += s_fail
            if args.max > 0 and total >= args.max:
                break
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = []
            for row in rows:
                total += 1
                futures.append(
                    pool.submit(
                        download_one,
                        row,
                        out_dir,
                        state,
                        args.dry_run,
                        max(1, args.http_timeout),
                        max(1, args.http_retries),
                        max(0.0, args.request_delay),
                    )
                )
                if args.max > 0 and total >= args.max:
                    break

            for fut in concurrent.futures.as_completed(futures):
                success, msg = fut.result()
                print(msg)
                if success:
                    ok += 1
                else:
                    failed += 1
                    with errors_path.open("a", encoding="utf-8") as ef:
                        ef.write(msg + "\n")

    print("\nSummary")
    print(f"Total seed captures queued: {total}")
    print(f"Successful/Skipped: {ok}")
    print(f"Failed: {failed}")
    print(f"Output directory: {out_dir}")
    if failed:
        print(f"Errors logged to: {errors_path}")
    return 0 if failed == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
