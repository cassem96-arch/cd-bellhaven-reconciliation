# Bellhaven CRM Reconciliation — Writeup

## At a glance

| | |
|---|---|
| **Goal** | Keep a CRM in sync with the company website's list of Bellhaven communities, with a human approving every change before it is written. |
| **Method** | Python scraper (`scrape.py`) → weighted matcher (`pipeline.py`: name similarity 45%, token overlap 25%, address 20%, city 10%; confident at score ≥ 0.6 with address support ≥ 0.7) → local review app (`app.py`) that writes to the CRM only on Approve. |
| **Findings** | 16 website locations vs. 121 CRM accounts:<br>• 12 exact matches (no change), 4 name fixes, 0 creates / 0 re-parents / 0 CHOW splits<br>• Phone numbers differed on 6 of 16 matches but were shown as evidence, not proposed as changes<br>• Ownership churn found: one Monroe, MI facility recorded 3 times; stale duplicates in Port Clinton, OH and Erie, PA |
| **Screenshot** | No screenshot in the repo yet; run `python3 app.py` to see the review queue. Demo script: [DEMO.md](DEMO.md). |
| **How to run** | `python3 pipeline.py` (read-only proposals), then `python3 app.py` and open http://127.0.0.1:8765. See [Running it](#running-it). |

## What was built

| Piece | File | Role |
|---|---|---|
| Scraper | `scrape.py` | Pulls all 16 communities from bellhaven's website (name, address, city, state, zip, care offerings, phone) into `locations.json`. |
| Pipeline | `pipeline.py` | Fetches all 121 CRM accounts, matches each website location to a CRM account, classifies the result, and emits `proposals.json`. Never writes to the CRM. |
| Review app | `app.py` | Local web app (stdlib only, no dependencies). Each proposal is shown with its evidence and the exact API calls it will make. Approve → writes to the CRM immediately; Reject → recorded. Nothing writes without approval. |
| Schedule | `crontab.txt`, `github-actions.yml` (also under `schedule/`) | Daily 06:00 run configuration (either mechanism; not live). |
| State | `state.json` | Every decision, keyed by proposal fingerprint. The pipeline skips decided fingerprints, so daily re-runs never re-propose decided items. The matcher also compares against the *current* CRM state, so changes that already landed produce no new proposal. |

## Matching

Each website location is scored against every CRM facility account:
name similarity (sequence ratio on branding-stripped tokens) 45%, name token
overlap 25%, address (street number + street-name tokens + ZIP) 20%, city 10%.
A match is confident at score ≥ 0.6 with address support ≥ 0.7. The address
weighting matters: "Maplewood Senior Care Center" (Stonebridge, 431 Main St)
scores 0.84 on name alone against Bellhaven of Maplewood, but it is a
*different facility* — the address separates them, and it was correctly not
matched (considered and rejected; it stays untouched).

Care-offering vocabulary is mapped between the two systems
("Short-Term Rehabilitation & Nursing" → Skilled Nursing, "Memory Support"
→ Memory Care). After mapping, all 16 matched facilities agree on care type.
Phone numbers differ on 6 of 16 matches, but the website's numbers are
 visibly synthetic (wrong area codes for the facility's state), so phone
differences are shown as evidence and **not** proposed as changes.

## Results of the run (16 website locations, 121 CRM accounts)

- **12 locations** matched a Bellhaven account exactly — verified, no change.
- **4 name fixes** (same facility, exact address; website carries the current
  name): Sycamore Ridge ("of" → "at"), Ashland ("Health Care Center" →
  "Healthcare Centre"), Grove City ("Rehab and Nursing" → "Rehabilitation &
  Nursing"), The Arbors at Bellhaven – Dayton.
- **0 creates, 0 re-parents, 0 CHOW splits this run** — every website
  location already had a correctly-parented account. The pipeline implements
  all three paths (create for unmatched locations; direct re-parent when a
  match sits under the wrong parent; CHOW split when it also has billing
  history), they simply didn't fire on this data.

## The messy part: accounts the website no longer lists

Grouping all 121 accounts by normalized address exposed the ownership churn
the brief describes:

- **Monroe, MI (750 Stewart Rd)** — the same facility recorded **three
  times**, once per operator (Bellhaven Gardens of Monroe, Cedar Trail of
  Monroe, Monroe Gardens Care Center/Harborview). None has revenue. Proposal:
  the two operator-branded copies become `duplicate_of` the unbranded
  facility record (Monroe Gardens Care Center) and go Inactive. The
  survivor's parent is still genuinely uncertain — three operators each
  claimed it — and the duplicate notes say so; resolving which operator owns
  it today needs a human check beyond the website's evidence.
- **Port Clinton, OH** and **Erie, PA** — a stale Bellhaven-branded record
  sits at the same address as a Harborview-branded record, and neither
  facility is on Bellhaven's website. Proposal: Bellhaven copy marked
  duplicate of the Harborview record + Inactive.
- **Owosso, MI** — "Bellhaven of Owosso" exists twice at the same address
  under Bellhaven (pure duplicate). Loser → duplicate_of + Inactive;
  survivor → flagged Needs Review (below).
- **Sandusky, OH — the CHOW case.** Bellhaven of Sandusky has
  lifetime_revenue $130,000 **and** outstanding AR $5,200, and a Millstone
  record ("Millstone Care of Sandusky") already exists at the same address.
  Per the SOP the Bellhaven account is not re-parented, merged, or
  deactivated: it stays exactly as it is, and `chow_current_account` is set
  to the Millstone account's id, with a note explaining the link. (The SOP's
  create-a-new-account step is unnecessary here because the current
  operator's account already exists; creating another would manufacture a
  fresh duplicate. If it hadn't existed, the pipeline's `chow_split` path
  would have created it.)
- **8 more Bellhaven children appear nowhere on the website** (Alliance,
  Ashtabula, Coldwater, Portsmouth, Chesterton, Riverbend, Sunny Acres, and
  the Owosso survivor). No new owner is evidenced for any of them, so nothing
  is re-parented on a guess. Proposal: status → **Needs Review** with a note
  ("not listed on Bellhaven's website; ownership unverified"), which takes
  them out of the sales team's active Bellhaven book without destroying
  anything.
- **3 accounts carry the Bellhaven name but sit under other parents**
  (Crossings of Lima/Harborview; Marietta and Tiffin/Cedar Trail) and are
  not on Bellhaven's website. Most likely sold with the name not yet
  rebranded — Marietta ($51,250 rev, $3,800 AR) and Tiffin ($84,000 rev,
  $12,400 AR) have billing history, one more reason not to yank them into
  Bellhaven on a name match alone. Proposal: **Needs Review** flag with the
  reasoning in the note; no parent change.

Total: **21 proposals** — 4 name updates, 5 duplicates, 1 CHOW link,
11 Needs Review flags.

## Judgment calls worth naming

1. Website = source of truth for *Bellhaven's current portfolio and facility
   names only* — not for phones, and not for who owns a facility Bellhaven
   no longer lists.
2. Absence from the website is treated as "verify", not "delete": Needs
   Review + note, never Inactive, when there is no evidence of a successor.
   Inactive is reserved for duplicates, where a surviving record exists.
3. Revenue/AR is checked before *any* parent-affecting action, per the SOP;
   it fired exactly once (Sandusky) and changed the action from a merge-style
   cleanup to a preserve-and-link.
4. Duplicate survivors are picked deterministically (revenue history first,
   then Active status, then unbranded name, then id) so re-runs agree.

## Running it

```
export BELLHAVEN_TOKEN=...        # or put it in .env
python3 pipeline.py               # regenerate proposals (read-only)
python3 app.py                    # review at http://127.0.0.1:8765
```

Time spent: ~1 hour (pipeline + app + review of the evidence).
