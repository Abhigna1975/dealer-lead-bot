# dealer-lead-bot

A command-line tool that takes a car dealership's homepage URL and:

1. finds the **new-vehicle inventory** page,
2. opens one **vehicle details page (VDP)**,
3. fills the VDP's inquiry form as **Test Lead** with test contact info and submits it,
4. reports whether the **site confirmed** the submission.

No URLs are hard-coded, and the tool makes **zero LLM calls**. It runs on Playwright (Chrome) plus deterministic scoring rules.

## Setup

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium   # optional if Google Chrome is installed; the tool uses Chrome first
```

## Run

```bash
python leadbot.py https://www.exampledealer.com
python leadbot.py -f urls.txt -q              # one URL per line; prints "N/M submissions confirmed"
python leadbot.py URL --headed                # watch the browser
python leadbot.py URL --dry-run               # fill the form but don't submit
python leadbot.py URL --email you@yourdomain.com --phone 3125550123 --zip 60601
```

The default contact is **Test Lead**, `testlead@example.com`, 312-555-0123 and ZIP 60601. If a site *explicitly* rejects that email, as some reject the reserved `example.com` domain, the tool retries once with `testlead.inquiry@mailinator.com` and says so in the evidence. I tested making the disposable address the default, and several DealerOn and Dealer Inspire sites then dropped the lead **silently**, so `example.com` stays the default. Pass `--email` to use an address of your own.

Output for each site:

```
CONFIRMED              https://www.longotoyota.com
    vehicle: 2027 Toyota Corolla LE
    vdp: https://www.longotoyota.com/new-El+Monte-2027-Toyota-Corolla+LE-+-JTDB4MEE6V3056488
    evidence: ['message: Thank You!']
```

Each run writes `runs/<host>-<time>/`, which contains screenshots of every step and `result.json` (full step log, fields filled, evidence). `runs/summary.json` covers the whole batch. The exit code is 0 only if every site confirmed.

**Status values**

- `confirmed`: after submit, the site showed new success text (for example "thank you", "has been received" or "we'll be in touch"), or it redirected to a thank-you or confirmation URL. A message that appears only briefly, such as one inside a popup that closes itself, is also caught.
- `submitted_unconfirmed`: the form was posted to the dealer's own site but no confirmation appeared. This status **does not** count as success. Analytics beacons (Facebook, Google and others) are ignored as evidence.
- `failed`: the reason is always reported. It can be:
  - no inventory page or no form found
  - the site's **bot protection**, which the tool never bypasses
  - a CAPTCHA
  - the site **rejected the submission**, with the site's own message, for example "email invalid" or "marked as spam"
  - a server error

## How it works

| Step | Approach |
|---|---|
| Find new inventory | Score every same-site `<a>` on the homepage by its URL (`/new-inventory`, `searchnew`, `/new-vehicles`, `?type=new`, …) and its text ("New Inventory", "Shop New", "View All New Honda Vehicles", …). Hidden menu links count too, because the tool navigates to the URL directly. Used, CPO, specials, service and similar links are excluded. The tool tries the best candidates, then falls back to common platform paths (Dealer.com, Dealer Inspire, DealerOn, Sincro and others). A page only counts as the inventory page if vehicle links are actually found on it. Paths that return 404 are skipped, and security-check pages are detected. |
| Pick a vehicle | On the inventory page, look for links containing a 17-character VIN or a known VDP URL shape. The tool scrolls and waits for inventory that loads with JavaScript. If a vehicle page has no usable form, it tries up to 3 vehicles. |
| Find the form | Search every frame for a visible form (or a form-less JS widget) with an email field. Score it on name, phone and comment fields and on wording such as "availability", "price" or "question". Newsletter, login, trade-in, test-drive and chat-widget forms are pushed down or excluded. If there's no strong inline form, the tool clicks a lead button ("Check Availability", "Get ePrice", "Lock In Today's Price", "Get Today's Offer", "I'M INTERESTED", …). It then waits up to about 9 s for a modal, iframe or new tab to appear. |
| Fill | Classify each visible field by its name, id, label, aria-label, autocomplete and placeholder. Specific signals ("First Name") win over generic placeholders ("Enter your name"). First = Test, Last = Lead, Full name = "Test Lead". Required selects get a real option (email if offered), consent boxes get ticked, and other required text fields get a placeholder value. Hidden fields are never filled, so honeypots are left alone. |
| Submit + verify | Pause about 2.5 s, like a person would; some sites mark instant submissions as spam. Then click the best submit button. That button can sit outside the `<form>` on some platforms, and `requestSubmit()` is the fallback. For up to 15 s the tool watches for: new success text (compared with the page before submit, so a footer "Thank you for visiting" doesn't count), a thank-you redirect, a new error message (reported as a rejection) or a CAPTCHA. A DOM observer started before submit catches messages that appear and then disappear. Multi-step forms ("Next" → "Submit") are handled by refilling empty fields and clicking again. |

## What I tested

### 1. Offline mock suite: 13 scenarios

```bash
python tests/run_mock_tests.py        # add -v for step logs
```

It serves 13 mock dealership sites on localhost. Several of them reproduce exactly what broke on a real site during testing, so those regressions stay covered. A scenario passes only if the tool's verdict is right **and** the mock server received (or didn't receive) a lead containing "Test", "Lead" and the test email.

| Mock | Exercises | Expected |
|---|---|---|
| alpha | Dealer.com-style URLs, inline form, cookie banner, footer "thank you" noise, newsletter form + honeypot decoys | confirmed |
| bravo | DealerOn-style: link hidden in a dropdown, promo modal, JS-rendered inventory, "Get ePrice" modal, required select + consent box, POST → thank-you redirect | confirmed |
| charlie | No "new" link on the homepage (fallback path), form inside an iframe, fields with no labels, chat-widget decoy | confirmed |
| delta | Server returns 500 on submit | **failed** (not confirmed) |
| echo | `?type=new` inventory page, form-less JS widget, two-step form | confirmed |
| foxtrot | *Real Dealer Inspire pattern (Fisher Honda):* "Get More Info/Price Options" button, the form's own submit hidden and a replacement button outside the form | confirmed |
| golf | Popup injected 1.5 s after the click; the "thank you" shows for 0.6 s and the popup closes | confirmed |
| hotel | Lead posted but the form just vanishes with no message | **submitted_unconfirmed** |
| india | *Real Folsom Lake Honda pattern:* Cloudflare-style "Just a moment…" page on inventory | **failed**, reason = bot protection |
| juliet | *Real Classic Honda of Midland pattern:* first and last name share the placeholder "Enter your name"; spam check if first == last or submitted too fast | confirmed |
| kilo | Site rejects every email and re-renders the form with "There was a problem with your submission" | **failed**, reason = rejected (after one retry) |
| lima | *Real Galpin Honda pattern:* rejects `@example.com` ("The email address entered is invalid") but accepts other domains | confirmed, after one retry with the backup email |
| mike | *Real Toyota SmartPath pattern (Toyota of Greensboro):* "Unlock Price" form whose confirmation is "$525 savings unlocked!" plus a personal sales code | confirmed |

Result: **13/13**.

### 2. Real dealership sites

`tests/real_sites.txt` lists the 10 homepages, chosen to cover DealerOn, Dealer.com, Dealer Inspire, Elementor/WordPress and other platforms. Every run below submitted real "Test Lead" inquiries.

**Final run with the current code (single unattended run, `python leadbot.py -f tests/real_sites.txt -q`):**

**Result: 6/10 confirmed.**

| Dealer site | Result | Vehicle | Evidence / reason |
|---|---|---|---|
| longotoyota.com | ✅ confirmed | 2027 Toyota Corolla LE | message: Thank You! |
| fisherhonda.com | ⚠️ submitted, unconfirmed | NEW 2026 Honda Ridgeline RTL AWD | submitted but no on-page confirmation message was detected |
| gardenstatehonda.com | ✅ confirmed | 2026 Honda Civic LX | message: Thank You! |
| classichondaofmidland.com | ❌ failed | 2026 Honda Accord LX | site rejected the submission: We have marked your submission as spam and have not sent it through! |
| galpinhonda.com | ✅ confirmed | New 2027 Honda Civic Sedan LX | retried with fallback email testlead.inquiry@mailinator.com after: There was a problem with your submission. Please review the fields below.; form closed after  |
| autoparkhonda.com | ✅ confirmed | 2026 Honda Accord LX Front-Wheel Drive | form closed after successful POST; redirected to https://www.autoparkhonda.com/form/confirm.htm?formId=inventory-lead-default&pageAlias=INVENTORY_LEAD_DEFAULT&f |
| folsomlakehonda.com | ❌ failed | – | blocked by the site's bot protection (security check page); not bypassed by design |
| hendrickcars.com | ✅ confirmed | 2025 Chevrolet Express Commercial Cutaway 1WT | form closed after successful POST; redirected to https://www.hendrickcars.com/form/confirm.htm?formId=hendrickautogroup_inventory_lead_eprice_2&pageAlias=INVENT |
| beachford.com | ✅ confirmed | 2026 Ford Maverick XL | message: Thank You! |
| rich-ford.com | ❌ failed | New 2026 Ford F-150 XL 2WD SuperCab 6.5' Box | no usable lead form found on vehicle details pages |

### 3. Fresh-site validation: 10 dealers the tool had never seen

To check that the tool generalises, rather than being tuned to the sites I debugged on, I ran it once, unattended, on 10 new dealerships (`tests/fresh_sites.txt`) after all the fixes above.

**First pass: 7/10 confirmed.**

| Dealer site | Result | Vehicle | Evidence / reason |
|---|---|---|---|
| toyotaofgreensboro.com | ⚠️ submitted, unconfirmed | New 2027 Toyota Camry LE Front-Wheel Drive LE | submitted but no on-page confirmation message was detected |
| thehyundaistore.net | ✅ confirmed | New / 2026 / Hyundai Palisade XRT Pro | message: We have received your information and a representative will contact you shortly. We promise to respond to you as quickly as we can. |
| russmilneford.com | ❌ failed | – | blocked by the site's bot protection (security check page); not bypassed by design |
| gulfcoastford.com | ✅ confirmed | 2026 Ford Mustang EcoBoost Premium RWD Automa | message: Thank you, your information has been received and a dealer representative will contact you soon! |
| fitzmallmazdaannapolis.com | ✅ confirmed | 2026 MAZDA3 SEDAN 2.5 S | message: Thank You! |
| browningmazda.com | ✅ confirmed | NEW 2026 MAZDA3 SEDAN 2.5 S SELECT SPORT | form closed after successful POST; redirected to https://www.browningmazda.com/thank-you-for-your-interest/?type=new&sd_leadId=87798D29-A305-435F-8E26 |
| jclewismazda.com | ✅ confirmed | NEW 2026 MAZDA CX-70 3.3 TURBO PREMIUM AWD | redirected to https://www.jclewismazda.com/thank-you-for-your-interest/?type=new&sd_leadId=E31B6D35-243B-4AD6-96A6-CD1D369468CA&sd_formId=10&sd_events |
| fivestarforddallas.com | ✅ confirmed | New 2026 Ford F-150 Black Widow Supercharged | retried with fallback email testlead.inquiry@mailinator.com after: There was a problem with your submission. Please review the fields below.
First Nam |
| seattlehyundai.com | ✅ confirmed | New / 2025 / Hyundai Sonata SEL Convenience | message: We have received your information and a representative will contact you shortly. We promise to respond to you as quickly as we can. |
| markmazdascottsdale.com | ⚠️ submitted, unconfirmed | 2026 MAZDA CX-5 2.5 S PREFERRED AWD AWD AUTOM | submitted but no on-page confirmation message was detected |

One general gap showed up. On Toyota SmartPath sites (Toyota of Greensboro), the lead was accepted, but the confirmation reads "$525 savings unlocked!" with a personal sales code, wording the tool didn't recognise. I added it, with the `mike` mock as a regression test, and re-ran only that site:

| Dealer site | Result | Vehicle | Evidence / reason |
|---|---|---|---|
| toyotaofgreensboro.com | ✅ confirmed | New 2027 Toyota Camry LE Front-Wheel Drive LE | message: $525 savings unlocked! |

### How real-site testing changed the code

I ran the tool on real sites, read each failure's log and screenshots, reproduced the problem as a mock, fixed it, and re-ran. The bugs this caught:

- **Unrecognised lead buttons.** Dealer.com hides the form behind "Lock In Today's Price", Midland uses "Get Today's Offer", and Dealer Inspire uses "Get More Info/Price Options". All three are now recognised, including curly apostrophes.
- **Submit button outside the `<form>`.** Dealer Inspire modals do this, so the tool now also searches around the form.
- **Popup forms injected after the click (Galpin).** A fixed wait missed them, so the tool now polls.
- **First and last name both filled with "Test Lead" (Midland).** Both boxes had the placeholder "Enter your name", and the site marked the inquiry as spam. Labels now win over placeholders.
- **The site rejected `@example.com` (Galpin).** Its form re-render was misread as "form closed". Errors that appear after submit are now reported as a rejection.
- **Test email choice.** Switching the default to a disposable inbox fixed Galpin but made 4 other sites (DealerOn and Dealer Inspire) silently drop the lead. A full run fell to 3/10. I read the step logs and screenshots, confirmed the form was filled correctly and only the domain differed, and moved to `example.com` plus a one-time backup email when a site explicitly rejects it.
- **Analytics POSTs counted as evidence.** Requests to Facebook and socialtk were treated as proof of submission. They're now ignored.
- **Toyota SmartPath confirmations (Greensboro, fresh-site run).** "Savings unlocked!" and personal sales codes are now recognised as confirmation.
- **Cloudflare bot check (Folsom).** It used to time out after about 100 s with a vague error. It's now detected in seconds and reported clearly.

## How I built this

I built this with an AI coding agent (Claude) and treated it the way I'd treat a fast junior engineer: I owned the spec, the constraints and the verification.

- **Spec first.** I fixed the hard rules up front: no hard-coded URLs, no LLM calls inside the tool, and a command-line tool only.
- **Deterministic by design.** The AI helped write the code, but the shipped tool is plain heuristics. That makes it cheap, fast and repeatable, and every decision is in the step log.
- **Evidence over claims.** I didn't accept "it works." I required a mock suite with **negative cases** (server error, silent close, bot wall, rejected submission) that must *not* be reported as success.
- **A real-world loop.** I ran the tool on real dealer sites and debugged each failure from its log and screenshots. I turned every real bug into a mock test before fixing it, then re-ran the full set with the final code.
- **Correct over flattering.** When a site blocked bots or rejected the lead, I made the tool say so precisely instead of tuning it to look successful. I also never try to get around bot protection or CAPTCHAs.

## Known limitations

- **Bot protection and CAPTCHAs** (Cloudflare "Just a moment…", reCAPTCHA v2, hCaptcha) are detected and reported, never bypassed. Invisible reCAPTCHA v3 may silently reject automated traffic. `--headed` sometimes helps.
- **Chat-only lead flows.** Some sites (for example Rich Ford, through CarNow) send "Confirm Availability" into a chat widget instead of a form. The tool deliberately doesn't drive chat bots.
- **Site-side spam and validation rules** can reject a test lead, for example because of a disposable email domain or repeated inquiries from the same address. The tool reports the site's message. Use `--email` with a real address you control if needed.
- **Confirmation detection is text- and URL-based.** A site that confirms with only an icon, or with unusual wording, is reported as `submitted_unconfirmed`. That's deliberately conservative.
- Shadow-DOM-only forms and inventory lists without real `<a href>` links aren't supported. The text rules are English-only.
- Each run submits a **real lead** to the dealership. Use `--dry-run` while experimenting.
