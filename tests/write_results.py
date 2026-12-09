"""Fill the README's final-results table from runs/summary.json (written by leadbot.py -f ...)."""
import json
from pathlib import Path
from urllib.parse import urlparse

rows = json.loads(Path("runs/summary.json").read_text())
ok = sum(r["success"] for r in rows)
lines = [f"**Result: {ok}/{len(rows)} confirmed.**", "",
         "| Dealer site | Result | Vehicle | Evidence / reason |", "|---|---|---|---|"]
for r in rows:
    host = urlparse(r["homepage"]).netloc.replace("www.", "")
    status = {"confirmed": "✅ confirmed", "submitted_unconfirmed": "⚠️ submitted, unconfirmed"}.get(r["status"], "❌ failed")
    why = "; ".join(r["evidence"]) if r["success"] else (r["error"] or "")
    why = why.replace("|", "/")[:160]
    lines.append(f"| {host} | {status} | {(r['vehicle'] or '–').replace('|', '/')[:50]} | {why} |")
table = "\n".join(lines)

readme = Path("README.md").read_text()
assert "FINAL_RESULTS_TABLE" in readme, "table placeholder not found (already filled?)"
Path("README.md").write_text(readme.replace("FINAL_RESULTS_TABLE", table))
print(table)
