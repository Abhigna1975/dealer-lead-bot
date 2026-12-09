# dealer-lead-bot

A command-line tool that takes a car dealership's homepage URL and:

1. finds the **new-vehicle inventory** page,
2. opens one **vehicle details page (VDP)**,
3. fills the VDP's inquiry form as **Test Lead** with test contact info and submits it,
4. reports whether the **site confirmed** the submission.

No URLs are hard-coded, and the tool makes **zero LLM calls**. Everything runs on Playwright (headless Chrome) plus regex scoring rules.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium        # skip if Google Chrome is installed; the tool uses it first
```

## Run

```bash
python leadbot.py https://www.exampledealer.com
python leadbot.py -f urls.txt                 # one URL per line; prints "N/10 submissions confirmed"
python leadbot.py URL --headed                # watch the browser
python leadbot.py URL --dry-run               # fill the form but don't submit
python leadbot.py URL --email you@test.com --phone 3125550123 --zip 60601
```

Output for each site:

```
CONFIRMED              https://www.exampledealer.com
    vehicle: New 2025 Toyota Camry LE
    vdp: https://www.exampledealer.com/new/Toyota/2025-Toyota-Camry-....htm
    evidence: ['message: Thank you! Your request has been received.']
```

Each run writes `runs/<host>-<time>/` with screenshots (homepage, SRP, VDP, filled form, result) and `result.json` (full step log, fields filled, evidence). `runs/summary.json` covers the whole batch. The exit code is 0 only if every site confirmed.

**Status values**

- `confirmed`: the site showed new success text after submit (for example "thank you" or "we'll be in touch"), or it redirected to a thank-you or confirmation URL.
- `submitted_unconfirmed`: the form posted (HTTP 2xx/3xx) but no confirmation was detected. This status **does not** count as success.
- `failed`: there was no inventory page, no form, a CAPTCHA, a validation error, or a server error.

## How it works

| Step | Approach |
|---|---|
| Find new inventory | Score every same-site `<a>` on the homepage by href (`/new-inventory`, `searchnew`, `/new-vehicles`, `?type=new`, …) and link text ("New Inventory", "Shop New", …). Hidden menu links are included because the tool navigates to the URL directly. Links mentioning used, CPO, specials, service and similar are excluded. The tool tries the best candidates in order. If none works, it falls back to common platform paths (Dealer.com, Dealer Inspire, DealerOn, Sincro and others). A page counts as the inventory page only if vehicle links are actually found on it. |
| Pick a vehicle | On the inventory page, look for links containing a 17-character VIN or a known VDP URL pattern. The tool scrolls and waits for inventory pages that render with JavaScript. If the first vehicle page has no usable form, it tries up to 3 vehicles. |
| Find the form | Look in every frame for a visible form (or a form-less JS widget) with an email field. Forms are scored on name, phone and comment fields and on wording like "availability", "price" or "question". Newsletter, login, trade-in and chat-widget forms are pushed down or excluded. If there's no strong inline form, the tool clicks a lead button ("Check Availability", "Get ePrice", "Request Info", …), which may open a modal, an iframe or a new tab. |
| Fill | Classify each visible field by its name, id, placeholder, aria-label and label text: first, last, full name, email, phone, zip, comments, select, checkbox or radio. Name = Test / Lead (or "Test Lead"). Required selects get a real option (email if offered), consent checkboxes get ticked, and other required text fields get a placeholder value. Hidden fields are never filled (honeypots). |
| Submit + verify | Click the best submit button, or call `form.requestSubmit()` if there isn't one. Then poll for up to 15 s for **new** success text (compared with the page text before submit, so a footer "Thank you for visiting" doesn't count), a thank-you redirect, or a CAPTCHA challenge. If the form is still there (a multi-step "Next" form or validation errors), the tool fills any empty fields and clicks again, up to 3 times. |

## What I tested

The sandbox where I built this had no access to the public internet, so I verified the logic with an **offline test suite**. It serves 5 mock dealership sites on localhost, each modelled on a real platform pattern:

```bash
python tests/run_mock_tests.py        # add -v for step logs
```

| Mock | Exercises | Expected |
|---|---|---|
| alpha | Dealer.com-style URLs, inline form, cookie banner, footer "thank you" noise, newsletter form + honeypot decoys | confirmed |
| bravo | DealerOn-style URLs, link hidden in a dropdown, promo modal, JS-rendered inventory page, "Get ePrice" modal, required select + consent checkbox, POST → redirect to thank-you page | confirmed |
| charlie | No "new" link on the homepage (fallback path), form inside an iframe, fields with no labels, chat-widget decoy | confirmed |
| delta | Server returns 500 on submit | **not** confirmed |
| echo | `?type=new` query-param inventory page, form-less JS widget, two-step form (Next → Submit) | confirmed |

The test passes only if the server actually received a lead containing "Test", "Lead" and the test email, and the tool's verdict matches. Result: **5/5**. The suite caught two real bugs while I was building, both now fixed: "fullname" matched the last-name rule, and fields that shared a parent label overwrote each other.

| foxtrot | Real Dealer Inspire pattern: "Get More Info/Price Options" button, Gravity Forms labels, the form's own submit button hidden and a replacement button outside the form | confirmed |

**Real-site inspection (no submissions).** I opened live sites on the three biggest platforms in a browser and ran the tool's detection rules in the page console:

| Site / platform | Inventory link | Vehicle links | Lead form | Fix needed |
|---|---|---|---|---|
| Longo Toyota / DealerOn | `/searchnew.aspx` ("Search New Inventory") ✔ | VIN in URL ✔ | "Confirm Availability" → modal with first, last, email, phone, zip and consent ✔ | none |
| Hendrick / Dealer.com | `/new-inventory/index.htm` ("New Car Inventory") ✔ | `/new/<Make>/<year>-….htm` ✔ | only behind **"Lock In Today's Price"** | added that wording as a lead button |
| Fisher Honda / Dealer Inspire | `/new-vehicles/` ("View All New Honda Vehicles") ✔ | `/inventory/new-…-<vin>/` ✔ | behind **"Get More Info/Price Options"**; the form's real submit is hidden and a replacement button sits outside the `<form>` | added the wording; submit search now also looks around the form |

Both gaps are now covered by the `foxtrot` mock (6/6 pass).

**Full end-to-end runs on real sites:** _TODO: run `python leadbot.py -f urls.txt` on 10+ real dealership homepages (mix Dealer.com, Dealer Inspire, DealerOn, Sincro and independent sites) and record the results here._

## How I built this

I built this with an AI coding agent (Claude) and treated it the way I would treat a fast junior engineer: I owned the spec, the constraints and the verification.

- **Spec first.** I gave the agent the full assignment and fixed the hard rules up front. No hard-coded URLs, no LLM calls inside the tool, and a command-line tool only.
- **Deterministic by design.** The AI helped write the code, but the shipped tool is plain heuristics. It's cheap, fast, repeatable and easy to debug from its logs and screenshots.
- **Evidence over claims.** I didn't accept "it works." I required a reproducible test suite with a **negative case**: a site that errors must *not* be reported as success. On its first run that suite caught two real bugs, which were then fixed.
- **Real-world check.** The mock suite only proves the logic, so I checked the detection rules against live sites on the three biggest dealer platforms. That found two gaps the mocks missed. I fixed both and added a mock for each, so they can't come back.
- **Conservative reporting.** A run counts as success only when the site visibly confirms. A form that posted without a confirmation is reported separately, not counted.

## Known limitations

- **CAPTCHAs:** visible challenges (reCAPTCHA v2, hCaptcha, Cloudflare) are detected and reported as `failed`, not solved. Invisible reCAPTCHA v3 may silently reject headless traffic. If so, `--headed` can help.
- **Confirmation detection is text- and URL-based.** A site that confirms with only an icon, or with wording outside the regex, is reported as `submitted_unconfirmed`. That is deliberately conservative: the tool would rather under-claim than over-claim.
- Shadow-DOM-only forms and forms inside cross-origin iframes with unusual field names may not be filled.
- Inventory pages that list vehicles without real `<a href>` links (click handlers only) aren't detected.
- English-language sites only (regexes).
- Each run submits a **real lead** to the dealership. Use `--dry-run` while experimenting.
