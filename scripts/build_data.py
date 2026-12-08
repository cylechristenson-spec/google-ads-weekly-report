#!/usr/bin/env python3
"""Build data.json for the dashboard from the raw ClickUp + Google Ads pull (saved by scripts/fetch_data.py).

Usage: python3 build_data.py RAW_JSON OUT_JSON

Rules:
- Only Client Directory tasks whose Google Ads Status is in config report_statuses (Active, Winter Budget)
  are shown; a native ClickUp status of "churned" always hides the client.
- Every campaign except Local Services (LSA) counts. Leads = Google Ads conversions (primary actions).
- Windows end on the last full day (yesterday, Mountain time): last 7 days, the 7 days before that,
  last 30 days, month to date, and lifetime.
- Cost per lead = spend / leads. Target from config cpl_target.
- Health flags use the thresholds in config flags.
- Google Ads account ids are never written to data.json (the page is public).
"""
import calendar, json, os, re, sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(ROOT, "config.json")))
TARGET = CFG["cpl_target"]
FL = CFG["flags"]


def r2(v):
    return round(v + 0.0, 2)


def cpl(s, l):
    return r2(s / l) if l > 0 else None


def money(v):
    return f"${v:,.0f}"


def parse_budget(text):
    m = re.search(r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b)?", text or "", re.I)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    return v * 1000 if m.group(2) else v


def window(daily, a, b):
    rows = [v for d, v in daily.items() if a <= d <= b]
    s = sum(r["spend"] for r in rows)
    l = sum(r["leads"] for r in rows)
    c = sum(r["clicks"] for r in rows)
    i = sum(r["impr"] for r in rows)
    return {"spend": r2(s), "leads": r2(l), "cpl": cpl(s, l), "clicks": int(c), "impr": int(i),
            "ctr": round(c / i, 4) if i else None, "cpc": r2(s / c) if c else None}


def account_row(e, n, end):
    E = date.fromisoformat(end)
    iso = lambda d: d.isoformat()
    daily = n["daily"]
    w7 = window(daily, iso(E - timedelta(6)), iso(E))
    p7 = window(daily, iso(E - timedelta(13)), iso(E - timedelta(7)))
    w30 = window(daily, iso(E - timedelta(29)), iso(E))
    mtd = window(daily, iso(E.replace(day=1)), iso(E))
    life = n["life"]
    budget = parse_budget(e["budget_text"])
    dim = calendar.monthrange(E.year, E.month)[1]
    pace = None
    if budget:
        # month-to-date spend plus the last-7-day daily run rate for the rest of the month
        projected = mtd["spend"] + w7["spend"] / 7 * (dim - E.day)
        pace = {"budget": budget, "mtd": mtd["spend"], "projected": r2(projected), "ratio": round(projected / budget, 3),
                "day": E.day, "days": dim}
    trend = [{"date": d, "spend": r2(daily[d]["spend"]), "leads": r2(daily[d]["leads"])} for d in sorted(daily)]

    # Health = performance only (red / yellow). Pacing, budget and opportunity are "note" flags.
    flags = []
    if w7["spend"] >= FL["no_lead_spend_7d"] and w7["leads"] == 0:
        flags.append({"level": "red", "text": f"Spent {money(w7['spend'])} with 0 leads in the last 7 days (check conversion tracking)"})
    if w30["cpl"] and w30["cpl"] > TARGET * FL["red_multiple"]:
        flags.append({"level": "red", "text": f"30-day cost per lead {money(w30['cpl'])} is well over the {money(TARGET)} target"})
    elif w30["cpl"] and w30["cpl"] > TARGET:
        flags.append({"level": "yellow", "text": f"30-day cost per lead {money(w30['cpl'])} is over the {money(TARGET)} target"})
    elif w30["spend"] >= TARGET and w30["leads"] == 0:
        flags.append({"level": "red", "text": f"Spent {money(w30['spend'])} with 0 leads in the last 30 days"})
    if w7["spend"] == 0 and e["ga_status"] == "Active":
        flags.append({"level": "yellow", "text": "Spend stopped: $0 in the last 7 days" if p7["spend"] > 0 else "No spend in the last 7 days"})
    if pace and e["ga_status"] == "Active":
        if pace["ratio"] > FL["pace_over"]:
            flags.append({"level": "note", "text": f"Pacing over budget: on track for {money(pace['projected'])} vs {money(budget)}"})
        elif pace["ratio"] < FL["pace_under"]:
            flags.append({"level": "note", "text": f"Pacing under budget: on track for {money(pace['projected'])} vs {money(budget)}"})
    lost = n.get("budget_lost_is")
    if lost is not None and lost >= FL["budget_lost_is"] and w30["cpl"] and w30["cpl"] <= TARGET:
        flags.append({"level": "note", "text": f"Room to grow: under target and losing {lost:.0%} of search impressions to budget"})
    if not budget and e["ga_status"] == "Active":
        flags.append({"level": "note", "text": "No Google Ads Budget in the Client Directory"})
    health = "red" if any(f["level"] == "red" for f in flags) else "yellow" if any(f["level"] == "yellow" for f in flags) else "green"

    return {"account": e["name"], "status": "ok", "ga_status": e["ga_status"], "health": health, "flags": flags,
            "campaigns": life["campaigns"], "w7": w7, "p7": p7, "w30": w30, "mtd": mtd,
            "life": {"spend": r2(life["spend"]), "leads": r2(life["leads"]), "cpl": cpl(life["spend"], life["leads"])},
            "pace": pace, "budget_lost_is": round(lost, 3) if lost is not None else None, "trend": trend}


SUMS = ("w7", "p7", "w30", "mtd", "life")


def totals(rows):
    t = {"clients": len(rows), "flagged": sum(1 for r in rows if r.get("health") in ("red", "yellow")),
         "red": sum(1 for r in rows if r.get("health") == "red")}
    ok = [r for r in rows if r["status"] == "ok"]
    for k in SUMS:
        s = sum(r[k]["spend"] for r in ok)
        l = sum(r[k]["leads"] for r in ok)
        t[k] = {"spend": r2(s), "leads": r2(l), "cpl": cpl(s, l)}
    b = sum(r["pace"]["budget"] for r in ok if r.get("pace"))
    t["budget"] = r2(b)
    return t


def main(raw_path, out):
    raw = json.load(open(raw_path))
    report = set(CFG["clickup"]["report_statuses"])
    onboarding_st = CFG["clickup"]["onboarding_statuses"]
    spec_by_id = {s["clickup_user_id"]: s for s in CFG["specialists"]}
    groups = {s["key"]: [] for s in CFG["specialists"]}
    groups["unassigned"] = []
    seen = set()
    onboarding = []
    now = datetime.now(timezone.utc)

    for e in sorted(raw["directory"], key=lambda e: e["native_status"] == "churned"):
        if e["native_status"] == "churned":
            continue
        specs = [spec_by_id[i] for i in e["specialist_ids"] if i in spec_by_id]
        if e["ga_status"] in onboarding_st:
            upd = int(e["date_updated"]) / 1000 if e.get("date_updated") else None
            onboarding.append({"client": e["name"], "stage": e["ga_status"],
                               "specialist": ", ".join(s["label"] for s in specs) or "Not assigned yet",
                               "budget": e["budget_text"] if parse_budget(e["budget_text"]) else "",
                               "notes": re.sub(r"[ \t]+", " ", e.get("notes", "")).strip()[:1200],
                               "days_idle": (now - datetime.fromtimestamp(upd, timezone.utc)).days if upd else None})
            continue
        if e["ga_status"] not in report:
            continue
        if e["account_id"] and e["account_id"] in seen:
            continue  # duplicate directory task for the same account
        seen.add(e["account_id"])
        n = raw["numbers"].get(e["account_id"]) if e["account_id"] else None
        if n and not n.get("error"):
            row = account_row(e, n, raw["end"])
        else:
            row = {"account": e["name"], "status": "na", "ga_status": e["ga_status"], "health": "na",
                   "flags": [{"level": "info", "text": "No Google Ads Account ID in the Client Directory" if not e["account_id"]
                              else "Google Ads data could not be read on the last update"}]}
        keys = [s["key"] for s in specs] or ["unassigned"]
        for k in keys[:1]:  # one owner per account, first listed specialist
            groups[k].append(row)

    order = {"red": 0, "yellow": 1, "green": 2, "na": 3}
    specialists = []
    for s in CFG["specialists"] + [{"key": "unassigned", "label": "Unassigned", "color": "#64748b"}]:
        rows = groups[s["key"]]
        if s["key"] == "unassigned" and not rows:
            continue
        rows.sort(key=lambda r: (r["status"] == "na", -(r["w30"]["spend"] if r["status"] == "ok" else 0)))
        specialists.append({"key": s["key"], "label": s["label"], "color": s["color"], "totals": totals(rows), "rows": rows})

    all_rows = [r for s in specialists for r in s["rows"]]
    stage_order = {s: i for i, s in enumerate(onboarding_st)}
    onboarding.sort(key=lambda o: (stage_order.get(o["stage"], 9), o["client"]))
    E = date.fromisoformat(raw["end"])
    data = {
        "generated_at": now.isoformat(timespec="seconds"), "target": TARGET,
        # commit the page was built from; an open page that was loaded from an older commit reloads itself
        "page_build": os.environ.get("GITHUB_SHA", ""),
        "windows": {"end": raw["end"], "w7": [(E - timedelta(6)).isoformat(), raw["end"]],
                    "p7": [(E - timedelta(13)).isoformat(), (E - timedelta(7)).isoformat()],
                    "w30": [(E - timedelta(29)).isoformat(), raw["end"]], "mtd": [E.replace(day=1).isoformat(), raw["end"]]},
        "team": totals(all_rows), "specialists": specialists,
        "onboarding": {"clients": onboarding, "stages": {s: sum(1 for o in onboarding if o["stage"] == s) for s in onboarding_st}},
    }
    with open(out, "w") as f:
        json.dump(data, f, indent=1)
    t = data["team"]
    print(f"wrote {out}: {t['clients']} clients, 7d spend {t['w7']['spend']}, 7d leads {t['w7']['leads']}, 7d CPL {t['w7']['cpl']}, {t['flagged']} flagged")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
