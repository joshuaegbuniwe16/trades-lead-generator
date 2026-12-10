#!/usr/bin/env python3
"""
Scout: daily lead-generation pipeline.

Extracts local businesses from the Google Places API, filters and scores them,
de-duplicates against everything seen before, audits each website, merges in
follow-ups from past call outcomes and writes a ranked call sheet (CSV).

  python3 scout.py              normal run: one sheet per active vertical (needs key in .env)
  python3 scout.py --demo       test run with made-up businesses, no key needed
  python3 scout.py --calls 20   put 20 rows on today's sheet instead of the default
  python3 scout.py --force      rebuild today's sheet even if it already exists
"""
import csv, json, os, re, sys, datetime, subprocess, urllib.request, urllib.error
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHEETS_DIR = Path(os.environ.get("SCOUT_OUTPUT_DIR", HERE / "output"))
DATA_DIR = HERE / "data"
CONFIG = HERE / "config.json"
ENV = HERE / ".env"
MASTER = DATA_DIR / "prospects.csv"
STATE = DATA_DIR / "state.json"
DEMO = HERE / "data" / "demo_places.json"

API_URL = "https://places.googleapis.com/v1/places:searchText"
FIELDS = ",".join("places." + f for f in [
    "id", "displayName", "formattedAddress", "nationalPhoneNumber", "websiteUri",
    "rating", "userRatingCount", "businessStatus", "googleMapsUri", "regularOpeningHours"])

WEAK_SITES = {
    "wix": "Wix", "squarespace": "Squarespace", "godaddysites": "GoDaddy",
    "business.site": "Google free site", "facebook.com": "Facebook page only",
    "instagram.com": "Instagram only", "linktr.ee": "Linktree only", "yell.com": "Yell page",
    "weebly": "Weebly", "wordpress.com": "WordPress.com", "jimdo": "Jimdo",
    "checkatrade": "Checkatrade page only", "mybuilder": "MyBuilder page only",
}

SHEET_COLS = ["Rank", "Business", "Vertical", "Phone", "Area", "Website", "Rating", "Reviews",
              "Problems found", "Has already", "Pitch angle", "Why them", "Opener", "Google Maps",
              "Outcome", "Notes", "Follow-up date"]
MASTER_COLS = ["place_id", "name", "vertical", "phone", "address", "website", "rating", "reviews",
               "score", "signals", "maps_url", "no_hours", "first_seen", "on_sheet"]
POSTCODE = re.compile(r"\b([A-Z]{1,2}\d[A-Z\d]?)\s*\d[A-Z]{2}\b")


class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code = code


def say(msg):
    print(f"[{datetime.datetime.now():%Y-%m-%d %H:%M}] {msg}", flush=True)


def notify(msg):
    if sys.platform == "darwin":
        subprocess.run(["osascript", "-e", f'display notification "{msg}" with title "Scout"'],
                       capture_output=True)


def die(msg):
    say("STOPPED: " + msg)
    notify("Scout stopped. Check logs/scout.log.")
    sys.exit(1)


def load_json(path, default):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return default


def load_env():
    out = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def load_master():
    if not MASTER.exists():
        return {}
    with open(MASTER, newline="", encoding="utf-8") as f:
        return {r["place_id"]: r for r in csv.DictReader(f)}


def save_master(master):
    with open(MASTER, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MASTER_COLS)
        w.writeheader()
        for r in master.values():
            w.writerow({k: r.get(k, "") for k in MASTER_COLS})


def search_api(key, text):
    body = json.dumps({"textQuery": text, "regionCode": "GB", "languageCode": "en-GB",
                       "pageSize": 20}).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Goog-Api-Key": key, "X-Goog-FieldMask": FIELDS})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("places", [])
    except urllib.error.HTTPError as e:
        raise ApiError(e.code, e.read().decode(errors="ignore")[:500])
    except urllib.error.URLError as e:
        if "CERTIFICATE_VERIFY_FAILED" in str(e):
            die("Python can't verify SSL certificates. Fix: run "
                "'/Applications/Python 3*/Install Certificates.command', or use /usr/bin/python3.")
        raise ApiError(0, str(e))


def area_of(address):
    m = POSTCODE.search(address or "")
    if m:
        return m.group(1)
    parts = [p.strip() for p in (address or "").split(",")]
    return parts[-2] if len(parts) >= 2 else address or ""


def score(p, vertical, cfg):
    name = (p.get("displayName") or {}).get("text", "").strip()
    phone = p.get("nationalPhoneNumber", "")
    if not name or not phone:
        return None
    if p.get("businessStatus", "OPERATIONAL") != "OPERATIONAL":
        return None
    if any(w.lower() in name.lower() for w in cfg["exclude_name_words"]):
        return None
    rating = p.get("rating") or 0
    reviews = p.get("userRatingCount") or 0
    if reviews and rating < cfg.get("min_rating", 0):
        return None
    if reviews > cfg["max_reviews"]:
        return None  # likely a chain or already well served

    s, sig = 50, []
    site = (p.get("websiteUri") or "").lower()
    if not site:
        s += 20
        sig.append("No website, enquiries only come by phone or Maps")
    else:
        weak = next((lbl for k, lbl in WEAK_SITES.items() if k in site), None)
        if weak:
            s += 12
            sig.append(f"Basic web presence ({weak})")
    low = cfg.get("low_rating", 4.0)
    if reviews == 0:
        s += 15
        sig.append("No Google reviews yet")
    elif reviews < cfg["min_reviews"]:
        s += 12
        sig.append(f"Only {reviews} Google reviews")
    elif reviews <= 150:
        s += 8
        sig.append(f"{rating} stars from {reviews} reviews, established independent")
    else:
        sig.append(f"{rating} stars from {reviews} reviews, busy")
    if reviews and rating < low:
        s += 15
        sig.append(f"Low rating ({rating}), unhappy reviews are winning")
    s = round(s * cfg["verticals"][vertical].get("weight", 1.0))
    return s, sig


# ---------- Website audit: what's missing or broken ----------
TOOLS = {
    "calendly": "Calendly booking", "cal.com": "Cal.com booking", "tally.so": "Tally form",
    "typeform": "Typeform", "hubspot": "HubSpot", "wa.me": "WhatsApp button",
    "api.whatsapp": "WhatsApp button", "tawk.to": "live chat", "intercom": "live chat",
    "livechat": "live chat", "crisp.chat": "live chat", "trustpilot": "Trustpilot reviews",
    "elfsight": "reviews widget", "acuityscheduling": "Acuity booking",
}
PLACEHOLDERS = ["lorem ipsum", "your business name", "coming soon", "under construction",
                "this is a sample", "edit this text", "{title}", "contact form demo",
                "domain is for sale", "buy this domain", "parked free"]
CTA_WORDS = ("quote", "estimate", "book", "contact", "enquir", "consultation", "get in touch")


def fetch(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) Scout/1.0"})
    t0 = datetime.datetime.now()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read(1_500_000).decode("utf-8", errors="ignore")
        return r.geturl(), body, (datetime.datetime.now() - t0).total_seconds()


def audit_site(url, place=None):
    """Return (problems, has_already). Only reports what it can see."""
    probs, has = [], []
    if place is not None:
        try:
            rv, rt = int(place.get("reviews") or 0), float(place.get("rating") or 0)
        except ValueError:
            rv, rt = 0, 0
        if rv == 0:
            probs.append("No Google reviews")
        elif rv < 10:
            probs.append(f"Only {rv} Google reviews")
        if rv and rt < 4.0:
            probs.append(f"Low Google rating ({rt})")
        if place.get("no_hours"):
            probs.append("No opening hours on Google")
    if not url:
        probs.insert(0, "No website: enquiries can only come by phone or Google Maps")
        return probs, has
    low_url = url.lower()
    for k, lbl in WEAK_SITES.items():
        if k in low_url:
            probs.append(f"No proper website ({lbl})")
            return probs, has
    try:
        final, html, secs = fetch(url)
    except urllib.error.HTTPError as e:
        probs.insert(0, f"Website returns an error ({e.code})")
        return probs, has
    except Exception as e:
        msg = str(e)
        if "CERTIFICATE" in msg.upper() or "SSL" in msg.upper():
            probs.insert(0, "Website shows a security warning (SSL certificate problem)")
        elif "timed out" in msg:
            probs.insert(0, "Website didn't load within 12 seconds")
        else:
            probs.insert(0, "Website wouldn't load")
        return probs, has
    low = html.lower()
    if not final.lower().startswith("https"):
        probs.append("No padlock: site isn't secure (no HTTPS)")
    if secs > 5:
        probs.append(f"Slow website ({secs:.0f}s to load)")
    if 'name="viewport"' not in low and "name='viewport'" not in low:
        probs.append("Not set up for phones (no mobile layout)")
    for ph in PLACEHOLDERS:
        if ph in low:
            probs.append(f'Unfinished template text on site ("{ph}")')
            break
    if "<form" not in low and not any(k in low for k in ("calendly", "typeform", "tally.so", "hubspot", "jotform")):
        probs.append("No enquiry or quote form on the homepage")
    if "tel:" not in low:
        probs.append("No tap-to-call link")
    years = [int(y) for y in re.findall(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?(20\d\d)", low)]
    if years and max(years) <= datetime.date.today().year - 2:
        probs.append(f"Footer says {max(years)}: site looks unmaintained")
    dead = 0
    for href, text in re.findall(r'<a[^>]*href=["\']([^"\']*)["\'][^>]*>(.*?)</a>', html, flags=re.I | re.S):
        t = re.sub(r"<[^>]+>", "", text).strip().lower()
        if any(w in t for w in CTA_WORDS) and href.strip() in ("", "#", "/", "javascript:void(0)", "about:blank"):
            dead += 1
    if dead:
        probs.append(f"{dead} quote or contact button(s) link nowhere")
    if not any(w in low for w in ("testimonial", "review", "what our clients", "what our customers")):
        probs.append("No reviews or testimonials on the site")
    for k, lbl in TOOLS.items():
        if k in low and lbl not in has:
            has.append(lbl)
    if "<form" in low:
        has.append("enquiry form")
    return probs, has


PITCH = [
    ("Low Google rating", "Your Google rating is under 4 stars, and most people won't call a fitter below that. Asking every happy customer for a review straight after the job is the quickest fix."),
    ("No Google reviews", "You've got no Google reviews yet, so people comparing fitters pick the one with stars next to their name."),
    ("Google reviews", "You've only got a handful of Google reviews, so a competitor with 60 looks like the safer choice even if your work is better."),
    ("No website", "You've got no website, so anyone who finds you and doesn't want to phone has nowhere to send an enquiry."),
    ("No proper website", "Your only web presence is a third-party page, so you don't own the enquiries or the follow-up."),
    ("returns an error", "Your website is showing an error right now, so new customers who look you up hit a dead end."),
    ("security warning", "Your site shows a security warning in the browser, which scares people off before they enquire."),
    ("wouldn't load", "Your website wouldn't load when we checked, so people searching for you may be bouncing straight off."),
    ("didn't load", "Your website was very slow to load when we checked, and most people give up after a few seconds."),
    ("link nowhere", "Your quote or contact button doesn't go anywhere, so people who want a quote can't ask for one."),
    ("Unfinished template", "Your site still has template text on it, which makes the business look less established than it is."),
    ("No enquiry or quote form", "There's no quote form on your homepage, so anyone browsing in the evening has to remember to call you tomorrow."),
    ("Not set up for phones", "Your site isn't built for phones, and most people looking for a fitter search on their phone."),
    ("No tap-to-call", "There's no tap-to-call on your site, so people on their phone have to copy your number by hand."),
    ("unmaintained", "Your website footer is a couple of years out of date, which makes people wonder if you're still trading."),
    ("No reviews", "Your site doesn't show any reviews, even though your Google reviews are strong."),
    ("No padlock", "Your site isn't secure, so browsers flag it as 'Not secure' to every visitor."),
    ("No opening hours", "Your Google listing has no opening hours, so people don't know when they can reach you."),
]


def pitch_for(probs):
    for key, line in PITCH:
        if any(key in p for p in probs):
            return line
    return "No obvious problems on the site, so the angle is missed calls and replies outside working hours."


def build_combos(cfg):
    per_v = {v: [(v, q, a) for a in cfg["areas"] for q in vc["queries"]]
             for v, vc in cfg["verticals"].items()}
    combos, i = [], 0
    while any(i < len(l) for l in per_v.values()):
        for l in per_v.values():
            if i < len(l):
                combos.append(l[i])
        i += 1
    return combos


def parse_date(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def sheet_dir(vertical):
    return SHEETS_DIR / vertical.title()


def follow_ups(today, vertical):
    """Read this vertical's past call sheets. Bring back callbacks that are due,
    blank carried follow-ups, and 'no answer' rows (up to 3 tries, 2+ days apart)."""
    latest, tries = {}, {}
    for path in sorted(sheet_dir(vertical).glob("20??-??-?? *Call Sheet.csv")):
        sheet_day = parse_date(path.name[:10])
        if not sheet_day or sheet_day >= today:
            continue
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                key = (r.get("Phone") or r.get("Business") or "").replace(" ", "")
                if not key:
                    continue
                out = (r.get("Outcome") or "").strip().lower()
                if "no answer" in out:
                    tries[key] = tries.get(key, 0) + 1
                latest[key] = (sheet_day, r, out)
    due = []
    for key, (day, r, out) in latest.items():
        fu = parse_date(r.get("Follow-up date"))
        carried = (r.get("Rank") or "").startswith("F")
        if "callback" in out or "call back" in out:
            if fu is None or fu <= today:
                due.append((r, "Callback due"))
        elif out == "" and carried:
            due.append((r, "Follow-up not reached yet"))
        elif "no answer" in out and tries.get(key, 0) < 3 and (today - day).days >= 2:
            due.append((r, f"Retry, no answer x{tries[key]}"))
    return due


def main():
    args = sys.argv[1:]
    demo = "--demo" in args
    force = "--force" in args
    cfg = load_json(CONFIG, None)
    if cfg is None:
        die(f"config.json missing at {CONFIG}")
    calls = int(args[args.index("--calls") + 1]) if "--calls" in args else cfg["daily_calls"]
    DATA_DIR.mkdir(exist_ok=True)
    SHEETS_DIR.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today()
    active = [v for v, vc in cfg["verticals"].items() if vc.get("active", True)]
    if not active:
        die("No active verticals in config.json.")

    def out_path(v):
        name = f"DEMO {v.title()} Call Sheet.csv" if demo else f"{today.isoformat()} {v.title()} Call Sheet.csv"
        return sheet_dir(v) / name

    todo = [v for v in active if demo or force or not out_path(v).exists()]
    if not todo:
        say("Today's sheets already exist. Use --force to rebuild.")
        return

    key = None
    if not demo:
        key = os.environ.get("GOOGLE_PLACES_API_KEY") or load_env().get("GOOGLE_PLACES_API_KEY")
        if not key or key.lower().startswith("paste"):
            die("No Google Places API key. Copy .env.example to .env and add your key.")

    master = {} if demo else load_master()
    state = load_json(STATE, {"cursor": {}})
    if not isinstance(state.get("cursor"), dict):
        state["cursor"] = {}

    def uncalled(v):
        return [r for r in master.values() if not r.get("on_sheet") and r["vertical"] == v]

    def run(v, q, a):
        places = load_json(DEMO, {}).get(v, []) if demo else search_api(key, f"{q} in {a}, London")
        new = 0
        for p in places:
            pid = p.get("id")
            if not pid or pid in master:
                continue
            res = score(p, v, cfg)
            if res is None:
                continue
            s, sig = res
            master[pid] = {
                "place_id": pid, "name": p["displayName"]["text"], "vertical": v,
                "phone": p.get("nationalPhoneNumber", ""), "address": p.get("formattedAddress", ""),
                "website": p.get("websiteUri", ""), "rating": p.get("rating", ""),
                "reviews": p.get("userRatingCount", 0), "score": s, "signals": "; ".join(sig),
                "maps_url": p.get("googleMapsUri", ""), "no_hours": "" if p.get("regularOpeningHours") else "1",
                "first_seen": today.isoformat(), "on_sheet": ""}
            new += 1
        return new

    summary = []
    for v in todo:
        vc = cfg["verticals"][v]
        sheet_dir(v).mkdir(parents=True, exist_ok=True)
        searched = new_total = 0
        if demo:
            new_total += run(v, "demo", "demo")
            searched = 1
        else:
            combos = [(q, a) for a in cfg["areas"] for q in vc["queries"]]
            cursor = state["cursor"].get(v, 0)
            per_run = cfg["searches_per_run"]
            while searched < per_run * 2 and (searched < per_run or len(uncalled(v)) < calls):
                q, a = combos[cursor % len(combos)]
                try:
                    new_total += run(v, q, a)
                except ApiError as e:
                    if e.code in (400, 401, 403):
                        die(f"Google rejected the request ({e}). Check the key and that "
                            "'Places API (New)' is enabled with billing on.")
                    say(f"Search failed for '{q} in {a}': {e}")
                cursor += 1
                searched += 1
            state["cursor"][v] = cursor % len(combos)

        fus = [] if demo else follow_ups(today, v)
        rows = []
        for i, (r, why) in enumerate(fus, 1):
            row = {c: r.get(c, "") for c in SHEET_COLS}
            row.update({"Rank": f"F{i}", "Outcome": "", "Follow-up date": "",
                        "Why them": f"{why}. {r.get('Why them', '')}".strip()})
            rows.append(row)

        fresh_slots = max(calls - len(rows), 5)
        used = {r["phone"].replace(" ", "") for r in master.values() if r.get("on_sheet")}
        used |= {(r.get("Phone") or "").replace(" ", "") for r in rows}
        fresh = []
        for r in sorted(uncalled(v), key=lambda r: int(r["score"]), reverse=True):
            ph = r["phone"].replace(" ", "")
            if ph in used:
                r["on_sheet"] = "duplicate"
                continue
            used.add(ph)
            fresh.append(r)
            if len(fresh) >= fresh_slots:
                break
        audited = []
        for r in fresh:
            if demo:
                weak = any(k in r["website"].lower() for k in WEAK_SITES)
                probs, has = audit_site(r["website"], r) if (not r["website"] or weak) else ([], [])
            else:
                probs, has = audit_site(r["website"], r)
            audited.append((r, probs, has))
        # businesses with more visible problems first
        audited.sort(key=lambda x: (len(x[1]) * 10 + int(x[0]["score"])), reverse=True)
        for i, (r, probs, has) in enumerate(audited, 1):
            site = r["website"]
            short = re.sub(r"^https?://(www\.)?", "", site).rstrip("/") if site else "None"
            rows.append({
                "Rank": i, "Business": r["name"], "Vertical": v.title(), "Phone": r["phone"],
                "Area": area_of(r["address"]), "Website": short, "Rating": r["rating"],
                "Reviews": r["reviews"], "Problems found": "; ".join(probs) or "None found",
                "Has already": ", ".join(has) or "None found", "Pitch angle": pitch_for(probs),
                "Why them": r["signals"], "Opener": vc["opener"],
                "Google Maps": r["maps_url"], "Outcome": "", "Notes": "", "Follow-up date": ""})
            r["on_sheet"] = today.isoformat()

        with open(out_path(v), "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=SHEET_COLS)
            w.writeheader()
            w.writerows(rows)
        say(f"{v.title()}: {len(rows)} calls ({len(fus)} follow-ups, {len(fresh)} new). "
            f"Searches {searched}, new prospects {new_total}, uncalled left {len(uncalled(v))}. "
            f"Sheet: {out_path(v)}")
        if not demo and len(fresh) < calls - len(fus):
            say(f"{v.title()}: fewer fresh prospects than wanted. Add areas or queries in config.json.")
        summary.append(f"{v.title()} {len(rows)}")

    if not demo:
        state["last_run"] = today.isoformat()
        STATE.write_text(json.dumps(state, indent=2))
        save_master(master)
    notify("Calls ready: " + ", ".join(summary))


if __name__ == "__main__":
    main()
