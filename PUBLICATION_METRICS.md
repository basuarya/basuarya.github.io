# Publication metrics refresh

The GitHub Actions workflow runs every Monday at 04:23 UTC. It refreshes the
publication list from Semantic Scholar and Google Scholar metrics through
SerpAPI's Google Scholar Author API. It makes one SerpAPI request per run
without automatic retries. SerpAPI's
[free plan](https://serpapi.com/pricing) currently includes 250 searches per
month; one weekly request uses at most 5 searches per month before manual runs
or other usage. Check current pricing and your account's usage and renewal settings.
SerpAPI may return a cached result up to one hour old; the site shows the search
timestamp rather than treating retrieval time as a new search.

## Set up the key

1. Create a SerpAPI account on the free plan and obtain its API key.
2. In the repository's **Settings > Secrets and variables > Actions**, add a
   repository secret named `SERPAPI_API_KEY`. Do not commit the key or post it
   in chat.
3. After the workflow is published, run **Refresh publication metrics** from
   the Actions tab. Confirm the run succeeds and compare the site metrics and
   date with the Google Scholar profile.

For a local refresh, install dependencies, set `SERPAPI_API_KEY` securely in
your environment, and run:

```sh
python3 -m pip install -r requirements.txt
python3 fetch_publications.py --scholar-only
```

The command updates both cache copies but does not publish them. Unset the
environment variable when finished. `--publications-only` refreshes the
publication list without using SerpAPI.

The updater validates the search identity, timestamp, and all-time and recent
values for citations, h-index and i10-index. It preserves the previous metrics
and timestamp if the key is missing, the quota is exhausted, or the request or
response fails. The publication list and metrics are updated independently;
the workflow saves successful updates and reports any source failure. The
page reads the same-origin cache and shows the all-time metrics and their date.
SerpAPI and Google Scholar can still fail, so freshness is not guaranteed.

Run regression tests with `python3 -m unittest discover -s tests`.
