#!/usr/bin/env python3
"""
Fetch publications from Semantic Scholar and update publications cache.
Run this script to refresh publications data.
Usage: python3 fetch_publications.py
"""

import urllib.request
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError

AUTHOR_ID = "3227042"  # Aryabrata Basu on Semantic Scholar
REPOSITORY_ROOT = os.path.dirname(__file__)
CACHE_FILES = (
    os.path.join(REPOSITORY_ROOT, "publications_cache.json"),
    os.path.join(REPOSITORY_ROOT, "docs", "publications_cache.json"),
)
AUTHOR_PROFILE_URL = f"https://www.semanticscholar.org/author/Aryabrata-Basu/{AUTHOR_ID}"
SCHOLAR_PROFILE_URL = "https://scholar.google.com/citations?user=ZOgedfAAAAAJ&hl=en"
SCHOLAR_AUTHOR_ID = "ZOgedfAAAAAJ"
APIFY_URL = (
    "https://api.apify.com/v2/actors/s-r~google-scholar-author-metrics/"
    "run-sync-get-dataset-items?timeout=180&maxTotalChargeUsd=0.02"
)


def fetch_apify_scholar_stats(api_key):
    payload = json.dumps({
        "author_ids": [SCHOLAR_AUTHOR_ID],
        "include_publications": False,
        "include_coauthors": False,
        "hl": "en",
    }).encode("utf-8")
    req = urllib.request.Request(
        APIFY_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    req.add_unredirected_header("Authorization", f"Bearer {api_key}")
    try:
        with urllib.request.urlopen(req, timeout=190) as resp:
            data = json.load(resp)
    except HTTPError as error:
        raise ValueError(f"Apify returned HTTP {error.code}") from None
    except (URLError, TimeoutError, OSError):
        raise ValueError("Apify request failed or timed out") from None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Apify returned invalid JSON") from None

    if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
        raise ValueError("Apify returned no valid author metrics")
    row = data[0]
    if row.get("author_id") != SCHOLAR_AUTHOR_ID:
        raise ValueError("Apify returned metrics for an unexpected author")
    for field in ("citations_all", "h_index_all", "i10_index_all"):
        if type(row.get(field)) is not int or row[field] < 0:
            raise ValueError(f"Apify returned an invalid {field} metric")
    try:
        fetched_at = datetime.fromisoformat(row["fetched_at"].replace("Z", "+00:00"))
        age_seconds = (datetime.now(timezone.utc) - fetched_at).total_seconds()
        if not -300 <= age_seconds <= 86400:
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError):
        raise ValueError("Apify returned an invalid or stale fetch timestamp") from None
    return {
        "citationCount": row["citations_all"],
        "hIndex": row["h_index_all"],
        "i10Index": row["i10_index_all"],
        "lastUpdated": fetched_at.isoformat(),
    }


def fetch_scholar_with_fallback():
    api_key = os.environ.get("APIFY_TOKEN")
    if api_key:
        try:
            return fetch_apify_scholar_stats(api_key)
        except ValueError as error:
            print(f"::warning::{error}; trying direct Google Scholar access.")
    else:
        print("::warning::APIFY_TOKEN is not configured; trying direct Google Scholar access.")
    return fetch_google_scholar_stats()


def fetch_semantic_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(3):
        delay = 2 ** attempt
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.load(resp)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise
            retry_after = error.headers.get("Retry-After", "") if error.headers else ""
            if retry_after.isdigit():
                delay = min(max(int(retry_after), 1), 30)
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(delay)


def fetch_publications():
    url = (
        f"https://api.semanticscholar.org/graph/v1/author/{AUTHOR_ID}/papers"
        f"?fields=title,year,venue,authors,citationCount,externalIds,"
        f"publicationTypes,abstract,openAccessPdf&limit=100"
    )
    data = fetch_semantic_json(url)
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ValueError("Semantic Scholar returned an invalid publication list")
    if not all(isinstance(paper, dict) for paper in data["data"]):
        raise ValueError("Semantic Scholar returned an invalid publication")
    return data["data"]

def fetch_author_stats():
    url = (
        f"https://api.semanticscholar.org/graph/v1/author/{AUTHOR_ID}"
        f"?fields=paperCount,citationCount,hIndex"
    )
    data = fetch_semantic_json(url)
    if not isinstance(data, dict):
        raise ValueError("Semantic Scholar returned invalid author statistics")
    for field in ("paperCount", "citationCount", "hIndex"):
        if type(data.get(field)) is not int or data[field] < 0:
            raise ValueError(f"Semantic Scholar returned an invalid {field}")
    return {field: data[field] for field in ("paperCount", "citationCount", "hIndex")}

def fetch_google_scholar_stats():
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                SCHOLAR_PROFILE_URL,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; publication-metrics-updater/1.0)",
                    "Accept-Language": "en-US,en;q=0.9",
                },
            )
            resp = urllib.request.urlopen(req, timeout=20)
            html = resp.read().decode("utf-8", "ignore")
            table_match = re.search(r'<table id="gsc_rsb_st".*?</table>', html, re.DOTALL)
            if not table_match:
                raise ValueError("Google Scholar stats table was not found in the profile page")
            table = table_match.group(0)

            def extract_metric(label):
                pattern = (
                    r'<tr>\s*<td class="gsc_rsb_sc1">.*?'
                    + re.escape(label)
                    + r'.*?</td>\s*<td class="gsc_rsb_std">\s*([0-9,]+)\s*</td>'
                )
                match = re.search(pattern, table, re.DOTALL)
                if not match:
                    raise ValueError(f"Could not parse Google Scholar metric: {label}")
                return int(match.group(1).replace(",", ""))

            return {
                "citationCount": extract_metric("Citations"),
                "hIndex": extract_metric("h-index"),
                "i10Index": extract_metric("i10-index"),
            }
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            last_error = error
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise last_error

def compute_i10_index(papers):
    return sum(1 for paper in papers if int(paper.get("citations") or 0) >= 10)

def load_cached_google_stats():
    try:
        with open(CACHE_FILES[0]) as cache_file:
            stats = json.load(cache_file).get("stats", {})
    except (FileNotFoundError, json.JSONDecodeError):
        return None

    required_fields = ("citationCount", "hIndex", "i10Index", "lastUpdated")
    if not str(stats.get("source", "")).startswith("Google Scholar"):
        return None
    if not all(field in stats for field in required_fields):
        return None
    return stats

def build_cache(papers, author_stats, scholar_stats, cached_google_stats):
    # Clean and sort papers by year descending
    cleaned = []
    for p in papers:
        doi = (p.get("externalIds") or {}).get("DOI", "")
        doi_url = f"https://doi.org/{doi}" if doi else ""
        pdf_url = ""
        if p.get("openAccessPdf") and p["openAccessPdf"].get("url"):
            pdf_url = p["openAccessPdf"]["url"]

        pub_types = p.get("publicationTypes") or []
        if "Conference" in pub_types:
            pub_type = "Conference"
        elif "Review" in pub_types:
            pub_type = "Review"
        elif "Book" in pub_types:
            pub_type = "Book Chapter"
        else:
            pub_type = "Journal"

        cleaned.append({
            "title": p.get("title", ""),
            "year": p.get("year") or 0,
            "venue": p.get("venue", ""),
            "authors": [a["name"] for a in p.get("authors", [])],
            "citations": p.get("citationCount", 0),
            "doi_url": doi_url,
            "pdf_url": pdf_url,
            "pub_type": pub_type,
            "abstract": (p.get("abstract") or "")[:400],
        })

    cleaned.sort(key=lambda x: x["year"], reverse=True)
    i10_index = compute_i10_index(cleaned)
    last_updated = datetime.now(timezone.utc).isoformat()
    if scholar_stats:
        stats = {
            "paperCount": author_stats["paperCount"],
            "citationCount": int(scholar_stats["citationCount"]),
            "hIndex": int(scholar_stats["hIndex"]),
            "i10Index": int(scholar_stats["i10Index"]),
            "source": "Google Scholar",
            "profileUrl": SCHOLAR_PROFILE_URL,
            "lastUpdated": scholar_stats.get("lastUpdated", last_updated),
        }
    elif cached_google_stats:
        stats = {
            "paperCount": author_stats["paperCount"],
            "citationCount": int(cached_google_stats["citationCount"]),
            "hIndex": int(cached_google_stats["hIndex"]),
            "i10Index": int(cached_google_stats["i10Index"]),
            "source": "Google Scholar (last successful snapshot)",
            "profileUrl": SCHOLAR_PROFILE_URL,
            "lastUpdated": cached_google_stats["lastUpdated"],
        }
    else:
        stats = {
            "paperCount": author_stats["paperCount"],
            "citationCount": author_stats["citationCount"],
            "hIndex": author_stats["hIndex"],
            "i10Index": i10_index,
            "source": "Semantic Scholar",
            "profileUrl": AUTHOR_PROFILE_URL,
            "lastUpdated": last_updated,
        }

    cache = {
        "last_updated": last_updated,
        "author": "Aryabrata Basu",
        "semantic_scholar_id": AUTHOR_ID,
        "source_profile_url": SCHOLAR_PROFILE_URL,
        "stats": stats,
        "total": len(cleaned),
        "papers": cleaned,
    }
    return cache

def write_cache(cache):
    for cache_file in CACHE_FILES:
        directory = os.path.dirname(cache_file)
        file_descriptor, temporary_path = tempfile.mkstemp(
            dir=directory,
            prefix=".publications_cache.",
            suffix=".json",
        )
        try:
            with os.fdopen(file_descriptor, "w") as output:
                json.dump(cache, output, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_path, cache_file)
        except (OSError, TypeError, ValueError):
            if os.path.exists(temporary_path):
                os.unlink(temporary_path)
            raise

def refresh():
    failed = False
    print("Fetching publications from Semantic Scholar...")
    try:
        papers = fetch_publications()
        author_stats = fetch_author_stats()
    except (HTTPError, URLError, TimeoutError, ValueError, KeyError, OSError) as error:
        papers = author_stats = None
        failed = True
        print(f"::error::Semantic Scholar data could not be refreshed: {error}")

    try:
        scholar_stats = fetch_scholar_with_fallback()
    except (HTTPError, URLError, TimeoutError, ValueError, OSError) as error:
        scholar_stats = None
        failed = True
        print(f"::error::Google Scholar metrics could not be refreshed: {error}")

    if papers is not None and author_stats is not None:
        cached_google_stats = load_cached_google_stats()
        cache = build_cache(papers, author_stats, scholar_stats, cached_google_stats)
    elif scholar_stats:
        try:
            with open(CACHE_FILES[0]) as cache_file:
                cache = json.load(cache_file)
            if not isinstance(cache.get("papers"), list) or not isinstance(cache.get("stats"), dict):
                raise ValueError("existing publication cache has an invalid structure")
            cache["stats"].update({
                **scholar_stats,
                "source": "Google Scholar",
                "profileUrl": SCHOLAR_PROFILE_URL,
                "lastUpdated": scholar_stats.get("lastUpdated", datetime.now(timezone.utc).isoformat()),
            })
        except (OSError, ValueError, AttributeError) as error:
            print(f"::error::Cannot update Google Scholar metrics in the existing cache: {error}")
            return False
    else:
        print("Existing cache files were preserved.")
        return False

    write_cache(cache)
    print(f"Saved {cache['total']} publications to {', '.join(CACHE_FILES)}")
    print(f"Publication data updated: {cache['last_updated']}")
    print(
        "Stats: "
        f"{cache['stats']['citationCount']} citations, "
        f"h-index {cache['stats']['hIndex']}, "
        f"i10-index {cache['stats']['i10Index']}"
    )
    return not failed


if __name__ == "__main__":
    try:
        if not refresh():
            sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"::error::Publication cache update failed: {error}", file=sys.stderr)
        sys.exit(1)
