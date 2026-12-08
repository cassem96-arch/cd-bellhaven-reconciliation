"""Bellhaven reconciliation review app.

Serves the proposal queue produced by pipeline.py. A reviewer sees each
proposed change with its supporting evidence and can approve or reject it.
Approved proposals are written back to the CRM through the API at the
moment of approval; rejected ones are recorded and never re-proposed.
Nothing writes to the CRM without an explicit approval click.

Decisions persist in state.json; pipeline.py reads it on every run and
skips fingerprints that were already decided (idempotent daily runs).

Run:  BELLHAVEN_TOKEN=... python3 app.py   (http://127.0.0.1:8765)
"""
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://analyst-assessment-production.up.railway.app/api/v1"


def token():
    env = os.environ.get("BELLHAVEN_TOKEN")
    if env:
        return env
    envfile = os.path.join(HERE, ".env")
    if os.path.exists(envfile):
        for line in open(envfile):
            if line.startswith("BELLHAVEN_TOKEN="):
                return line.strip().split("=", 1)[1]
    raise SystemExit("BELLHAVEN_TOKEN not set")


def load_json(name, default):
    path = os.path.join(HERE, name)
    if os.path.exists(path):
        return json.load(open(path))
    return default


def save_state(state):
    json.dump(state, open(os.path.join(HERE, "state.json"), "w"), indent=1)


def api_call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Authorization": f"Bearer {token()}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def execute(actions):
    """Run a proposal's API actions in order. Supports $var substitution
    for ids created by earlier actions (CHOW split flow)."""
    vars_ = {}
    results = []
    for act in actions:
        body = {}
        for k, v in (act.get("body") or {}).items():
            body[k] = vars_.get(v, v) if isinstance(v, str) else v
        resp = api_call(act["method"], act["path"], body if body else None)
        if act.get("save_id_as"):
            new_id = resp.get("account_id") or resp.get("data", {}).get("account_id")
            vars_["$" + act["save_id_as"]] = new_id
        results.append({"action": f"{act['method']} {act['path']}", "ok": True,
                        "response_id": resp.get("account_id", "")})
    return results


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Bellhaven Reconciliation — Review Queue</title>
<style>
body{{font-family:system-ui,Arial,sans-serif;margin:2rem auto;max-width:880px;padding:0 1rem;color:#1c2733}}
.card{{border:1px solid #ccd4dd;border-radius:10px;padding:1rem 1.25rem;margin:1rem 0;background:#fff}}
.kind{{display:inline-block;font-size:.72rem;font-weight:700;letter-spacing:.05em;text-transform:uppercase;
  background:#e8eefc;color:#274b9f;border-radius:4px;padding:.15rem .5rem}}
h1{{font-size:1.4rem}} h2{{font-size:1.05rem;margin:.5rem 0}}
ul{{margin:.4rem 0 .8rem 1.1rem;padding:0}} li{{margin:.25rem 0}}
pre{{background:#f4f6f8;border-radius:6px;padding:.6rem;overflow:auto;font-size:.8rem}}
button{{border:0;border-radius:6px;padding:.5rem 1.1rem;font-weight:600;cursor:pointer;margin-right:.5rem}}
.approve{{background:#1d7a3a;color:#fff}} .reject{{background:#e3e7ec;color:#333}}
.done{{color:#1d7a3a;font-weight:600}} .err{{color:#b3261e}}
</style></head><body>
<h1>Bellhaven Reconciliation — Review Queue</h1>
<p>{summary}</p>
{cards}
<script>
async function decide(fp, decision, el){{
  el.closest('.card').style.opacity=.5;
  const r = await fetch('/decide', {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{fingerprint: fp, decision}})}});
  const d = await r.json();
  el.closest('.card').innerHTML = d.ok
    ? '<p class="done">' + (decision==='approved' ? 'Approved and written to the CRM.' : 'Rejected — recorded, will not be re-proposed.') + '</p>'
    : '<p class="err">Error: ' + (d.error || 'unknown') + '</p>';
}}
</script></body></html>"""


def render():
    proposals = load_json("proposals.json", [])
    state = load_json("state.json", {"decided": {}})
    decided = state.get("decided", {})
    pending = [p for p in proposals if p["fingerprint"] not in decided]
    cards = []
    for p in pending:
        ev = "".join(f"<li>{e}</li>" for e in p["evidence"])
        acts = json.dumps(p["actions"], indent=1)
        cards.append(f"""<div class="card">
          <span class="kind">{p['kind']}</span>
          <h2>{p['title']}</h2>
          <strong>Evidence</strong><ul>{ev}</ul>
          <strong>Proposed API change (runs only on approve)</strong>
          <pre>{acts}</pre>
          <button class="approve" onclick="decide('{p['fingerprint']}','approved',this)">Approve &amp; write to CRM</button>
          <button class="reject" onclick="decide('{p['fingerprint']}','rejected',this)">Reject</button>
        </div>""")
    summary = (f"{len(pending)} proposals awaiting review · "
               f"{len(decided)} already decided (never re-proposed).")
    return PAGE.format(summary=summary, cards="\n".join(cards) or
                       "<p>Queue is empty — everything has been decided.</p>")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body = render().encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/decide":
            self.send_response(404); self.end_headers(); return
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length) or b"{}")
        fp, decision = payload.get("fingerprint"), payload.get("decision")
        proposals = {p["fingerprint"]: p for p in load_json("proposals.json", [])}
        state = load_json("state.json", {"decided": {}})
        out = {"ok": False}
        try:
            if fp not in proposals:
                raise ValueError("unknown proposal")
            results = []
            if decision == "approved":
                results = execute(proposals[fp]["actions"])
            state.setdefault("decided", {})[fp] = {
                "decision": decision, "title": proposals[fp]["title"],
                "results": results}
            save_state(state)
            out = {"ok": True}
        except Exception as e:  # surface API errors to the reviewer, record nothing
            out = {"ok": False, "error": str(e)}
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8765"))
    print(f"Review app on http://127.0.0.1:{port}")
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
