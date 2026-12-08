#!/usr/bin/env python3
"""Pull fresh numbers from ClickUp and Google Ads, then build data.json for the dashboard.

Everything account-specific comes live from the ClickUp Client Directory; config.json only
holds field ids, specialists and thresholds. Secrets come ONLY from environment variables
(GitHub Actions secrets) and are never written to disk or printed:
  CLICKUP_TOKEN                   ClickUp API token (read only use)
  GOOGLE_ADS_DEVELOPER_TOKEN      Google Ads API developer token
  GOOGLE_ADS_CLIENT_ID            OAuth client id
  GOOGLE_ADS_CLIENT_SECRET        OAuth client secret
  GOOGLE_ADS_REFRESH_TOKEN        OAuth refresh token (read-only queries only)
  GOOGLE_ADS_LOGIN_CUSTOMER_ID    the MCC (accounts outside it are read with direct access)

Steps:
  1. ClickUp Client Directory: every task with a Google Ads Status, its specialist, account id, budget.
  2. Google Ads, for every Active / Winter Budget account: daily numbers for the last 35 days,
     lifetime totals, and impression share lost to budget (last 30 days). LSA campaigns excluded.
  3. scripts/build_data.py turns that into data.json.
If the Client Directory can't be read, or no Google Ads account can be read, the run fails
and the page keeps showing the last good numbers.

Google Ads account ids stay in the temporary raw file only; they are never published.
"""
import json, os, re, subprocess, sys, tempfile, time, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json")))
CU_TOKEN = os.environ.get("CLICKUP_TOKEN", "").strip()
GA_KEYS = ["GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET",
           "GOOGLE_ADS_REFRESH_TOKEN", "GOOGLE_ADS_LOGIN_CUSTOMER_ID"]
DAYS = 35  # covers last 7, prior 7, last 30 and any month-to-date


# ---------------- ClickUp ----------------
def http_json(url, headers, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(5 * (i + 1))
                continue
            raise RuntimeError(f"ClickUp {e.code}")
        except urllib.error.URLError as e:
            if i < tries - 1:
                time.sleep(5)
                continue
            raise RuntimeError(str(e))


def cu_tasks(list_id):
    tasks, page = [], 0
    while True:
        a = http_json(f"https://api.clickup.com/api/v2/list/{list_id}/task?" +
                      urllib.parse.urlencode({"page": page, "include_closed": "false", "subtasks": "false"}),
                      {"Authorization": CU_TOKEN})
        tasks += a.get("tasks", [])
        if a.get("last_page", True) or not a.get("tasks"):
            return tasks
        page += 1


def directory():
    c = CFG["clickup"]
    out = []
    for t in cu_tasks(c["directory_list_id"]):
        cf = {f["id"]: f for f in t.get("custom_fields", [])}
        st_f = cf.get(c["google_ads_status_field_id"]) or {}
        opts = (st_f.get("type_config") or {}).get("options", [])
        val = st_f.get("value")
        status = next((o["name"] for o in opts if str(val) in (str(o.get("orderindex")), o.get("id"))), "") if val is not None else ""
        if not status:
            continue
        spec = cf.get(c["google_ads_specialist_field_id"], {}).get("value") or []
        out.append({
            "task_id": t["id"],
            "name": re.sub(r"\s*\(\d+\)\s*$", "", t.get("name", "")).strip(),
            "native_status": ((t.get("status") or {}).get("status") or "").lower(),
            "ga_status": status,
            "specialist_ids": [str(u.get("id")) for u in spec],
            "account_id": re.sub(r"\D", "", str(cf.get(c["google_ads_account_id_field_id"], {}).get("value") or "")),
            "budget_text": str(cf.get(c["google_ads_budget_field_id"], {}).get("value") or ""),
            "notes": str(cf.get(c.get("google_ads_notes_field_id", ""), {}).get("value") or "").strip(),
            "date_updated": t.get("date_updated"),
        })
    return out


# ---------------- Google Ads ----------------
def ga_clients():
    from google.ads.googleads.client import GoogleAdsClient
    base = {"developer_token": os.environ["GOOGLE_ADS_DEVELOPER_TOKEN"], "client_id": os.environ["GOOGLE_ADS_CLIENT_ID"],
            "client_secret": os.environ["GOOGLE_ADS_CLIENT_SECRET"], "refresh_token": os.environ["GOOGLE_ADS_REFRESH_TOKEN"],
            "use_proto_plus": True}
    mcc = re.sub(r"\D", "", os.environ["GOOGLE_ADS_LOGIN_CUSTOMER_ID"])
    return mcc, GoogleAdsClient.load_from_dict({**base, "login_customer_id": mcc}), GoogleAdsClient.load_from_dict(base)


def search(client, cid, query):
    svc = client.get_service("GoogleAdsService")  # keep a reference, or the channel closes mid-stream
    return [row for batch in svc.search_stream(customer_id=cid, query=query) for row in batch.results]


NOT_LSA = "campaign.advertising_channel_type != 'LOCAL_SERVICES'"


def account_numbers(client, cid, start, end):
    daily = {}
    for r in search(client, cid, f"""SELECT segments.date, metrics.cost_micros, metrics.conversions, metrics.clicks, metrics.impressions
                                      FROM campaign WHERE segments.date BETWEEN '{start}' AND '{end}' AND {NOT_LSA}"""):
        d = daily.setdefault(r.segments.date, {"spend": 0.0, "leads": 0.0, "clicks": 0, "impr": 0})
        d["spend"] += r.metrics.cost_micros / 1e6
        d["leads"] += r.metrics.conversions
        d["clicks"] += r.metrics.clicks
        d["impr"] += r.metrics.impressions
    life = {"spend": 0.0, "leads": 0.0, "campaigns": 0}
    for r in search(client, cid, f"SELECT campaign.id, metrics.cost_micros, metrics.conversions FROM campaign WHERE {NOT_LSA} AND metrics.cost_micros > 0"):
        life["spend"] += r.metrics.cost_micros / 1e6
        life["leads"] += r.metrics.conversions
        life["campaigns"] += 1
    lost = None
    rows = search(client, cid, f"""SELECT metrics.search_budget_lost_impression_share, metrics.search_impression_share
                                   FROM customer WHERE segments.date BETWEEN '{(datetime.fromisoformat(end) - timedelta(days=29)).date()}' AND '{end}'""")
    if rows and rows[0].metrics.search_impression_share:
        lost = rows[0].metrics.search_budget_lost_impression_share
    return {"daily": daily, "life": life, "budget_lost_is": lost}


def main():
    missing = [k for k in ["CLICKUP_TOKEN"] + GA_KEYS if not os.environ.get(k, "").strip()]
    if missing:
        sys.exit("Missing secret(s): " + ", ".join(missing) + ". Add them under Settings > Secrets and variables > Actions.")

    # 1. Client Directory (a failure here stops the run; the last numbers stay up)
    entries = directory()
    print(f"ClickUp: {len(entries)} Client Directory tasks with a Google Ads Status")

    # 2. Google Ads numbers for every reportable account
    tz = ZoneInfo(CFG.get("display_timezone", "America/Denver"))
    end = datetime.now(tz).date() - timedelta(days=1)  # last full day
    start = end - timedelta(days=DAYS - 1)
    report = set(CFG["clickup"]["report_statuses"])
    ids = sorted({e["account_id"] for e in entries if e["ga_status"] in report and e["account_id"] and e["native_status"] != "churned"})
    mcc, via_mcc, direct = ga_clients()
    under_mcc = {str(r.customer_client.id) for r in search(via_mcc, mcc, "SELECT customer_client.id FROM customer_client WHERE customer_client.level > 0")}
    numbers, ok = {}, 0
    for cid in ids:
        try:
            numbers[cid] = account_numbers(via_mcc if cid in under_mcc else direct, cid, start.isoformat(), end.isoformat())
            ok += 1
        except Exception as e:
            print(f"Google Ads account ending {cid[-4:]}: could not be read ({type(e).__name__})")
            numbers[cid] = {"error": True}
    print(f"Google Ads: {ok} of {len(ids)} accounts read, {start} to {end}")
    if ids and ok == 0:
        sys.exit("No Google Ads account could be read (refresh token expired or revoked?). Last numbers stay up.")

    # RAW_OUT (local testing only) keeps the raw pull so build_data.py can be re-run without re-fetching
    raw = os.environ.get("RAW_OUT") or os.path.join(tempfile.mkdtemp(prefix="raw_"), "raw.json")
    with open(raw, "w") as f:
        json.dump({"start": start.isoformat(), "end": end.isoformat(), "directory": entries, "numbers": numbers}, f)
    subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_data.py"), raw, os.path.join(ROOT, "data.json")], check=True)


if __name__ == "__main__":
    main()
