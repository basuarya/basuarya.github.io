import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

import requests

import fetch_publications as publications


class ScholarTests(unittest.TestCase):
    def setUp(self):
        self.timestamp = (datetime.now(timezone.utc) - timedelta(minutes=5)).replace(microsecond=0)
        self.response = {
            "search_metadata": {
                "status": "Success",
                "created_at": self.timestamp.strftime("%Y-%m-%d %H:%M:%S UTC"),
            },
            "search_parameters": {
                "engine": "google_scholar_author",
                "author_id": publications.SCHOLAR_AUTHOR_ID,
            },
            "cited_by": {"table": [
                {"citations": {"all": 1501, "since_2021": 800}},
                {"h_index": {"all": 11, "since_2021": 8}},
                {"i10_index": {"all": 12, "since_2021": 9}},
            ]},
        }
        patcher = patch.dict(publications.os.environ, {"SERPAPI_API_KEY": "test-key"})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_extracts_six_metrics_and_reporting_period(self):
        response = Mock(status_code=200)
        response.json.return_value = self.response
        with patch.object(publications.requests, "get", return_value=response) as request:
            stats = publications.fetch_google_scholar_stats()
        request.assert_called_once_with(
            "https://serpapi.com/search.json",
            params={"engine": "google_scholar_author", "author_id": publications.SCHOLAR_AUTHOR_ID,
                    "hl": "en", "api_key": "test-key"},
            timeout=60, allow_redirects=False,
        )
        self.assertEqual((stats["citationCount"], stats["hIndex"], stats["i10Index"]), (1501, 11, 12))
        self.assertEqual(stats["recent"], {"citationCount": 800, "hIndex": 8, "i10Index": 9})
        self.assertEqual(stats["recentPeriod"], "Since 2021")
        self.assertEqual(datetime.fromisoformat(stats["lastUpdated"]), self.timestamp)

    def test_rejects_invalid_or_incomplete_data(self):
        cases = []
        missing = deepcopy(self.response)
        missing["cited_by"]["table"].pop()
        cases.append(missing)
        for value in (None, -1, True, "1501"):
            invalid = deepcopy(self.response)
            invalid["cited_by"]["table"][0]["citations"]["all"] = value
            cases.append(invalid)
        wrong_period = deepcopy(self.response)
        wrong_period["cited_by"]["table"][1]["h_index"] = {"all": 11, "since_2022": 8}
        cases.append(wrong_period)
        wrong_author = deepcopy(self.response)
        wrong_author["search_parameters"]["author_id"] = "wrong"
        cases.append(wrong_author)
        invalid_timestamp = deepcopy(self.response)
        invalid_timestamp["search_metadata"]["created_at"] = "not-a-date"
        cases.append(invalid_timestamp)
        for data in cases:
            response = Mock(status_code=200)
            response.json.return_value = data
            with self.subTest(data=data), patch.object(
                publications.requests, "get", return_value=response
            ), self.assertRaises(ValueError):
                publications.fetch_google_scholar_stats()

    def test_reports_http_errors_without_retrying_or_disclosing_key(self):
        for status in (401, 429, 500):
            response = Mock(status_code=status)
            with self.subTest(status=status), patch.object(
                publications.requests, "get", return_value=response
            ) as request, self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                publications.fetch_google_scholar_stats()
            request.assert_called_once()

    def test_reports_missing_key_and_sanitizes_errors(self):
        with patch.dict(publications.os.environ, {"SERPAPI_API_KEY": ""}), \
             patch.object(publications.requests, "get") as request, \
             self.assertRaisesRegex(RuntimeError, "SERPAPI_API_KEY is not configured"):
            publications.fetch_google_scholar_stats()
        request.assert_not_called()
        with patch.object(publications.requests, "get", side_effect=requests.Timeout("test-key")), \
             self.assertRaises(RuntimeError) as caught:
            publications.fetch_google_scholar_stats()
        self.assertNotIn("test-key", str(caught.exception))
        response = Mock(status_code=200)
        response.json.return_value = {"error": "test-key"}
        with patch.object(publications.requests, "get", return_value=response), \
             self.assertRaises(RuntimeError) as caught:
            publications.fetch_google_scholar_stats()
        self.assertNotIn("test-key", str(caught.exception))


class RefreshTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.paths = (str(Path(self.directory.name) / "root.json"), str(Path(self.directory.name) / "docs.json"))
        self.cache = {
            "last_updated": "2026-11-25T00:00:00+00:00",
            "total": 1,
            "papers": [{"title": "Existing paper", "citations": 1}],
            "stats": {
                "paperCount": 1, "citationCount": 496, "hIndex": 11, "i10Index": 11,
                "source": "Google Scholar", "lastUpdated": "2026-11-26T00:00:00+00:00",
                "recent": {"citationCount": 300, "hIndex": 8, "i10Index": 8},
                "recentPeriod": "Since 2021",
            },
        }
        for path in self.paths:
            Path(path).write_text(json.dumps(self.cache))
        patcher = patch.object(publications, "CACHE_FILES", self.paths)
        patcher.start()
        self.addCleanup(patcher.stop)

    def read_cache(self):
        root = json.loads(Path(self.paths[0]).read_text())
        self.assertEqual(root, json.loads(Path(self.paths[1]).read_text()))
        return root

    def test_scholar_refreshes_independently_when_semantic_fails(self):
        with patch.object(publications, "fetch_publications", side_effect=URLError("unavailable")), \
             patch.object(publications, "fetch_google_scholar_stats", return_value={
                 "citationCount": 501, "hIndex": 11, "i10Index": 11,
             }), redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        cache = self.read_cache()
        self.assertEqual(cache["papers"], self.cache["papers"])
        self.assertEqual(cache["last_updated"], self.cache["last_updated"])
        self.assertEqual(cache["stats"]["citationCount"], 501)
        self.assertNotEqual(cache["stats"]["lastUpdated"], self.cache["stats"]["lastUpdated"])

    def test_preserves_scholar_snapshot_and_reports_failure(self):
        with patch.object(publications, "fetch_publications", return_value=[
                 {"title": "Updated paper", "year": 2026, "externalIds": None},
             ]), \
             patch.object(publications, "fetch_google_scholar_stats", side_effect=RuntimeError("unavailable")), \
             redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        cache = self.read_cache()
        self.assertEqual(cache["papers"][0]["title"], "Updated paper")
        self.assertEqual(cache["stats"]["citationCount"], 496)
        self.assertEqual(cache["stats"]["lastUpdated"], self.cache["stats"]["lastUpdated"])
        self.assertEqual(cache["stats"]["recent"], self.cache["stats"]["recent"])
        self.assertEqual(cache["stats"]["recentPeriod"], self.cache["stats"]["recentPeriod"])
        self.assertEqual(cache["stats"]["source"], "Google Scholar (last successful snapshot)")

    def test_semantic_stats_are_not_mislabeled_as_google_scholar(self):
        self.cache["stats"]["source"] = "Semantic Scholar"
        Path(self.paths[0]).write_text(json.dumps(self.cache))
        with patch.object(publications, "fetch_publications", return_value=[]), \
             patch.object(publications, "fetch_google_scholar_stats", side_effect=ValueError("blocked")), \
             redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        self.assertEqual(self.read_cache()["stats"]["source"], "Semantic Scholar")

    def test_successful_refresh_keeps_provider_timestamp(self):
        fetched_at = datetime.now(timezone.utc).isoformat()
        with patch.object(publications, "fetch_publications", return_value=[
                 {"title": "Updated paper", "year": 2026, "externalIds": None},
             ]), patch.object(publications, "fetch_google_scholar_stats", return_value={
                 "citationCount": 501, "hIndex": 11, "i10Index": 11, "lastUpdated": fetched_at,
             }), redirect_stdout(io.StringIO()):
            self.assertTrue(publications.refresh())
        cache = self.read_cache()
        self.assertEqual(cache["stats"]["lastUpdated"], fetched_at)
        self.assertEqual(cache["stats"]["citationCount"], 501)

    def test_preserves_cache_when_both_sources_fail(self):
        with patch.object(publications, "fetch_publications", side_effect=URLError("unavailable")), \
             patch.object(publications, "fetch_google_scholar_stats", side_effect=RuntimeError("unavailable")), \
             redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        self.assertEqual(self.read_cache(), self.cache)

    def test_scholar_only_preserves_cache_on_failure(self):
        with patch.object(publications, "fetch_publications") as fetch_papers, \
             patch.dict(publications.os.environ, {"SERPAPI_API_KEY": "test-key"}), \
             patch.object(publications.requests, "get", return_value=Mock(
                 status_code=429
             )) as request, redirect_stdout(io.StringIO()) as output:
            self.assertFalse(publications.refresh(refresh_publications=False))
        fetch_papers.assert_not_called()
        request.assert_called_once()
        self.assertIn("HTTP 429", output.getvalue())
        self.assertEqual(self.read_cache(), self.cache)

    def test_scholar_only_updates_all_metrics_without_touching_publications(self):
        stats = {
            "citationCount": 501, "hIndex": 11, "i10Index": 12,
            "recent": {"citationCount": 400, "hIndex": 9, "i10Index": 10},
            "recentPeriod": "Since 2022", "lastUpdated": "2026-12-10T00:00:00+00:00",
        }
        with patch.object(publications, "fetch_publications") as fetch_papers, \
             patch.object(publications, "fetch_google_scholar_stats", return_value=stats), \
             redirect_stdout(io.StringIO()):
            self.assertTrue(publications.refresh(refresh_publications=False))
        fetch_papers.assert_not_called()
        cache = self.read_cache()
        self.assertEqual(cache["papers"], self.cache["papers"])
        self.assertEqual(cache["last_updated"], self.cache["last_updated"])
        for field, value in stats.items():
            self.assertEqual(cache["stats"][field], value)

    def test_publications_only_does_not_request_scholar(self):
        with patch.object(publications, "fetch_publications", return_value=[]), \
             patch.object(publications, "fetch_google_scholar_stats") as fetch_scholar, \
             redirect_stdout(io.StringIO()):
            self.assertTrue(publications.refresh(refresh_scholar=False))
        fetch_scholar.assert_not_called()
        self.assertEqual(self.read_cache()["stats"]["lastUpdated"], self.cache["stats"]["lastUpdated"])


class SemanticScholarTests(unittest.TestCase):
    def test_retries_rate_limit_with_bounded_retry_after(self):
        error = HTTPError("https://example.test", 429, "rate limited", {"Retry-After": "100"}, None)
        with patch.object(publications.urllib.request, "urlopen", side_effect=[
            error, io.BytesIO(b'{"data": []}'),
        ]), patch.object(publications.time, "sleep") as sleep:
            self.assertEqual(publications.fetch_semantic_json("https://example.test"), {"data": []})
        sleep.assert_called_once_with(30)

    def test_rejects_invalid_publication_list(self):
        with patch.object(publications, "fetch_semantic_json", return_value={"paperCount": 1}):
            with self.assertRaises(ValueError):
                publications.fetch_publications()


if __name__ == "__main__":
    unittest.main()
