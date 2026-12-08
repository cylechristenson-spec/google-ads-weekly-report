# Google Ads Team Dashboard

Public view-only page for the weekly L10: https://cylechristenson-spec.github.io/google-ads-weekly-report/

Modeled on the FB Ads team dashboard (markpillo2022-jn/weekly-report), for the Google Ads team (Cyle, Bryan, Ralph, Nef).

- `index.html` shows `data.json`, checks for new numbers every 10 minutes and has a Refresh button.
- `.github/workflows/refresh.yml` runs about every 30–60 minutes (and on every push): `scripts/fetch_data.py` reads the ClickUp Client Directory and pulls Google Ads numbers, `scripts/build_data.py` writes `data.json`, and the page is redeployed to GitHub Pages. `data.json` is never committed; if a pull fails, nothing deploys and the last good numbers stay up.
- Which clients show: Client Directory "Google Ads Status" = Active or Winter Budget (Onboarding / Build Out / Ready To Go Live appear in the "Getting ready to launch" box), grouped by the "Google Ads Specialist" field. Nothing to edit per client.
- `config.json`: specialists and their ClickUp user ids, ClickUp field ids, the $250 cost per lead target and the health flag thresholds.
- Every campaign except Local Services Ads counts. Leads = Google Ads conversions (primary actions).
- The page is public, so it never contains Google Ads account ids or links into Google Ads.

## Secrets (Settings > Secrets and variables > Actions)

`CLICKUP_TOKEN`, `GOOGLE_ADS_DEVELOPER_TOKEN`, `GOOGLE_ADS_CLIENT_ID`, `GOOGLE_ADS_CLIENT_SECRET`, `GOOGLE_ADS_REFRESH_TOKEN`, `GOOGLE_ADS_LOGIN_CUSTOMER_ID` (the MCC). These are the same credentials the paid-ads-automations repo uses; if the Google refresh token is ever regenerated there, update `GOOGLE_ADS_REFRESH_TOKEN` here too or the refresh stops (the page keeps the last numbers).

## Backup trigger

GitHub's schedule fires unreliably on this repo, so Cyle's Mac also starts the workflow once an hour while it's awake (a launchd agent running `gh workflow run refresh.yml`). If that Mac is off, the GitHub schedule and pushes still refresh the page.

## Pull new numbers now

Open the page with `#owner` once, then use the "Pull new numbers from Google Ads" link (Actions > Refresh dashboard > Run workflow).

## Adding a specialist

Add them to `specialists` in `config.json` with their ClickUp user id and a color. Anyone with Active accounts but no specialist set shows in an "Unassigned" board.
