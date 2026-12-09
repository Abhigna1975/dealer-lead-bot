#!/usr/bin/env python3
"""
Offline regression test: serves 5 mock dealership sites on localhost (each mimics a
real platform pattern) and runs leadbot against each one.

    python tests/run_mock_tests.py
"""
import json
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from leadbot import LeadBot, DEFAULT_CONTACT  # noqa: E402

# site -> (port, expected success, what it exercises); a lead must reach the server iff expected success,
# except for sites listed in LEAD_BUT_UNCONFIRMED
SITES = {
    "alpha":   (8701, True,  "Dealer.com-style: inline form, cookie banner, 'thank you' footer noise, newsletter + honeypot decoys"),
    "bravo":   (8702, True,  "DealerOn-style: hidden dropdown nav, promo modal, JS-rendered SRP, ePrice modal, select+consent, POST->redirect"),
    "charlie": (8703, True,  "No 'new' link on homepage (fallback path), form inside iframe, label-less fields, chat-widget decoy"),
    "delta":   (8704, False, "Server returns 500 on submit -> must NOT be reported as confirmed"),
    "foxtrot": (8706, True,  "Real Dealer Inspire pattern: 'Get More Info/Price Options' CTA, Gravity Forms labels, hidden in-form submit + replacement button outside form"),
    "golf":    (8707, True,  "Popup injected 1.5s after CTA click; 'thank you' shows for 0.6s then the popup closes"),
    "hotel":   (8708, False, "Lead POST succeeds but the form just disappears with no message -> must be 'submitted_unconfirmed', not success"),
    "india":   (8709, False, "Inventory behind a Cloudflare-style 'Just a moment...' bot check -> fail fast with a clear reason, never bypass"),
    "juliet":  (8710, True,  "Real Midland pattern: first/last share placeholder 'Enter your name'; site marks spam if first==last or submitted <1.5s after load"),
    "kilo":    (8711, False, "Site rejects every email and re-renders the form with 'There was a problem with your submission' -> must report rejected"),
    "lima":    (8712, True,  "Site rejects @example.com with 'email address entered is invalid' but accepts other domains -> one retry with the fallback email"),
    "mike":    (8713, True,  "Real Toyota SmartPath pattern (Toyota of Greensboro): 'Unlock Price' form; confirmation is '$525 savings unlocked!' + personal sales code"),
    "echo":    (8705, True,  "Query-param SRP, form-less JS widget, two-step form (Next -> Submit)"),
}
LEADS = []
LEAD_BUT_UNCONFIRMED = {"hotel"}


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def guess_type(self, path):
        return "text/html"

    def translate_path(self, path):
        p = Path(super().translate_path(path))
        if p.is_dir() and (p / "index.html").exists():
            return str(p / "index.html")
        return str(p)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.path.startswith("/api/lead-fail"):
            self.send_response(500); self.end_headers(); return
        if self.path.startswith("/api/lead"):
            LEADS.append((self.server.server_port, body))
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(b'{"ok":true}'); return
        if self.path.startswith("/lead-submit"):
            LEADS.append((self.server.server_port, body))
            self.send_response(303); self.send_header("Location", "/thank-you.html"); self.end_headers(); return
        self.send_response(404); self.end_headers()


def main():
    for name, (port, _, _) in SITES.items():
        srv = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(ROOT / "sites" / name)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()

    bot = LeadBot(DEFAULT_CONTACT, out_dir=ROOT / "mock_runs", timeout_s=120, verbose="-v" in sys.argv)
    passed = 0
    for name, (port, expect, desc) in SITES.items():
        r = bot.run(f"http://127.0.0.1:{port}/")
        got_lead = [b for p, b in LEADS if p == port]
        ok = (r.success == expect) and (bool(got_lead) == (expect or name in LEAD_BUT_UNCONFIRMED))
        if name in LEAD_BUT_UNCONFIRMED:
            ok = ok and r.status == "submitted_unconfirmed"
        if got_lead:  # lead must carry the right identity
            ok = ok and any("Test" in b and "Lead" in b and "testlead" in b for b in got_lead)
        if name == "kilo":
            ok = ok and "rejected" in (r.error or "")
        if name == "india":
            ok = ok and "bot protection" in (r.error or "") and r.seconds < 60
        passed += ok
        print(f"{'PASS' if ok else 'FAIL'}  {name:8} status={r.status:22} vdp={r.vdp_url}\n      {desc}\n      evidence={r.evidence or r.error}")
        if not ok:
            print("      log:\n        " + "\n        ".join(r.log[-15:]))
            print(f"      lead bodies: {got_lead}")
    print(f"\n{passed}/{len(SITES)} mock scenarios behaved as expected")
    return 0 if passed == len(SITES) else 1


if __name__ == "__main__":
    sys.exit(main())
