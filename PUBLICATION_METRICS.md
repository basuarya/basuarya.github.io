# Publication metrics refresh

The daily GitHub Actions workflow refreshes publication data from Semantic Scholar and
Google Scholar metrics through the Apify `s-r/google-scholar-author-metrics` Actor.
It uses direct Google Scholar access as a fallback if Apify is unavailable. External
services can still block requests or return errors, so a successful refresh cannot be
guaranteed.

## Set up the free Apify plan

1. Create an Apify account on its free plan and obtain an API token from its
   **Settings > Integrations** page. Check current pricing and limits.
2. Add the token as an Actions repository secret named `APIFY_TOKEN` under
   **Settings > Secrets and variables > Actions**. Do not commit the token.
3. Run **Refresh publication metrics** from the repository's Actions tab and
   check the run result and the timestamp on the publications page.

Apify's free plan currently includes $5 of monthly usage without a credit card;
service stops if the allowance is exhausted. This third-party Actor currently charges
$0.002 per start and $0.01 per returned profile, so one daily refresh is expected to
fit within that allowance before other usage. Pricing can change. Each run has a
$0.02 charge cap; use the free plan to avoid paid overages. The public Google Scholar
author ID is sent to Apify, and the token is not included in the website or cache.

The workflow saves successful updates even if another source fails, then marks the
run as failed. Failed Google Scholar requests retain the last successful metrics
and their original timestamp. If Semantic Scholar fails, existing publication data
and its timestamp are preserved. Check the Actions log for errors and warnings;
without a configured token, Google Scholar's direct-access restrictions still apply.

Run the local regression tests with `python3 -m unittest discover -s tests`.
