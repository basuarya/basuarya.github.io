#!/usr/bin/env python3
"""
Fetch publications from Semantic Scholar and update publications cache.
Run this script to refresh publications data.
Usage: python3 fetch_publications.py
"""

import argparse
import urllib.request
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError

import requests

AUTHOR_ID = "3227042"  # Aryabrata Basu on Semantic Scholar
REPOSITORY_ROOT = os.path.dirname(__file__)
if os.path.basename(REPOSITORY_ROOT) == "docs":
    REPOSITORY_ROOT = os.path.dirname(REPOSITORY_ROOT)
CACHE_FILES = (
    os.path.join(REPOSITORY_ROOT, "publications_cache.json"),
    os.path.join(REPOSITORY_ROOT, "docs", "publications_cache.json"),
)
SCHOLAR_AUTHOR_ID = "ZOgedfAAAAAJ"
SCHOLAR_PROFILE_URL = f"https://scholar.google.com/citations?user={SCHOLAR_AUTHOR_ID}&hl=en"
SCHOLAR_SOURCE = "Google Scholar via SerpAPI"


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

def fetch_google_scholar_stats():
    api_key = os.environ.get("SERPAPI_API_KEY")
    if not api_key:
        raise RuntimeError("SERPAPI_API_KEY is not configured")
    try:
        response = requests.get(
            "https://serpapi.com/search.json",
            params={
                "engine": "google_scholar_author",
                "author_id": SCHOLAR_AUTHOR_ID,
                "hl": "en",
                "api_key": api_key,
            },
            timeout=60,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError("SerpAPI request failed or timed out") from None
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"SerpAPI returned HTTP {response.status_code}")
    try:
        data = response.json()
    except ValueError:
        raise RuntimeError("SerpAPI returned invalid JSON") from None
    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError("SerpAPI returned an error; check the API key and quota")

    metadata = data.get("search_metadata")
    parameters = data.get("search_parameters")
    if not isinstance(metadata, dict) or metadata.get("status") != "Success":
        raise ValueError("SerpAPI returned an unsuccessful search")
    if not isinstance(parameters, dict) or (
        parameters.get("engine") != "google_scholar_author"
        or parameters.get("author_id") != SCHOLAR_AUTHOR_ID
    ):
        raise ValueError("SerpAPI returned results for an unexpected search")
    try:
        created_at = metadata["created_at"].replace(" UTC", "+00:00").replace("Z", "+00:00")
        fetched_at = datetime.fromisoformat(created_at)
        if fetched_at.tzinfo is None or fetched_at > datetime.now(timezone.utc):
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError):
        raise ValueError("SerpAPI returned an invalid search timestamp") from None

    cited_by = data.get("cited_by")
    table = cited_by.get("table") if isinstance(cited_by, dict) else None
    if not isinstance(table, list):
        raise ValueError("SerpAPI returned no Google Scholar citation table")
    names = {"citations": "citationCount", "h_index": "hIndex", "i10_index": "i10Index"}
    all_time, recent = {}, {}
    recent_period = None
    for row in table:
        if not isinstance(row, dict):
            raise ValueError("SerpAPI returned an invalid citation table row")
        labels = set(row) & set(names)
        if not labels:
            continue
        if len(labels) != 1:
            raise ValueError("SerpAPI returned an invalid citation table row")
        label = labels.pop()
        metric = row[label]
        if not isinstance(metric, dict) or names[label] in all_time:
            raise ValueError(f"SerpAPI returned an invalid {label} metric")
        periods = [key for key in metric if isinstance(key, str) and re.fullmatch(r"since_[0-9]{4}", key)]
        if len(periods) != 1 or (recent_period is not None and recent_period != periods[0]):
            raise ValueError("SerpAPI returned an inconsistent recent period")
        recent_period = periods[0]
        values = (metric.get("all"), metric[recent_period])
        if not all(type(value) is int and value >= 0 for value in values):
            raise ValueError(f"SerpAPI returned invalid {label} values")
        all_time[names[label]], recent[names[label]] = values
    if set(all_time) != set(names.values()):
        raise ValueError("SerpAPI returned incomplete Google Scholar metrics")
    return {
        **all_time,
        "recent": recent,
        "recentPeriod": f"Since {recent_period[6:]}",
        "lastUpdated": fetched_at.isoformat(),
    }

def load_cached_stats():
    try:
        with open(CACHE_FILES[0]) as cache_file:
            stats = json.load(cache_file).get("stats", {})
    except (FileNotFoundError, json.JSONDecodeError):
        return None

    required_fields = ("citationCount", "hIndex", "i10Index", "lastUpdated")
    if not isinstance(stats, dict) or not stats.get("source"):
        return None
    if not all(field in stats for field in required_fields):
        return None
    return stats

def build_cache(papers, scholar_stats, cached_stats, scholar_failed=False):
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
    last_updated = datetime.now(timezone.utc).isoformat()
    if scholar_stats:
        stats = {
            "paperCount": len(cleaned),
            **scholar_stats,
            "source": SCHOLAR_SOURCE,
            "profileUrl": SCHOLAR_PROFILE_URL,
            "lastUpdated": scholar_stats.get("lastUpdated", last_updated),
        }
    elif cached_stats:
        stats = {
            **cached_stats,
            "paperCount": len(cleaned),
        }
        if (scholar_failed and str(stats["source"]).startswith("Google Scholar")
                and not stats["source"].endswith("(last successful snapshot)")):
            stats["source"] += " (last successful snapshot)"
    else:
        raise ValueError("No previous metrics are available to preserve")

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

def refresh(refresh_publications=True, refresh_scholar=True):
    failed = False
    papers = scholar_stats = None
    scholar_failed = False
    if refresh_publications:
        print("Fetching publications from Semantic Scholar...")
        try:
            papers = fetch_publications()
        except (HTTPError, URLError, TimeoutError, ValueError, KeyError, OSError) as error:
            papers = None
            failed = True
            print(f"::error::Semantic Scholar data could not be refreshed: {error}")

    if refresh_scholar:
        print("Fetching Google Scholar metrics via SerpAPI...")
        try:
            scholar_stats = fetch_google_scholar_stats()
        except (RuntimeError, ValueError, OSError) as error:
            failed = True
            scholar_failed = True
            print(f"::error::Google Scholar metrics could not be refreshed: {error}")

    if papers is not None:
        cache = build_cache(papers, scholar_stats, load_cached_stats(), scholar_failed)
    elif scholar_stats:
        try:
            with open(CACHE_FILES[0]) as cache_file:
                cache = json.load(cache_file)
            if not isinstance(cache.get("papers"), list) or not isinstance(cache.get("stats"), dict):
                raise ValueError("existing publication cache has an invalid structure")
            cache["stats"].update({
                **scholar_stats,
                "source": SCHOLAR_SOURCE,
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
    parser = argparse.ArgumentParser(description="Refresh cached publication data and Google Scholar metrics.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--publications-only", action="store_true", help="Refresh Semantic Scholar publications only.")
    source.add_argument("--scholar-only", action="store_true", help="Refresh Google Scholar metrics only.")
    args = parser.parse_args()
    try:
        if not refresh(refresh_publications=not args.scholar_only, refresh_scholar=not args.publications_only):
            sys.exit(1)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"::error::Publication cache update failed: {error}", file=sys.stderr)
        sys.exit(1)
