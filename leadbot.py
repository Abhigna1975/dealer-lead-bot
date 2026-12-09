#!/usr/bin/env python3
"""
leadbot - submit a test inquiry on a car dealership website.

Flow:  homepage URL -> new-vehicle inventory page (SRP) -> one vehicle details
page (VDP) -> fill + submit the VDP lead form -> detect confirmation.

Pure heuristics (link/field scoring with regexes). No LLM calls.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Frame, Page, sync_playwright, Error as PWError

# --------------------------------------------------------------------------- #
# Configuration / heuristics
# --------------------------------------------------------------------------- #

DEFAULT_CONTACT = {
    "first": "Test",
    "last": "Lead",
    "email": "testlead@example.com",
    # used only if a site explicitly rejects the primary email (some reject example.com, others silently drop
    # disposable domains, so example.com stays the default and this is a fallback)
    "email_fallback": "testlead.inquiry@mailinator.com",
    "phone": "3125550123",
    "zip": "60601",
    "comments": "This is a test inquiry - please disregard. Is this vehicle still available?",
}

# Words that mean "this link is NOT new-vehicle inventory".
NEG_INV = re.compile(
    r"used|pre-?owned|certified|\bcpo\b|service|parts|special|finance|credit|lease|trade|"
    r"sell|value|incentive|rebate|offer|career|about|research|compare|showroom|blog|review|"
    r"schedule|coupon|accessor|collision|tire|contact|direction|hours|privacy|commercial-fleet",
    re.I,
)
# (regex on href, weight)
NEW_HREF = [
    (r"/new-inventory", 10),
    (r"searchnew", 10),
    (r"/new-vehicles", 9),
    (r"/inventory/new\b", 9),
    (r"/new-cars", 8),
    (r"/new-trucks", 6),
    (r"[?&](type|search|condition|saletype|stocktype|listingtype|status)=new\b", 8),
    (r"/new/?(\?|$)", 6),
    (r"/inventory/?\?.*new", 5),
    (r"\bnew\b", 2),
]
# (regex on link text, weight)
NEW_TEXT = [
    (r"^(all |view all |shop |browse |search |see all )?new (inventory|vehicles?|cars|trucks|cars & trucks)$", 10),
    (r"\bnew inventory\b", 8),
    (r"\b(shop|search|browse|view) (all )?new\b", 7),
    (r"\bnew vehicles?\b", 6),
    (r"\bnew (car |vehicle |[a-z]+ ){0,2}(inventory|vehicles|cars)\b", 7),
    (r"\bnew cars\b", 6),
    (r"^new$", 5),
]
# Common platform SRP paths, tried if no homepage link works.
FALLBACK_SRP_PATHS = [
    "/new-inventory/index.htm",      # Dealer.com
    "/new-vehicles/",                # Dealer Inspire
    "/searchnew.aspx",               # DealerOn
    "/inventory/new",                # misc
    "/new-inventory/",
    "/VehicleSearchResults?search=new",  # Sincro/CDK
    "/new-cars-for-sale",
    "/inventory?type=new",
    "/new",
]

VIN_RE = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])", re.I)
# (regex on href path, weight) for vehicle-details links
VDP_HREF = [
    (r"/new/[^/]+/\d{4}-[^/]+\.htm", 10),                  # Dealer.com
    (r"/(vehicle-?details|vdp|viewdetails|vehicle-info|details)/", 8),
    (r"/inventory/new-\d{4}-", 9),                          # Dealer Inspire
    (r"/new-[a-z0-9-]*\d{4}-[a-z0-9-]+", 7),                # DealerOn-like slugs
    (r"/inventory/[^/?#]*\d{4}[^/?#]*", 5),
    (r"/(auto|vehicle|car)/[^/?#]*\d{4}", 5),
]

CTA_TEXT = re.compile(
    r"check availability|confirm availability|availability|get (an? |my |your |today'?s |best |internet )?e-?price|"
    r"\be-?price\b|request (more )?info|request (a )?quote|get (a )?quote|ask (a )?question|contact (us|dealer|seller)|"
    r"inquire|i\W{0,3}m interested|unlock (the )?price|get (more )?details|request (a )?price|email (us|dealer)|send (a )?message|"
    r"lock in|today['’]?s (price|offer|deal)|more info|price options|best price|instant price|get (my|the|this|today['’]?s) (deal|price|offer)|get this offer",
    re.I,
)
CTA_NEG = re.compile(r"don'?t|no thanks|track price|trade|apply|financ|credit|pre-?qual|payment|calculat|test drive|schedule|chat|text us|call|share|print|compare|save", re.I)

SUCCESS_TEXT = re.compile(
    r"thank\s?you|thanks\b|has been (sent|submitted|received)|have received|we('ve| have) received|"
    r"successfully (sent|submitted)|submission (was )?successful|request (was |has been )?(sent|submitted|received)|"
    r"message (was |has been )?sent|we('ll| will) (be in touch|contact you|get back|reach out|respond)|"
    r"someone will (contact|reach|be in touch)|a (representative|member of our team) will|"
    r"(savings|price|pricing|offer|deal)s? (have |has )?(been )?unlocked|your (personal )?.{0,40}(sales|confirmation) code",
    re.I,
)
SUCCESS_URL = re.compile(r"thank|confirm|success|submitted", re.I)
ERROR_TEXT = re.compile(
    r"spam|problem with your submission|not (been )?sent|rejected|(is |field is )?required|please (enter|provide|correct|fill|select|complete)|invalid|not valid|"
    r"error (occurred|submitting)|something went wrong|try again|could not be (sent|submitted)",
    re.I,
)
LEAD_CLASS = re.compile(r"form-modal|lead-?form|eprice|get-?price|request-?info|confirm-?availability|check-?availability", re.I)
# POSTs to these hosts are analytics/ads beacons, not the lead submission
TRACKER_HOST = re.compile(r"facebook|google|doubleclick|analytics|segment|hotjar|clarity|bing|tiktok|snapchat|pinterest|"
                          r"linkedin|adroll|criteo|quantserve|newrelic|nr-data|sentry|datadog|optimizely|liadm|"
                          r"demdex|omtrdc|adobedtm|cloudflareinsights|pixel|beacon|collect", re.I)
BOT_WALL = re.compile(r"just a moment|performing security verification|checking your browser|verify you are (a )?human|"
                      r"attention required|access denied|request unsuccessful|incapsula|are you a robot|pardon our interruption", re.I)
CHAT_FRAME = re.compile(r"chat|gubagoo|carchat|podium|activengage|livep|contactatonce|messenger|intercom|drift", re.I)


@dataclass
class Result:
    homepage: str
    success: bool = False                 # True only if the site confirmed the submission
    status: str = "not_started"           # confirmed | submitted_unconfirmed | failed
    srp_url: str | None = None
    vdp_url: str | None = None
    vehicle: str | None = None
    form_fields_filled: dict = field(default_factory=dict)
    evidence: list = field(default_factory=list)
    error: str | None = None
    log: list = field(default_factory=list)
    screenshots: list = field(default_factory=list)
    seconds: float = 0.0


# --------------------------------------------------------------------------- #
# In-page JavaScript helpers
# --------------------------------------------------------------------------- #

JS_VIS = r"""
function __vis(el){
  if(!el || !el.getBoundingClientRect) return false;
  const r = el.getBoundingClientRect();
  if(r.width < 2 || r.height < 2) return false;
  for(let p = el; p && p.nodeType === 1; p = p.parentElement){
    const s = getComputedStyle(p);
    if(s.display === 'none' || s.visibility === 'hidden' || parseFloat(s.opacity) === 0) return false;
  }
  return true;
}
"""

JS_LINKS = """
() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
  href: a.href,
  text: (a.innerText || a.textContent || '').trim().replace(/\\s+/g, ' ').slice(0, 120),
  title: (a.getAttribute('title') || '') + ' ' + (a.getAttribute('aria-label') || '')
}))
"""

JS_DISMISS = "() => {" + JS_VIS + r"""
  const rx = /^(accept( all)?( cookies)?|allow( all)?( cookies)?|i accept|agree|got it|ok(ay)?|close|no,? thanks?|no thank you|dismiss|maybe later|not now|continue|x|×|✕)$/i;
  let n = 0;
  const els = document.querySelectorAll('button, a, [role=button], [aria-label], .close, [class*="close"]');
  for (const el of els) {
    if (!__vis(el)) continue;
    const txt = (el.innerText || el.getAttribute('aria-label') || el.getAttribute('title') || '').trim();
    if (!rx.test(txt) && !/close|dismiss/i.test(el.getAttribute('aria-label') || '')) continue;
    // only things inside overlays / fixed layers (modals, cookie bars, promos)
    let fixed = false;
    for (let p = el; p && p !== document.body; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (s.position === 'fixed' || s.position === 'sticky' || p.getAttribute('role') === 'dialog' || /modal|popup|overlay|cookie|consent|banner/i.test(p.className || '')) { fixed = true; break; }
    }
    if (!fixed) continue;
    if (el.tagName === 'A' && el.getAttribute('href') && !/^#|javascript/i.test(el.getAttribute('href'))) continue;
    try { el.click(); n++; } catch (e) {}
    if (n >= 4) break;
  }
  return n;
}"""

JS_FIND_FORMS = "() => {" + JS_VIS + r"""
  document.querySelectorAll('[data-lb-c]').forEach(e => e.removeAttribute('data-lb-c'));
  const containers = new Set(document.querySelectorAll('form'));
  // form-less lead widgets: climb from each email/tel input to an ancestor holding a button
  document.querySelectorAll('input[type=email], input[type=tel], input[name*=mail i]').forEach(inp => {
    if (inp.closest('form')) return;
    // take the highest ancestor that still looks like one widget (so hidden later steps are included)
    let best = null;
    const n = el => el.querySelectorAll('input:not([type=hidden]), textarea, select').length;
    for (let p = inp.parentElement, i = 0; p && p !== document.body && i < 8; p = p.parentElement, i++) {
      if (p.querySelector('form') || n(p) > 14 || p.querySelectorAll('input[type=email], input[name*=mail i]').length > 1) break;
      if (p.querySelector('button, input[type=submit], [role=button]')) best = p;
    }
    if (best) containers.add(best);
  });
  const out = [];
  let idx = 0;
  for (const c of containers) {
    const inputs = Array.from(c.querySelectorAll('input, textarea, select'))
      .filter(e => !['hidden','submit','button','image','reset'].includes((e.type||'').toLowerCase()));
    const visInputs = inputs.filter(__vis);
    const key = e => ((e.name||'') + ' ' + (e.id||'') + ' ' + (e.placeholder||'') + ' ' + (e.getAttribute('aria-label')||'') + ' ' + (e.getAttribute('autocomplete')||'')).toLowerCase();
    const keys = visInputs.map(key).join(' | ');
    const btns = Array.from(c.querySelectorAll('button, input[type=submit], [role=button]')).filter(__vis)
      .map(b => (b.innerText || b.value || b.getAttribute('aria-label') || '').trim()).slice(0, 6);
    c.setAttribute('data-lb-c', String(idx));
    out.push({
      idx: idx++,
      visible: __vis(c) && visInputs.length > 0,
      n_vis: visInputs.length,
      has_email: visInputs.some(e => e.type === 'email' || /mail/.test(key(e))),
      has_password: inputs.some(e => e.type === 'password'),
      has_first: /first|fname|given/.test(keys),
      has_last: /last|lname|surname|family/.test(keys),
      has_name: /name/.test(keys),
      has_phone: visInputs.some(e => e.type === 'tel') || /phone|tel|mobile|cell/.test(keys),
      has_textarea: visInputs.some(e => e.tagName === 'TEXTAREA'),
      action: (c.getAttribute && c.getAttribute('action')) || '',
      buttons: btns,
      text: (c.innerText || '').replace(/\s+/g, ' ').slice(0, 400),
    });
  }
  return out;
}"""

JS_FIELDS = "(c) => {" + JS_VIS + r"""
  const root = document.querySelector('[data-lb-c="' + c + '"]');
  if (!root) return [];
  const labelOf = el => {
    let t = '';
    if (el.id) { const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]'); if (l) t += ' ' + l.innerText; }
    const pl = el.closest('label'); if (pl) t += ' ' + pl.innerText;
    const lb = el.getAttribute('aria-labelledby');
    if (lb) lb.split(/\s+/).forEach(id => { const e = document.getElementById(id); if (e) t += ' ' + e.innerText; });
    if (!t.trim()) { const prev = el.previousElementSibling; if (prev && prev.innerText) t += ' ' + prev.innerText.slice(0, 80); }
    if (!t.trim() && el.parentElement && el.parentElement.querySelectorAll('input, textarea, select').length === 1) {
      const pt = (el.parentElement.innerText || '').trim(); if (pt.length < 80) t += ' ' + pt; }
    return t.replace(/\s+/g, ' ').trim().slice(0, 200);
  };
  const els = Array.from(root.querySelectorAll('input, textarea, select'))
    .filter(e => !['hidden','submit','button','image','reset','file','password'].includes((e.type||'').toLowerCase()));
  return els.map((e, i) => {
    e.setAttribute('data-lb-f', c + '-' + i);
    return {
      sel: '[data-lb-f="' + c + '-' + i + '"]',
      tag: e.tagName.toLowerCase(),
      type: (e.type || '').toLowerCase(),
      name: e.name || '', id: e.id || '',
      placeholder: e.placeholder || '',
      aria: e.getAttribute('aria-label') || '',
      autocomplete: e.getAttribute('autocomplete') || '',
      label: labelOf(e),
      required: e.required || e.getAttribute('aria-required') === 'true' || /\*/.test(labelOf(e)),
      visible: __vis(e) || ((e.type === 'checkbox' || e.type === 'radio') && __vis(e.closest('label') || e.parentElement)),
      value: e.type === 'checkbox' || e.type === 'radio' ? (e.value || '') : (e.value || ''),
      checked: !!e.checked,
      options: e.tagName === 'SELECT' ? Array.from(e.options).map(o => ({v: o.value, t: o.text.trim(), d: o.disabled})) : null,
    };
  });
}"""

JS_SUBMIT_BTNS = "(c) => {" + JS_VIS + r"""
  const root = document.querySelector('[data-lb-c="' + c + '"]');
  if (!root) return [];
  const q = 'button, input[type=submit], input[type=button], [role=button], a.btn, a[class*=button]';
  let btns = Array.from(root.querySelectorAll(q));
  if (!btns.some(__vis)) {  // visible submit may be a sibling of the form inside the modal
    for (let p = root.parentElement, i = 0; p && p !== document.body && i < 5; p = p.parentElement, i++) {
      const near = Array.from(p.querySelectorAll(q)).filter(b => __vis(b) && /submit|send|request|get|confirm|continue/i.test(b.innerText || b.value || ''));
      if (near.length) { btns = near; break; }
    }
  }
  return btns.map((b, i) => {
    b.setAttribute('data-lb-b', c + '-' + i);
    return {sel: '[data-lb-b="' + c + '-' + i + '"]', text: (b.innerText || b.value || b.getAttribute('aria-label') || '').trim().slice(0, 60),
            type: (b.getAttribute('type') || '').toLowerCase(), tag: b.tagName.toLowerCase(), visible: __vis(b)};
  });
}"""

JS_CTAS = "() => {" + JS_VIS + r"""
  document.querySelectorAll('[data-lb-cta]').forEach(e => e.removeAttribute('data-lb-cta'));
  const els = Array.from(document.querySelectorAll('button, a, [role=button], input[type=button]'));
  const out = [];
  els.forEach((e, i) => {
    if (!__vis(e)) return;
    const t = (e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 60) return;
    e.setAttribute('data-lb-cta', String(i));
    out.push({sel: '[data-lb-cta="' + i + '"]', text: t, href: e.getAttribute('href') || '', tag: e.tagName.toLowerCase(),
              cls: (e.className || '').toString() + ' ' + (e.id || '')});
  });
  return out;
}"""

JS_OBSERVE = r"""(pattern) => {
  if (window.__lbObs) return true;
  window.__lbHits = [];
  const rx = new RegExp(pattern, 'i');
  const chat = /chat|messenger|gubagoo|podium|livechat|intercom|drift|copilot/i;
  window.__lbObs = new MutationObserver(ms => {
    for (const m of ms) {
      const nodes = m.type === 'characterData' ? [m.target.parentElement] : Array.from(m.addedNodes);
      for (const n of nodes) {
        if (!n) continue;
        const el = n.nodeType === 1 ? n : n.parentElement;
        const t = ((n.nodeType === 1 ? n.innerText : n.textContent) || '').replace(/\s+/g, ' ').trim();
        if (!t || t.length > 500 || !rx.test(t)) continue;
        let inChat = false;
        for (let p = el; p; p = p.parentElement) {
          if (chat.test((p.id || '') + ' ' + (p.className || '').toString())) { inChat = true; break; }
        }
        if (!inChat) window.__lbHits.push(t.slice(0, 200));
      }
    }
  });
  window.__lbObs.observe(document.documentElement, {childList: true, subtree: true, characterData: true});
  return true;
}"""

JS_VISIBLE_TEXT = "() => (document.body ? document.body.innerText : '')"

JS_ERRORS = "() => {" + JS_VIS + r"""
  const out = [];
  document.querySelectorAll('[class*=error i], [class*=invalid i], [class*=validation i], [class*=feedback i], [role=alert], .help-block, [aria-live]').forEach(e => {
    if (__vis(e)) { const t = (e.innerText || '').trim(); if (t && t.length < 200) out.push(t); }
  });
  document.querySelectorAll('input, textarea, select').forEach(e => {
    try { if (__vis(e) && e.willValidate && !e.checkValidity()) out.push('invalid: ' + (e.name || e.id || e.type) + ' ' + e.validationMessage); } catch (x) {}
  });
  return out.slice(0, 15);
}"""

JS_VEHICLE_TITLE = r"""() => {
  const hs = Array.from(document.querySelectorAll('h1, h2'));
  const h = hs.find(e => /\b(19|20)\d{2}\b/.test(e.innerText)) || hs[0];
  return h ? h.innerText.replace(/\s+/g, ' ').trim().slice(0, 150) : document.title;
}"""


# --------------------------------------------------------------------------- #
# The bot
# --------------------------------------------------------------------------- #

class LeadBot:
    def __init__(self, contact: dict, headed: bool = False, dry_run: bool = False,
                 out_dir: Path = Path("runs"), timeout_s: int = 150, verbose: bool = True):
        self.contact = contact
        self.headed = headed
        self.dry_run = dry_run
        self.out_dir = out_dir
        self.timeout_s = timeout_s
        self.verbose = verbose

    # ---- logging -------------------------------------------------------- #
    def _log(self, res: Result, msg: str):
        line = f"[{time.time() - self._t0:5.1f}s] {msg}"
        res.log.append(line)
        if self.verbose:
            print(line, file=sys.stderr, flush=True)

    def _shot(self, page: Page, res: Result, name: str):
        try:
            path = self._run_dir / f"{len(res.screenshots) + 1:02d}-{name}.png"
            page.screenshot(path=str(path), full_page=False)
            res.screenshots.append(str(path))
        except Exception:
            pass

    # ---- entry ---------------------------------------------------------- #
    def run(self, homepage: str) -> Result:
        if not re.match(r"^https?://", homepage, re.I):
            homepage = "https://" + homepage
        res = Result(homepage=homepage)
        self._t0 = time.time()
        self._walls = 0
        host = urlparse(homepage).netloc.replace(":", "_") or "site"
        self._run_dir = self.out_dir / f"{host}-{time.strftime('%Y%m%d-%H%M%S')}"
        self._run_dir.mkdir(parents=True, exist_ok=True)

        with sync_playwright() as p:
            browser = self._launch(p)
            ctx = browser.new_context(
                viewport={"width": 1400, "height": 900},
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
                locale="en-US",
                ignore_https_errors=True,
            )
            ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
            ctx.set_default_timeout(15000)
            page = ctx.new_page()
            try:
                self._pipeline(page, res)
            except Exception as e:  # never crash the batch
                res.status = "failed"
                res.error = res.error or f"{type(e).__name__}: {e}"
                self._log(res, f"ERROR {res.error}")
                self._shot(page, res, "error")
            finally:
                res.seconds = round(time.time() - self._t0, 1)
                (self._run_dir / "result.json").write_text(json.dumps(asdict(res), indent=2))
                browser.close()
        return res

    def _launch(self, p):
        args = ["--disable-blink-features=AutomationControlled", "--no-first-run"]
        for channel in ("chrome", None):
            try:
                kw = {"headless": not self.headed, "args": args}
                if channel:
                    kw["channel"] = channel
                return p.chromium.launch(**kw)
            except PWError:
                continue
        raise RuntimeError("Could not launch Chrome/Chromium. Run: playwright install chromium")

    # ---- pipeline ------------------------------------------------------- #
    def _pipeline(self, page: Page, res: Result):
        # 1. homepage
        self._log(res, f"open homepage {res.homepage}")
        self._goto(page, res.homepage)
        self._dismiss(page)
        self._shot(page, res, "homepage")
        if self._bot_wall(page):
            res.status, res.error = "failed", "blocked by the site's bot protection (security check page); not bypassed by design"
            self._log(res, res.error)
            return

        # 2. new inventory
        srp = self._find_srp(page, res)
        if not srp:
            if self._walls and not res.error:
                res.error = "blocked by the site's bot protection (security check page); not bypassed by design"
            res.status, res.error = "failed", res.error or "could not find new-vehicle inventory page"
            return
        res.srp_url, vdp_links = srp
        self._shot(page, res, "srp")

        # 3 + 4. VDP and lead form; try up to 3 vehicles if a VDP has no usable form
        for vdp in vdp_links[:3]:
            if time.time() - self._t0 > self.timeout_s:
                break
            res.vdp_url = vdp
            self._log(res, f"open VDP {vdp}")
            self._goto(page, vdp)
            self._dismiss(page)
            res.vehicle = self._safe_eval(page.main_frame, JS_VEHICLE_TITLE) or None
            self._log(res, f"vehicle: {res.vehicle}")
            self._shot(page, res, "vdp")
            found = self._open_lead_form(page, res)
            if not found:
                self._log(res, "no lead form on this VDP, trying another vehicle")
                continue
            page = found[0]  # CTA may have opened a new tab
            self._submit_and_verify(page, res, found[1], found[2])
            return
        res.status = "failed"
        res.error = res.error or "no usable lead form found on vehicle details pages"

    # ---- navigation helpers -------------------------------------------- #
    def _goto(self, page: Page, url: str) -> int | None:
        """Navigate and let the page settle. Returns the HTTP status (None if unknown)."""
        status = None
        try:
            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            status = resp.status if resp else None
        except PWError as e:
            if "Timeout" not in str(e):
                raise
        if status is None or status < 400:
            self._settle(page)
        return status

    @staticmethod
    def _settle(page: Page, ms: int = 6000):
        try:
            page.wait_for_load_state("networkidle", timeout=ms)
        except PWError:
            pass
        page.wait_for_timeout(800)

    def _dismiss(self, page: Page):
        for _ in range(2):
            n = 0
            for fr in page.frames:
                n += self._safe_eval(fr, JS_DISMISS) or 0
            if not n:
                break
            page.wait_for_timeout(600)
        try:
            page.keyboard.press("Escape")
        except PWError:
            pass

    @staticmethod
    def _safe_eval(fr: Frame, js: str, arg=None):
        try:
            return fr.evaluate(js, arg) if arg is not None else fr.evaluate(js)
        except PWError:
            return None

    def _bot_wall(self, page: Page) -> bool:
        info = self._safe_eval(page.main_frame, "() => { const t = document.body ? document.body.innerText : '';"
                                                " return {head: (document.title + ' | ' + t).slice(0, 600), n: t.length}; }") or {}
        # interstitials are short pages; a long page that merely mentions 'access denied' is not one
        return bool(BOT_WALL.search(info.get("head", ""))) and info.get("n", 10**6) < 1500

    @staticmethod
    def _same_site(a: str, b: str) -> bool:
        ha, hb = urlparse(a).netloc.lower(), urlparse(b).netloc.lower()
        strip = lambda h: h.split(":")[0].removeprefix("www.")
        return strip(ha) == strip(hb) or strip(ha).endswith("." + strip(hb)) or strip(hb).endswith("." + strip(ha))

    # ---- step 2: find SRP ---------------------------------------------- #
    def _score_inventory_link(self, link: dict, base: str) -> float:
        href, text = link["href"], (link["text"] or link["title"]).strip().lower()
        if not href.startswith("http") or not self._same_site(href, base):
            return 0
        path = href[len(urlparse(href).scheme) + 3 + len(urlparse(href).netloc):].lower()
        if NEG_INV.search(path) or NEG_INV.search(text):
            return 0
        s = 0.0
        for rx, w in NEW_HREF:
            if re.search(rx, path, re.I):
                s = max(s, w)
        t = 0.0
        for rx, w in NEW_TEXT:
            if re.search(rx, text, re.I):
                t = max(t, w)
        if s == 0 and t == 0:
            return 0
        score = s + t
        # prefer generic SRP over model/filtered links
        score -= path.count("&") * 1.0 + (2 if re.search(r"model=|make=|body|trim=", path) else 0)
        score -= len(path) / 200
        return score

    def _find_srp(self, page: Page, res: Result):
        base = page.url
        links = self._safe_eval(page.main_frame, JS_LINKS) or []
        scored: dict[str, float] = {}
        for l in links:
            sc = self._score_inventory_link(l, base)
            if sc > 0:
                key = l["href"].split("#")[0]
                scored[key] = max(scored.get(key, 0), sc)
        cands = [u for u, _ in sorted(scored.items(), key=lambda kv: -kv[1])][:5]
        self._log(res, f"inventory link candidates: {cands[:5]}")
        origin = f"{urlparse(base).scheme}://{urlparse(base).netloc}"
        fallbacks = [urljoin(origin, p) for p in FALLBACK_SRP_PATHS]
        tried = set()
        for url in cands + fallbacks:
            if url in tried or time.time() - self._t0 > self.timeout_s * 0.6:
                continue
            tried.add(url)
            self._log(res, f"try SRP {url}")
            status = self._goto(page, url)
            if status and status >= 400 and status not in (403, 429, 503):  # 403/429/503 may be a bot check page
                self._log(res, f"  HTTP {status}, skipping")
                continue
            self._dismiss(page)
            if self._bot_wall(page):
                walls = getattr(self, "_walls", 0) + 1
                self._walls = walls
                self._log(res, "  security check page (bot protection) instead of inventory")
                self._shot(page, res, "bot-wall")
                if walls >= 2:
                    res.error = "blocked by the site's bot protection (security check page); not bypassed by design"
                    return None
                continue
            vdps = self._find_vdp_links(page)
            if vdps:
                self._log(res, f"SRP ok: {page.url} ({len(vdps)} vehicle links)")
                return page.url, vdps
            snippet = (self._safe_eval(page.main_frame, "() => (document.title + ' | ' + (document.body ? document.body.innerText : '')).replace(/\\s+/g, ' ').slice(0, 160)") or "")
            self._log(res, f"  no vehicle links here (page: {snippet})")
            self._shot(page, res, "no-vehicles")
        return None

    # ---- step 3: VDP links on SRP -------------------------------------- #
    def _find_vdp_links(self, page: Page) -> list[str]:
        srp = page.url.split("#")[0]
        for attempt in range(5):  # SRPs are often JS-rendered; scroll + wait
            links = self._safe_eval(page.main_frame, JS_LINKS) or []
            scored: dict[str, float] = {}
            for l in links:
                href = l["href"].split("#")[0]
                if not href.startswith("http") or not self._same_site(href, srp) or href.rstrip("/") == srp.rstrip("/"):
                    continue
                p = urlparse(href)
                path = p.path + ("?" + p.query if p.query else "")
                low = path.lower()
                if re.search(r"used|pre-?owned|certified|/cpo|search|compare|print|share|login|javascript", low):
                    continue
                s = 0.0
                if VIN_RE.search(path) and re.search(r"\d", VIN_RE.search(path).group()) and re.search(r"[a-z]", VIN_RE.search(path).group(), re.I):
                    s = 10
                for rx, w in VDP_HREF:
                    if re.search(rx, low, re.I):
                        s = max(s, w) + (1 if s else 0)
                if re.search(r"[?&](vin|stock|vehicleid|id)=", low):
                    s = max(s, 6)
                if s:
                    scored[href] = max(scored.get(href, 0), s)
            if scored:
                return [u for u, _ in sorted(scored.items(), key=lambda kv: -kv[1])]
            page.mouse.wheel(0, 2500)
            page.wait_for_timeout(1500 + 500 * attempt)
        return []

    # ---- step 4a: find / open lead form -------------------------------- #
    def _candidate_forms(self, page: Page):
        """Return [(score, frame, container_idx, info)] for visible lead-ish forms."""
        out = []
        for fr in page.frames:
            if fr != page.main_frame and CHAT_FRAME.search(fr.url or ""):
                continue
            forms = self._safe_eval(fr, JS_FIND_FORMS) or []
            for f in forms:
                if not f["visible"] or f["has_password"] or not f["has_email"]:
                    continue
                if f["n_vis"] < 2 or re.search(r"search", f["action"], re.I):
                    continue
                s = 5.0
                s += 3 if (f["has_first"] or f["has_name"]) else 0
                s += 1 if f["has_last"] else 0
                s += 1 if f["has_phone"] else 0
                s += 1 if f["has_textarea"] else 0
                txt = (f["text"] + " " + " ".join(f["buttons"])).lower()
                if re.search(r"availab|price|inquir|question|contact|interested|request|info|quote|message", txt):
                    s += 3
                if re.search(r"newsletter|subscribe|sign up for|e-?mail updates|sign in|log ?in", txt):
                    s -= 8
                if re.search(r"trade|apprais|credit app|financ|test drive|schedule service", txt):
                    s -= 3
                if fr != page.main_frame:
                    s -= 1
                if s > 4:
                    out.append((s, fr, f["idx"], f))
        out.sort(key=lambda t: -t[0])
        return out

    def _open_lead_form(self, page: Page, res: Result):
        forms = self._candidate_forms(page)
        best_inline = forms[0] if forms else None
        # a strong inline form (e.g., "Check Availability" form on the VDP) is used directly
        if best_inline and best_inline[0] >= 10:
            self._log(res, f"inline lead form found (score {best_inline[0]:.0f})")
            return page, best_inline[1], best_inline[2]

        # otherwise click a lead CTA ("Check Availability", "Get ePrice", ...)
        ctas = self._safe_eval(page.main_frame, JS_CTAS) or []
        ctas = [c for c in ctas if (CTA_TEXT.search(c["text"]) or LEAD_CLASS.search(c.get("cls", ""))) and not CTA_NEG.search(c["text"])
                and not re.match(r"^(tel|mailto|sms):", c["href"], re.I)]
        ctas.sort(key=lambda c: (0 if re.search(r"availab|e-?price|request|quote|inquir|question|more info|lock in|today'?s price", c["text"], re.I) else 1,
                                 0 if c["tag"] == "button" or not c["href"] or c["href"].startswith("#") else 1))
        self._log(res, f"lead CTAs: {[c['text'] for c in ctas[:6]]}")
        ctx = page.context
        seen = set()
        for c in ctas[:5]:
            if c["text"].lower() in seen:
                continue
            seen.add(c["text"].lower())
            n_pages = len(ctx.pages)
            url_before = page.url
            try:
                self._log(res, f"click CTA '{c['text']}'")
                page.locator(c["sel"]).first.click(timeout=5000)
            except PWError:
                try:
                    page.locator(c["sel"]).first.evaluate("e => e.click()")
                except PWError:
                    continue
            target, forms = page, []
            for t in range(9):  # popups are often injected/animated in after the click; poll up to ~9s
                page.wait_for_timeout(1000)
                if len(ctx.pages) > n_pages:  # opened in a new tab
                    target = ctx.pages[-1]
                    self._settle(target)
                elif page.url.split("#")[0] != url_before.split("#")[0]:
                    self._settle(page)
                forms = self._candidate_forms(target)
                if forms:
                    break
                if t == 4 and target is page:  # nothing yet: click once more via JS (some sites ignore synthetic mouse clicks)
                    try:
                        page.locator(c["sel"]).first.evaluate("e => e.click()")
                    except PWError:
                        pass
            if forms:
                self._log(res, f"lead form visible after CTA (score {forms[0][0]:.0f})")
                return target, forms[0][1], forms[0][2]
            if target is not page:
                target.close()
            elif page.url.split("#")[0] != url_before.split("#")[0]:
                self._goto(page, url_before)
        if best_inline:
            self._log(res, f"falling back to inline form (score {best_inline[0]:.0f})")
            return page, best_inline[1], best_inline[2]
        return None

    # ---- step 4b: fill -------------------------------------------------- #
    def _classify(self, f: dict) -> str | None:
        k = " ".join([f["name"], f["id"], f["placeholder"], f["aria"], f["autocomplete"], f["label"]]).lower()
        k = re.sub(r"[_\-\.\[\]]", " ", k)
        t = f["type"]
        if f["tag"] == "select":
            return "select"
        if t in ("checkbox", "radio"):
            return t
        if t == "email" or re.search(r"e ?mail", k):
            return "email"
        if t == "tel" or re.search(r"phone|\btel\b|mobile|cell", k):
            return "phone"
        is_first = re.search(r"first|\bfname|given|\bf name", k)
        is_last = re.search(r"last|\blname|surname|family|\bl name", k)
        if re.search(r"full ?name", k) or (is_first and is_last):  # "Full Name", "First and last name"
            return "name"
        if is_first:  # checked before generic placeholders such as "Enter your name"
            return "first"
        if is_last:
            return "last"
        if re.search(r"zip|postal", k):
            return "zip"
        if f["tag"] == "textarea" or re.search(r"comment|message|question|notes|inquiry|request", k):
            return "comments"
        if re.search(r"\bname\b|full ?name|your ?name|fullname|customer ?name|contact ?name", k) and not re.search(r"user|company|business|dealer", k):
            return "name"
        if re.search(r"date|time", k):
            return "date"
        return "text"

    def _fill_form(self, fr: Frame, cidx: int, res: Result, only_empty: bool = False) -> dict:
        fields = self._safe_eval(fr, JS_FIELDS, cidx) or []
        c = self.contact
        values = {
            "first": c["first"], "last": c["last"], "name": f"{c['first']} {c['last']}",
            "email": c["email"], "phone": c["phone"], "zip": c["zip"], "comments": c["comments"],
        }
        filled = {}
        radio_done = set()
        for f in fields:
            if not f["visible"]:
                continue  # skip honeypots and hidden steps
            kind = self._classify(f)
            loc = fr.locator(f["sel"]).first
            label = (f["name"] or f["id"] or f["placeholder"] or f["label"] or f["sel"])[:40]
            if label in filled:
                label = f"{label}#{f['sel'][-3:]}"
            try:
                if kind in values:
                    if only_empty and f["value"]:
                        continue
                    loc.fill(values[kind], timeout=4000)
                    loc.dispatch_event("change")
                    loc.dispatch_event("blur")
                    filled[label] = values[kind]
                elif kind == "text":
                    if f["required"] and not f["value"]:
                        loc.fill("Test", timeout=4000)
                        filled[label] = "Test"
                elif kind == "date":
                    if f["required"] and not f["value"] and f["type"] == "date":
                        loc.fill(time.strftime("%Y-%m-%d", time.localtime(time.time() + 3 * 86400)))
                        filled[label] = "date"
                elif kind == "select":
                    opts = [o for o in (f["options"] or []) if o["v"] and not o["d"]
                            and not re.match(r"^(select|choose|please|--)", o["t"], re.I)]
                    if not opts or (f["value"] and not re.match(r"^(select|choose|please|--|)$", f["value"], re.I) and f["value"] in [o["v"] for o in opts]):
                        continue
                    pref = next((o for o in opts if re.search(r"e-?mail", o["t"], re.I)), None) or opts[0]
                    loc.select_option(value=pref["v"], timeout=4000)
                    filled[label] = pref["t"]
                elif kind == "checkbox":
                    lab = (f["label"] + " " + f["name"]).lower()
                    if not f["checked"] and (f["required"] or re.search(r"agree|consent|terms|acknowledge|authoriz|accept|privacy|tcpa", lab)):
                        try:
                            loc.check(timeout=3000, force=True)
                        except PWError:
                            loc.evaluate("e => { e.click(); }")
                        filled[label] = "checked"
                elif kind == "radio":
                    if f["name"] in radio_done:
                        continue
                    group = [g for g in fields if g["type"] == "radio" and g["name"] == f["name"]]
                    if any(g["checked"] for g in group):
                        radio_done.add(f["name"]); continue
                    pick = next((g for g in group if re.search(r"e-?mail", g["label"] + g["value"], re.I)), group[0])
                    try:
                        fr.locator(pick["sel"]).first.check(timeout=3000, force=True)
                    except PWError:
                        fr.locator(pick["sel"]).first.evaluate("e => e.click()")
                    radio_done.add(f["name"])
                    filled[label] = pick["label"] or pick["value"]
            except PWError as e:
                self._log(res, f"  could not fill {label}: {str(e).splitlines()[0][:80]}")
        return filled

    # ---- step 4c: submit + verify -------------------------------------- #
    def _all_text(self, page: Page) -> str:
        return "\n".join(t for t in (self._safe_eval(fr, JS_VISIBLE_TEXT) for fr in page.frames) if t)

    def _click_submit(self, fr: Frame, cidx: int, res: Result) -> bool:
        btns = [b for b in (self._safe_eval(fr, JS_SUBMIT_BTNS, cidx) or []) if b["visible"]]
        def rank(b):
            t = b["text"].lower()
            if re.search(r"close|cancel|back|previous|clear|reset|chat|call|don'?t|no thanks|skip", t):
                return 99
            r = 10
            if b["type"] == "submit":
                r -= 5
            if re.search(r"submit|send|request|check|get|confirm|contact|inquire|e-?price|continue|next|unlock", t):
                r -= 4
            return r
        btns.sort(key=rank)
        if btns and rank(btns[0]) < 99:
            b = btns[0]
            self._log(res, f"click submit '{b['text']}'")
            try:
                fr.locator(b["sel"]).first.click(timeout=6000)
                return True
            except PWError:
                try:
                    fr.locator(b["sel"]).first.evaluate("e => e.click()")
                    return True
                except PWError:
                    pass
        self._log(res, "no submit button; calling form.requestSubmit()")
        ok = self._safe_eval(fr, "(c) => { const f = document.querySelector('[data-lb-c=\"' + c + '\"]');"
                                 " if (f && f.requestSubmit) { f.requestSubmit(); return true; } return false; }", cidx)
        return bool(ok)

    def _submit_and_verify(self, page: Page, res: Result, fr: Frame, cidx: int):
        filled = self._fill_form(fr, cidx, res)
        res.form_fields_filled = filled
        self._log(res, f"filled: {filled}")
        if not any(v == self.contact["email"] for v in filled.values()):
            res.status, res.error = "failed", "found a form but could not fill an email field"
            return
        self._shot(page, res, "filled")
        if self.dry_run:
            res.status = "dry_run"
            self._log(res, "dry run: not submitting")
            return

        before_text = self._all_text(page)
        before_hits = len(SUCCESS_TEXT.findall(before_text))
        before_url = page.url
        before_errs = {e for f in page.frames for e in (self._safe_eval(f, JS_ERRORS) or [])}
        for f in page.frames:  # start watching for confirmation messages before we click submit
            self._safe_eval(f, JS_OBSERVE, SUCCESS_TEXT.pattern)
        page.wait_for_timeout(2500)  # many anti-spam checks reject forms submitted instantly after load/fill
        posts: list[tuple[str, int]] = []
        page.on("response", lambda r: posts.append((r.url, r.status)) if r.request.method == "POST" else None)

        email_retried = False
        notes: list[str] = []
        stale_until = 0.0
        for attempt in range(4):  # multi-step forms ("Next") or one retry after validation errors
            n_pages = len(page.context.pages)
            if not self._click_submit(fr, cidx, res):
                res.status, res.error = "failed", "could not click submit"
                return
            verdict = self._wait_for_verdict(page, fr, cidx, before_text, before_hits, before_url, posts, res,
                                             before_errs=before_errs, stale_until=stale_until)
            if len(page.context.pages) > n_pages and verdict is None:
                newp = page.context.pages[-1]
                self._settle(newp)
                verdict = self._wait_for_verdict(newp, newp.main_frame, -1, before_text, before_hits, before_url, posts, res, secs=4)
            if verdict == "confirmed":
                res.evidence = notes + res.evidence
                res.success, res.status = True, "confirmed"
                self._shot(page, res, "confirmed")
                self._log(res, f"CONFIRMED: {res.evidence}")
                return
            if verdict == "email_rejected" and not email_retried and self.contact.get("email_fallback"):
                email_retried = True
                msg = res.evidence.pop()
                self._log(res, f"site rejected the email ({msg}); retrying once with {self.contact['email_fallback']}")
                self._shot(page, res, "email-rejected")
                forms = self._candidate_forms(page)  # the form may have been re-rendered
                if not forms:
                    res.status, res.error = "failed", f"site rejected the submission: {msg}"
                    return
                fr, cidx = forms[0][1], forms[0][2]
                saved = self.contact["email"]
                self.contact["email"] = self.contact["email_fallback"]
                try:
                    res.form_fields_filled = self._fill_form(fr, cidx, res)
                finally:
                    self.contact["email"] = saved
                notes.append(f"retried with fallback email {self.contact['email_fallback']} after: {msg[:120]}")
                # errors still on screen from the first attempt count again only after a grace period,
                # so a re-rejection is caught but a slow success isn't misread
                stale_until = time.time() + 6
                page.wait_for_timeout(2500)
                continue
            if verdict in ("rejected", "email_rejected"):
                res.status = "failed"
                res.error = f"site rejected the submission: {res.evidence.pop()}" + (f" ({notes[0]})" if notes else "")
                self._shot(page, res, "rejected")
                self._log(res, res.error)
                return
            if verdict == "captcha":
                res.status, res.error = "failed", "blocked by CAPTCHA challenge"
                self._shot(page, res, "captcha")
                return
            # still a visible form -> maybe a next step or validation errors; fill again and retry
            still = self._safe_eval(fr, "(c) => !!document.querySelector('[data-lb-c=\"' + c + '\"]')", cidx)
            if not still:
                break
            errs = self._safe_eval(fr, JS_ERRORS) or []
            self._log(res, f"form still present; errors: {errs[:5]}")
            more = self._fill_form(fr, cidx, res, only_empty=True)
            res.form_fields_filled.update(more)

        self._shot(page, res, "after-submit")
        ok_posts = self._lead_posts(posts, before_url)
        if res.evidence or ok_posts:
            res.status = "submitted_unconfirmed"
            res.evidence += [f"POST {u[:100]} -> {s}" for u, s in ok_posts[:3]]
            res.error = "submitted but no on-page confirmation message was detected"
        else:
            res.status, res.error = "failed", "no confirmation after submit"
        self._log(res, f"result: {res.status} {res.evidence}")

    def _lead_posts(self, posts, page_url):
        """Successful POSTs that could be the lead itself: to the dealer's own site, or to a third-party URL that
        looks like a lead endpoint (e.g. .../leads/submit). Analytics/event beacons are never counted."""
        out = []
        for u, s in posts:
            p = urlparse(u)
            if not (200 <= s < 400) or TRACKER_HOST.search(p.netloc + p.path) or re.search(r"/events?\b|/hits/|/collect|/track", p.path, re.I):
                continue
            if self._same_site(u, page_url) or re.search(r"lead|inquir|enquir|submit|contact|form", p.path, re.I):
                out.append((u, s))
        return out

    def _wait_for_verdict(self, page, fr, cidx, before_text, before_hits, before_url, posts, res, secs=15,
                          before_errs=frozenset(), stale_until=0.0):
        deadline = time.time() + secs
        while time.time() < deadline:
            page.wait_for_timeout(1000)
            # URL-based confirmation (redirect to /thank-you etc.)
            if page.url != before_url and SUCCESS_URL.search(urlparse(page.url).path + urlparse(page.url).query):
                res.evidence.append(f"redirected to {page.url}")
                return "confirmed"
            text = self._all_text(page)
            hits = SUCCESS_TEXT.findall(text)
            if len(hits) > before_hits:
                new = [m.group(0) for m in SUCCESS_TEXT.finditer(text)]
                # show the line that contains the new message
                for line in text.splitlines():
                    if SUCCESS_TEXT.search(line) and line.strip() not in before_text:
                        res.evidence.append(f"message: {line.strip()[:160]}")
                        break
                else:
                    res.evidence.append(f"message: {new[-1]}")
                return "confirmed"
            # confirmation message that appeared after submit (may already be gone again)
            for f in page.frames:
                hits_seen = self._safe_eval(f, "() => window.__lbHits || []") or []
                if hits_seen:
                    res.evidence.append(f"message (appeared after submit): {hits_seen[0][:160]}")
                    return "confirmed"
            # the site answered with an error ("invalid email", "marked as spam", "problem with your submission")
            new_errs = [] if time.time() < stale_until else \
                [e for f in page.frames for e in (self._safe_eval(f, JS_ERRORS) or [])
                 if e not in before_errs and not e.startswith("invalid: ") and ERROR_TEXT.search(e)]
            hard = [e for e in new_errs if re.search(r"spam|problem with your submission|invalid|not (been )?sent|rejected|went wrong|try again", e, re.I)]
            if hard:
                res.evidence.append(hard[0][:200])
                if any(re.search(r"e-?mail", e, re.I) for e in new_errs):
                    return "email_rejected"
                return "rejected"
            # CAPTCHA challenge popped up
            for f in page.frames:
                if re.search(r"recaptcha/api2/bframe|hcaptcha.*challenge|challenges.cloudflare", f.url or ""):
                    try:
                        if f.frame_element().is_visible():
                            return "captcha"
                    except PWError:
                        pass
            # form gone + successful POST: keep waiting a bit for a message, record evidence
            if cidx >= 0:
                gone = not self._safe_eval(fr, "(c) => { const e = document.querySelector('[data-lb-c=\"' + c + '\"]');"
                                                 " if (!e) return false; const r = e.getBoundingClientRect(); return r.width > 2 && r.height > 2; }", cidx)
                if gone and self._lead_posts(posts, before_url) and not any("form closed" in e for e in res.evidence):
                    res.evidence.append("form closed after successful POST")
        return None


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv=None):
    ap = argparse.ArgumentParser(description="Submit a test inquiry for a new vehicle on a dealership website.")
    ap.add_argument("urls", nargs="*", help="dealership homepage URL(s)")
    ap.add_argument("-f", "--file", help="text file with one homepage URL per line")
    ap.add_argument("--email", default=DEFAULT_CONTACT["email"])
    ap.add_argument("--phone", default=DEFAULT_CONTACT["phone"])
    ap.add_argument("--zip", default=DEFAULT_CONTACT["zip"])
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--dry-run", action="store_true", help="fill the form but do not submit")
    ap.add_argument("--out", default="runs", help="folder for screenshots and result.json")
    ap.add_argument("--timeout", type=int, default=150, help="soft time budget per site, seconds")
    ap.add_argument("-q", "--quiet", action="store_true")
    a = ap.parse_args(argv)

    urls = list(a.urls)
    if a.file:
        urls += [l.strip() for l in Path(a.file).read_text().splitlines() if l.strip() and not l.startswith("#")]
    if not urls:
        ap.error("give at least one URL")

    contact = dict(DEFAULT_CONTACT, email=a.email, phone=a.phone, zip=a.zip)
    bot = LeadBot(contact, headed=a.headed, dry_run=a.dry_run, out_dir=Path(a.out), timeout_s=a.timeout, verbose=not a.quiet)
    results = []
    for u in urls:
        r = bot.run(u)
        results.append(r)
        mark = "CONFIRMED" if r.success else r.status.upper()
        print(f"{mark:22} {u}\n    vehicle: {r.vehicle}\n    vdp: {r.vdp_url}\n    evidence: {r.evidence or r.error}", flush=True)
    if len(results) > 1:
        ok = sum(r.success for r in results)
        print(f"\n{ok}/{len(results)} submissions confirmed")
    Path(a.out).mkdir(exist_ok=True)
    (Path(a.out) / "summary.json").write_text(json.dumps([asdict(r) for r in results], indent=2))
    return 0 if all(r.success for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
