"""Bellhaven CRM reconciliation pipeline.

Steps: scrape the operator website -> pull all CRM accounts -> match each
website location to a CRM account -> classify -> emit review proposals.

Nothing here writes to the CRM. Proposals land in proposals.json and are
applied only when a reviewer approves them in the review app (app.py).

Re-run safety: every proposal carries a stable fingerprint. Fingerprints
already decided (state.json, written by the review app) are never
re-proposed, and the matcher always compares against the *current* CRM
state, so changes that already landed produce no new proposal.

CHOW SOP (from the brief): when an account must move to a different parent,
check lifetime_revenue and outstanding_ar first. If revenue history exists
AND outstanding AR > 0, do NOT re-parent: preserve the old account, create a
new account under the correct parent, and set chow_current_account on the
old account to the new account's id. Otherwise re-parent directly.
"""
import json
import os
import re
import subprocess
import sys
import urllib.request
from difflib import SequenceMatcher

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://analyst-assessment-production.up.railway.app/api/v1"
BELLHAVEN_PARENT_ID = "0015QAPLGS3FVYEEEM"

# Website care-offering vocabulary -> CRM care_type vocabulary.
CARE_MAP = {
    "Assisted Living": "Assisted Living",
    "Memory Support": "Memory Care",
    "Short-Term Rehabilitation & Nursing": "Skilled Nursing",
}

NAME_STOP = {"bellhaven", "the", "at", "of", "senior", "living",
             "healthcare", "health", "centre", "center", "care"}


def token():
    env = os.environ.get("BELLHAVEN_TOKEN")
    if env:
        return env
    envfile = os.path.join(HERE, ".env")
    if os.path.exists(envfile):
        for line in open(envfile):
            if line.startswith("BELLHAVEN_TOKEN="):
                return line.strip().split("=", 1)[1]
    raise SystemExit("BELLHAVEN_TOKEN not set (env var or .env file)")


def api_get(path):
    req = urllib.request.Request(BASE + path,
                                 headers={"Authorization": f"Bearer {token()}"})
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def fetch_accounts():
    out, page = [], 1
    while True:
        d = api_get(f"/accounts?page={page}&page_size=100")
        out.extend(d["data"])
        if len(out) >= d["total"]:
            return out
        page += 1


# ---------- normalization & scoring ----------

def name_tokens(s):
    return {t for t in re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split()
            if t not in NAME_STOP and len(t) > 1}


def street_number(s):
    m = re.match(r"\s*(\d+)", s or "")
    return m.group(1) if m else ""


def street_tokens(s):
    s = re.sub(r"^\s*\d+\s*", "", s or "")
    s = re.sub(r"\b(street|st|avenue|ave|road|rd|boulevard|blvd|lane|ln|drive|dr|court|ct|west|east|north|south|w|e|n|s)\b",
               " ", s.lower())
    return {t for t in re.sub(r"[^a-z0-9 ]", " ", s).split() if len(t) > 1}


def norm_name_key(s):
    """Name key ignoring branding/format words, for duplicate detection."""
    return " ".join(sorted(name_tokens(s)))


def norm_addr_key(street, zipcode):
    return (street_number(street) + "|" +
            " ".join(sorted(street_tokens(street))) + "|" + (zipcode or ""))


def score(loc, a):
    ln, an = name_tokens(loc["name"]), name_tokens(a["name"])
    name_sim = SequenceMatcher(None, " ".join(sorted(ln)),
                               " ".join(sorted(an))).ratio()
    tok_ov = len(ln & an) / max(1, len(ln | an))
    addr = 0.0
    if street_number(loc["street"]) and \
            street_number(loc["street"]) == street_number(a["billing_street"]):
        addr += 0.5
    if street_tokens(loc["street"]) & street_tokens(a["billing_street"]):
        addr += 0.3
    if loc["zip"] and loc["zip"] == a["billing_zip"]:
        addr += 0.2
    city = 1.0 if loc["city"].lower() == (a["billing_city"] or "").lower() else 0.0
    total = name_sim * 0.45 + tok_ov * 0.25 + addr * 0.2 + city * 0.1
    return total, {"name_sim": round(name_sim, 2), "token_overlap": round(tok_ov, 2),
                   "address": round(addr, 2), "city": city}


def addr_evidence(loc, a):
    return (f"website: {loc['street']}, {loc['city']}, {loc['state']} {loc['zip']} | "
            f"CRM: {a['billing_street']}, {a['billing_city']}, {a['billing_state']} {a['billing_zip']}")


def names_equivalent(web_name, crm_name):
    """True only if the names are literally the same modulo case/punctuation.

    The website is the source of truth for a facility's current public name,
    so any real wording difference (e.g. 'Rehab and Nursing' vs
    'Rehabilitation & Nursing', 'Health Care Center' vs 'Healthcare Centre')
    is proposed as a name fix for the reviewer to judge.
    """
    def norm(s):
        return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())).strip()
    return norm(web_name) == norm(crm_name)


# ---------- proposal helpers ----------

def fingerprint(kind, **parts):
    return kind + ":" + ":".join(str(parts[k]) for k in sorted(parts))


def load_decided():
    path = os.path.join(HERE, "state.json")
    if os.path.exists(path):
        return json.load(open(path)).get("decided", {})
    return {}


# ---------- main ----------

def main():
    # 1. Fresh website scrape.
    subprocess.run([sys.executable, os.path.join(HERE, "scrape.py")],
                   cwd=HERE, check=True, capture_output=True)
    locations = json.load(open(os.path.join(HERE, "locations.json")))

    # 2. Current CRM state.
    accounts = fetch_accounts()
    json.dump(accounts, open(os.path.join(HERE, "accounts_all.json"), "w"), indent=1)
    facilities = [a for a in accounts if a.get("parent_id")]
    by_id = {a["account_id"]: a for a in accounts}

    decided = load_decided()
    proposals, report = [], {"verified_ok": [], "notes": []}
    acted = set()  # account ids that already carry a proposal this run

    def add(kind, title, evidence, actions, **fp_parts):
        fp = fingerprint(kind, **fp_parts)
        if fp in decided:
            return
        proposals.append({"fingerprint": fp, "kind": kind, "title": title,
                          "evidence": evidence, "actions": actions})
        if "acct" in fp_parts:
            acted.add(fp_parts["acct"])

    # 3. Match every website location.
    matched_ids = set()
    for loc in locations:
        ranked = sorted(((score(loc, a), a) for a in facilities),
                        key=lambda x: -x[0][0])
        (best_score, parts), best = ranked[0]
        confident = best_score >= 0.6 and parts["address"] >= 0.7
        if not confident:
            add("create_account",
                f"Create CRM account for {loc['name']} (no CRM match found)",
                [f"Website lists this community: {loc['street']}, {loc['city']}, "
                 f"{loc['state']} {loc['zip']}; care: {', '.join(loc['care_offerings'])}.",
                 f"Best CRM candidate scored {best_score:.2f} "
                 f"({best['name']}), below the confidence threshold."],
                [{"method": "POST", "path": "/accounts", "body": {
                    "name": loc["name"], "parent_id": BELLHAVEN_PARENT_ID,
                    "billing_street": loc["street"], "billing_city": loc["city"],
                    "billing_state": loc["state"], "billing_zip": loc["zip"],
                    "care_type": CARE_MAP.get(loc["care_offerings"][0], loc["care_offerings"][0]),
                    "status": "Active", "phone": loc["phone"],
                    "note": f"Created from Bellhaven website listing ({loc['source_url']})."}}],
                loc=loc["slug"])
            continue

        a = best
        matched_ids.add(a["account_id"])
        ev = [f"Match score {best_score:.2f} (name {parts['name_sim']}, "
              f"tokens {parts['token_overlap']}, address {parts['address']}, city {parts['city']}).",
              addr_evidence(loc, a),
              f"Website name: {loc['name']} | CRM name: {a['name']}",
              f"Website care: {', '.join(loc['care_offerings'])} | CRM care_type: {a['care_type']}"]
        if loc["phone"] != a["phone"]:
            ev.append(f"Phone differs (website {loc['phone']} vs CRM {a['phone']}) — "
                      "not proposed for change: website numbers are not treated as authoritative.")

        if a["parent_id"] != BELLHAVEN_PARENT_ID:
            # Facility is Bellhaven's per the website but sits under another parent.
            if a["lifetime_revenue"] > 0 and a["outstanding_ar"] > 0:
                add("chow_split",
                    f"CHOW split: {a['name']} now belongs to Bellhaven (billing history preserved)",
                    ev + [f"CRM parent is {a['parent_name']}, but the facility is on "
                          "Bellhaven's website.",
                          f"lifetime_revenue=${a['lifetime_revenue']} and "
                          f"outstanding_ar=${a['outstanding_ar']} — SOP: do not re-parent. "
                          "Create a new account under Bellhaven and link the old one via "
                          "chow_current_account."],
                    [{"method": "POST", "path": "/accounts", "body": {
                        "name": loc["name"], "parent_id": BELLHAVEN_PARENT_ID,
                        "billing_street": loc["street"], "billing_city": loc["city"],
                        "billing_state": loc["state"], "billing_zip": loc["zip"],
                        "care_type": CARE_MAP.get(loc["care_offerings"][0], loc["care_offerings"][0]),
                        "status": "Active", "phone": loc["phone"],
                        "note": "Created for CHOW: facility now operated by Bellhaven; "
                                "billing history stays on the prior account."},
                      "save_id_as": "new_account_id"},
                     {"method": "PATCH", "path": f"/accounts/{a['account_id']}", "body": {
                         "chow_current_account": "$new_account_id",
                         "note": (a["note"] + " " if a["note"] else "") +
                                 "CHOW: facility moved to Bellhaven; current account linked "
                                 "via chow_current_account. Billing history preserved here."}}],
                    acct=a["account_id"], loc=loc["slug"])
            else:
                add("reparent",
                    f"Re-parent {a['name']} to Bellhaven Senior Living",
                    ev + [f"CRM parent is {a['parent_name']}, but the facility is on "
                          "Bellhaven's website.",
                          f"lifetime_revenue=${a['lifetime_revenue']}, "
                          f"outstanding_ar=${a['outstanding_ar']} — no CHOW split required; "
                          "re-parent directly."],
                    [{"method": "PATCH", "path": f"/accounts/{a['account_id']}",
                      "body": {"parent_id": BELLHAVEN_PARENT_ID}}],
                    acct=a["account_id"], loc=loc["slug"])
            continue

        if not names_equivalent(loc["name"], a["name"]):
            add("update_name",
                f"Update name: {a['name']} → {loc['name']}",
                ev + ["Same facility (address matches exactly); the website carries "
                      "the current name, so the CRM name is outdated."],
                [{"method": "PATCH", "path": f"/accounts/{a['account_id']}",
                  "body": {"name": loc["name"]}}],
                acct=a["account_id"], loc=loc["slug"])
        else:
            report["verified_ok"].append(
                {"location": loc["name"], "account": a["name"],
                 "account_id": a["account_id"], "score": round(best_score, 2)})

    # 4. Same-address clusters among ALL facilities (duplicates / ownership leftovers).
    clusters = {}
    for a in facilities:
        clusters.setdefault(norm_addr_key(a["billing_street"], a["billing_zip"]), []).append(a)
    clustered_ids = set()
    for key, group in clusters.items():
        if len(group) < 2:
            continue
        # A cluster is interesting when it spans parents or duplicates a name.
        names = {norm_name_key(g["name"]) for g in group}
        parents_in = {g["parent_id"] for g in group}
        if len(parents_in) == 1 and len(names) > 1:
            continue  # distinct facilities sharing an address key by coincidence of normalization
        clustered_ids.update(g["account_id"] for g in group)
        bell = [g for g in group if g["parent_id"] == BELLHAVEN_PARENT_ID]
        non_bell = [g for g in group if g["parent_id"] != BELLHAVEN_PARENT_ID]

        # CHOW link: a Bellhaven account with billing history whose facility now
        # has a current-operator record under another parent at the same address.
        for b in bell:
            if b["lifetime_revenue"] > 0 and b["outstanding_ar"] > 0 and non_bell:
                cur = non_bell[0]
                if b["account_id"] in matched_ids:
                    continue
                add("chow_link",
                    f"CHOW link: preserve {b['name']} (billing), point to current operator record",
                    [f"Same address as {cur['name']} ({cur['parent_name']}): "
                     f"{b['billing_street']}, {b['billing_city']}, {b['billing_state']} {b['billing_zip']}.",
                     "The facility is not on Bellhaven's current website; a record under "
                     "the current operator already exists at this address.",
                     f"lifetime_revenue=${b['lifetime_revenue']} and "
                     f"outstanding_ar=${b['outstanding_ar']} — SOP: never re-parent or merge "
                     "this account away. Leave it untouched except linking "
                     "chow_current_account to the current account."],
                    [{"method": "PATCH", "path": f"/accounts/{b['account_id']}", "body": {
                        "chow_current_account": cur["account_id"],
                        "note": (b["note"] + " " if b["note"] else "") +
                                f"CHOW: facility now operates as {cur['name']} "
                                f"({cur['parent_name']}). This account preserved for billing "
                                "history; current account linked via chow_current_account."}}],
                    acct=b["account_id"], other=cur["account_id"])
                clustered_ids.discard(b["account_id"])  # handled; survivor logic below skips it via matched check
                # mark handled so the generic duplicate pass skips this account
                matched_ids.add(b["account_id"])

        # Duplicate resolution inside the cluster: pick ONE survivor.
        remaining = [g for g in group if g["account_id"] not in matched_ids]
        if len(remaining) >= 2:
            def survivor_rank(g):
                # Prefer: has revenue history, then Active, then a name with no
                # operator branding conflict (generic facility name), then id.
                branded = 1 if ("bellhaven" in g["name"].lower() or
                                any(op in g["name"].lower() for op in
                                    ("cedar trail", "harborview", "millstone",
                                     "stonebridge", "juniper"))) else 0
                return (0 if g["lifetime_revenue"] > 0 else 1,
                        0 if g["status"] == "Active" else 1,
                        branded, g["account_id"])
            survivor = sorted(remaining, key=survivor_rank)[0]
            for g in remaining:
                if g["account_id"] == survivor["account_id"]:
                    continue
                add("mark_duplicate",
                    f"Mark {g['name']} as duplicate of {survivor['name']}",
                    [f"Same facility address: {g['billing_street']}, {g['billing_city']}, "
                     f"{g['billing_state']} {g['billing_zip']} — recorded "
                     f"{len(group)} times in the CRM under different names/parents.",
                     f"Survivor: {survivor['name']} ({survivor['parent_name']}). "
                     f"This copy: parent {g['parent_name']}, "
                     f"lifetime_revenue=${g['lifetime_revenue']}, outstanding_ar=${g['outstanding_ar']}.",
                     "Per CRM convention: set duplicate_of_account to the survivor and "
                     "mark Inactive (no merge/delete exists in the API)."],
                    [{"method": "PATCH", "path": f"/accounts/{g['account_id']}", "body": {
                        "duplicate_of_account": survivor["account_id"],
                        "status": "Inactive",
                        "note": (g["note"] + " " if g["note"] else "") +
                                f"Duplicate of {survivor['name']} "
                                f"({survivor['account_id']}); same facility address. "
                                "Marked Inactive."}}],
                    acct=g["account_id"], survivor=survivor["account_id"])
            # Survivor may itself not belong to Bellhaven anymore; the
            # not-on-website pass below will flag it if it is a Bellhaven child.

    # 5. Bellhaven children not on the website and not already handled.
    for a in facilities:
        if a["parent_id"] != BELLHAVEN_PARENT_ID:
            continue
        if a["account_id"] in matched_ids or a["account_id"] in acted:
            continue
        if a["status"] != "Active":
            continue
        add("flag_review",
            f"Flag {a['name']}: under Bellhaven but not on its website",
            [f"CRM: {a['billing_street']}, {a['billing_city']}, {a['billing_state']} "
             f"{a['billing_zip']} | care_type {a['care_type']} | "
             f"lifetime_revenue=${a['lifetime_revenue']}, outstanding_ar=${a['outstanding_ar']}.",
             "This account sits under Bellhaven Senior Living but no matching "
             "community appears on Bellhaven's current website — it may have been "
             "sold, closed, or rebranded. No new owner is evidenced, so no "
             "re-parenting is proposed.",
             "Proposed: status → Needs Review with an explanatory note, so the "
             "sales team stops treating it as a current Bellhaven facility until "
             "ownership is verified."],
            [{"method": "PATCH", "path": f"/accounts/{a['account_id']}", "body": {
                "status": "Needs Review",
                "note": (a["note"] + " " if a["note"] else "") +
                        "Not listed on Bellhaven's website as of the latest "
                        "reconciliation run; ownership unverified. Flagged Needs Review."}}],
            acct=a["account_id"])

    # 6. Bellhaven-named accounts under other parents, not on the website.
    for a in facilities:
        if a["parent_id"] == BELLHAVEN_PARENT_ID:
            continue
        if "bellhaven" not in a["name"].lower():
            continue
        if a["account_id"] in matched_ids or a["account_id"] in acted:
            continue
        if a["status"] != "Active":
            continue
        add("flag_review",
            f"Flag {a['name']}: Bellhaven name under {a['parent_name']}, not on Bellhaven's website",
            [f"CRM parent is {a['parent_name']}; the facility carries the Bellhaven "
             "name but does not appear on Bellhaven's current website.",
             f"lifetime_revenue=${a['lifetime_revenue']}, outstanding_ar=${a['outstanding_ar']}.",
             "Most likely sold to the current parent with the name not yet "
             "rebranded — or mis-parented. The website gives no basis to move it "
             "to Bellhaven, so no re-parenting is proposed; flag for human "
             "verification instead."],
            [{"method": "PATCH", "path": f"/accounts/{a['account_id']}", "body": {
                "status": "Needs Review",
                "note": (a["note"] + " " if a["note"] else "") +
                        "Carries the Bellhaven name but is parented outside Bellhaven "
                        "and is not on Bellhaven's current website; ownership/name "
                        "needs verification. Flagged Needs Review."}}],
            acct=a["account_id"])

    json.dump(proposals, open(os.path.join(HERE, "proposals.json"), "w"), indent=1)
    json.dump(report, open(os.path.join(HERE, "run_report.json"), "w"), indent=1)
    print(f"proposals: {len(proposals)}")
    for p in proposals:
        print(f"  [{p['kind']}] {p['title']}")
    print(f"verified OK (no change): {len(report['verified_ok'])}")


if __name__ == "__main__":
    main()
