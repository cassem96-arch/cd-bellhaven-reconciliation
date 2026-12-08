# Demo — 2-minute walkthrough script

Record your screen while you review the queue in the review app. Talk
through what you see — polish doesn't matter. Set the recording to
"anyone with the link can view" and paste the link in the submission form.

**Setup:** run `python3 app.py`, open http://127.0.0.1:8765 — the queue
holds exactly two proposals, saved for this recording. Also open the CRM
browser in a second tab.

### The script (≈2 minutes)

1. **Show the queue (20s).** "This is the review queue from my daily
   reconciliation pipeline. It scraped Bellhaven's 16 communities from
   their website, matched them against 121 CRM accounts, and proposed
   changes — nothing writes to the CRM until I approve it here."
2. **Approve one (40s).** Open *"Update name: Bellhaven Rehab and Nursing
   of Grove City → Bellhaven Rehabilitation & Nursing of Grove City."*
   Point at the evidence: same street address and ZIP on the website and
   in the CRM, only the name is outdated. Click **Approve & write to CRM**.
3. **Reject one (30s).** Open *"Update name: Arbors at Bellhaven Dayton →
   The Arbors at Bellhaven - Dayton."* "This one is just formatting — the
   CRM name is fine, so I'm rejecting it. Rejected items are recorded and
   never re-proposed." Click **Reject**.
4. **Show it landed (30s).** Switch to the CRM browser tab, search
   **Grove City**, open the account — the name now reads "Bellhaven
   Rehabilitation & Nursing of Grove City". "That's the approved change,
   live in the CRM."

### What already happened before this recording

The other 19 proposals were reviewed and approved in the same app, so the
CRM is already corrected: 2 name fixes, 5 duplicates marked
(`duplicate_of_account` + Inactive), the Sandusky CHOW link (billing
account preserved, `chow_current_account` set to the current operator's
account), and 11 ownership flags set to Needs Review. Full reasoning in
[WRITEUP.md](WRITEUP.md).

Demo video: <!-- paste the share link here after recording -->
