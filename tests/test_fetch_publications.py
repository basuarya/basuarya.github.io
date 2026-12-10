import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import fetch_publications as publications


class ApifyTests(unittest.TestCase):
    def test_extracts_all_time_metrics(self):
        fetched_at = datetime.now(timezone.utc).isoformat()
        response = [{"author_id": publications.SCHOLAR_AUTHOR_ID, "citations_all": 501,
                     "h_index_all": 11, "i10_index_all": 11, "fetched_at": fetched_at}]
        with patch.object(publications.urllib.request, "urlopen", return_value=io.BytesIO(json.dumps(response).encode())) as request:
            result = publications.fetch_apify_scholar_stats("test-key")
        self.assertEqual(result, {"citationCount": 501, "hIndex": 11, "i10Index": 11, "lastUpdated": fetched_at})
        req = request.call_args.args[0]
        self.assertIn("maxTotalChargeUsd=0.02", req.full_url)
        self.assertNotIn("test-key", req.full_url)
        self.assertEqual(req.get_header("Authorization"), "Bearer test-key")
        self.assertEqual(json.loads(req.data)["author_ids"], [publications.SCHOLAR_AUTHOR_ID])

    def test_rejects_missing_or_invalid_metrics(self):
        valid = {"author_id": publications.SCHOLAR_AUTHOR_ID, "citations_all": 501,
                 "h_index_all": 11, "i10_index_all": 11, "fetched_at": datetime.now(timezone.utc).isoformat()}
        for response in (
            [], [{**valid, "author_id": "wrong"}], [{**valid, "citations_all": -1}],
            [{**valid, "citations_all": True}], [{**valid, "i10_index_all": None}],
            [{**valid, "fetched_at": (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}],
            [{**valid, "fetched_at": "not-a-date"}],
        ):
            with self.subTest(response=response), patch.object(
                publications.urllib.request, "urlopen",
                return_value=io.BytesIO(json.dumps(response).encode()),
            ), self.assertRaises(ValueError):
                publications.fetch_apify_scholar_stats("test-key")

    def test_does_not_retry_uncertain_actor_run(self):
        with patch.object(publications.urllib.request, "urlopen", side_effect=URLError("timeout")) as request:
            with self.assertRaises(ValueError):
                publications.fetch_apify_scholar_stats("test-key")
        request.assert_called_once()

    def test_does_not_expose_key_in_http_errors(self):
        error = HTTPError("https://api.apify.com", 401, "secret-value", {}, None)
        with patch.object(publications.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(ValueError) as caught:
                publications.fetch_apify_scholar_stats("secret-value")
        self.assertEqual(str(caught.exception), "Apify returned HTTP 401")
        self.assertNotIn("secret-value", str(caught.exception))

    def test_falls_back_to_direct_fetch(self):
        stats = {"citationCount": 501, "hIndex": 11, "i10Index": 11}
        with patch.dict(os.environ, {"APIFY_TOKEN": "test-key"}), \
             patch.object(publications, "fetch_apify_scholar_stats", side_effect=ValueError("API unavailable")), \
             patch.object(publications, "fetch_google_scholar_stats", return_value=stats):
            self.assertEqual(publications.fetch_scholar_with_fallback(), stats)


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
             patch.object(publications, "fetch_scholar_with_fallback", return_value={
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
             ]), patch.object(publications, "fetch_author_stats", return_value={
                 "paperCount": 1, "citationCount": 1, "hIndex": 1,
             }), \
             patch.object(publications, "fetch_scholar_with_fallback", side_effect=URLError("unavailable")), \
             redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        cache = self.read_cache()
        self.assertEqual(cache["papers"][0]["title"], "Updated paper")
        self.assertEqual(cache["stats"]["citationCount"], 496)
        self.assertEqual(cache["stats"]["lastUpdated"], self.cache["stats"]["lastUpdated"])
        self.assertEqual(cache["stats"]["source"], "Google Scholar (last successful snapshot)")

    def test_semantic_stats_are_not_mislabeled_as_google_scholar(self):
        self.cache["stats"]["source"] = "Semantic Scholar"
        Path(self.paths[0]).write_text(json.dumps(self.cache))
        self.assertIsNone(publications.load_cached_google_stats())

    def test_successful_refresh_keeps_provider_timestamp(self):
        fetched_at = datetime.now(timezone.utc).isoformat()
        with patch.object(publications, "fetch_publications", return_value=[
                 {"title": "Updated paper", "year": 2026, "externalIds": None},
             ]), patch.object(publications, "fetch_author_stats", return_value={
                 "paperCount": 1, "citationCount": 1, "hIndex": 1,
             }), patch.object(publications, "fetch_scholar_with_fallback", return_value={
                 "citationCount": 501, "hIndex": 11, "i10Index": 11, "lastUpdated": fetched_at,
             }), redirect_stdout(io.StringIO()):
            self.assertTrue(publications.refresh())
        cache = self.read_cache()
        self.assertEqual(cache["stats"]["lastUpdated"], fetched_at)
        self.assertEqual(cache["stats"]["citationCount"], 501)

    def test_preserves_cache_when_both_sources_fail(self):
        with patch.object(publications, "fetch_publications", side_effect=URLError("unavailable")), \
             patch.object(publications, "fetch_scholar_with_fallback", side_effect=URLError("unavailable")), \
             redirect_stdout(io.StringIO()):
            self.assertFalse(publications.refresh())
        self.assertEqual(self.read_cache(), self.cache)


class SemanticScholarTests(unittest.TestCase):
    def test_retries_rate_limit_with_bounded_retry_after(self):
        error = HTTPError("https://example.test", 429, "rate limited", {"Retry-After": "100"}, None)
        with patch.object(publications.urllib.request, "urlopen", side_effect=[
            error, io.BytesIO(b'{"data": []}'),
        ]), patch.object(publications.time, "sleep") as sleep:
            self.assertEqual(publications.fetch_semantic_json("https://example.test"), {"data": []})
        sleep.assert_called_once_with(30)

    def test_rejects_missing_author_stats(self):
        with patch.object(publications, "fetch_semantic_json", return_value={"paperCount": 1}):
            with self.assertRaises(ValueError):
                publications.fetch_author_stats()


if __name__ == "__main__":
    unittest.main()
