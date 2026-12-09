"""Add the fresh-site validation results to README.md.

usage: python tests/add_fresh_results.py runs/fresh_summary.json [runs/summary.json]
  arg 1: summary.json of the single run over tests/fresh_sites.txt
  arg 2: (optional) summary.json of re-runs done after a fix; those rows are reported separately
"""
import json
import sys
from pathlib import Path
from urllib.parse import urlparse


def row(r):
    host = urlparse(r["homepage"]).netloc.replace("www.", "")
    status = {"confirmed": "✅ confirmed", "submitted_unconfirmed": "⚠️ submitted, unconfirmed"}.get(r["status"], "❌ failed")
    why = ("; ".join(r["evidence"]) if r["success"] else (r["error"] or "")).replace("|", "/")[:150]
    return f"| {host} | {status} | {(r['vehicle'] or '–').replace('|', '/')[:45]} | {why} |"


first = json.loads(Path(sys.argv[1]).read_text())
rerun = json.loads(Path(sys.argv[2]).read_text()) if len(sys.argv) > 2 else []
ok = sum(r["success"] for r in first)

parts = [
    "### 3. Fresh-site validation: 10 dealers the tool had never seen",
    "",
    "To check that the tool generalises, rather than being tuned to the sites I debugged on, I ran it once, unattended, "
    "on 10 new dealerships (`tests/fresh_sites.txt`) after all the fixes above.",
    "",
    f"**First pass: {ok}/{len(first)} confirmed.**",
    "",
    "| Dealer site | Result | Vehicle | Evidence / reason |",
    "|---|---|---|---|",
    *[row(r) for r in first],
    "",
]
if rerun:
    parts += [
        "One general gap showed up. On Toyota SmartPath sites (Toyota of Greensboro), the lead was accepted, but the "
        "confirmation reads \"$525 savings unlocked!\" with a personal sales code, wording the tool didn't recognise. "
        "I added it, with the `mike` mock as a regression test, and re-ran only that site:",
        "",
        "| Dealer site | Result | Vehicle | Evidence / reason |",
        "|---|---|---|---|",
        *[row(r) for r in rerun],
        "",
    ]
section = "\n".join(parts) + "\n"

readme = Path("README.md").read_text()
anchor = "### How real-site testing changed the code"
assert anchor in readme and "Fresh-site validation" not in readme, "README not in the expected state"
readme = readme.replace(anchor, section + anchor, 1)
readme = readme.replace("Offline mock suite: 12 scenarios", "Offline mock suite: 13 scenarios")
readme = readme.replace("It serves 12 mock dealership sites", "It serves 13 mock dealership sites")
readme = readme.replace("Result: **12/12**.", "Result: **13/13**.")
lima = next(l for l in readme.splitlines() if l.startswith("| lima |"))
readme = readme.replace(lima, lima + "\n| mike | *Real Toyota SmartPath pattern (Toyota of Greensboro):* \"Unlock Price\" form whose "
                        "confirmation is \"$525 savings unlocked!\" plus a personal sales code | confirmed |")
readme = readme.replace("- **Cloudflare bot check (Folsom).**",
                        "- **Toyota SmartPath confirmations (Greensboro, fresh-site run).** \"Savings unlocked!\" "
                        "and personal sales codes are now recognised as confirmation.\n- **Cloudflare bot check (Folsom).**")
Path("README.md").write_text(readme)
print(section)
