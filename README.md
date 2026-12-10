# Scout: lead generation pipeline

A daily ETL pipeline that turns Google Maps listings into a ranked sales call sheet.

Every weekday at 07:30 Scout searches for independent kitchen and bathroom fitters across North London and Hertfordshire. It drops chains and closed businesses, scores the rest, checks each website for problems, brings back anyone due a follow-up call, and writes one CSV ready to work through.

I built it for Niqence, the agency I co-founded, which sells enquiry-reply and follow-up systems to trades businesses.

## Results so far

Between 15 October and 9 December 2026 Scout produced **35 daily call sheets** covering about **900 unique businesses**, with nobody repeated across days.

The weak link turned out to be people, not code: call outcomes have to be typed back into the sheet for follow-ups to work, and that often didn't happen. Making that step easier is the next upgrade (see below).

## How it works

```mermaid
flowchart LR
    A[config.json<br/>areas, queries,<br/>chains to skip] --> B[Extract<br/>Google Places API]
    B --> C[Filter<br/>no phone, closed,<br/>chains, 400+ reviews]
    C --> D[Score<br/>rule-based points]
    D --> E[(prospects.csv<br/>master table)]
    E --> F[Dedupe<br/>place ID + phone]
    G[Past call sheets<br/>with outcomes] --> H[Follow-ups due]
    F --> I[Website audit]
    I --> J[Rank + pitch line]
    H --> K[Today's call sheet<br/>CSV]
    J --> K
```

| Stage | What happens |
|---|---|
| **Extract** | Text search on the Places API (New), e.g. `kitchen fitter in Walthamstow, London`. A field mask asks only for the 10 fields used, which keeps each call in the cheapest billing tier. |
| **Rotate** | A cursor in `data/state.json` walks through every query and area pair, so each day searches somewhere new. It stops early once there are enough uncalled prospects (max 16 searches a run). |
| **Filter** | Drops rows with no phone, businesses not marked `OPERATIONAL`, known chains, and anything over 400 reviews (already well served). |
| **Score** | Points-based model, explained below. |
| **Load** | New prospects are appended to `data/prospects.csv`, keyed on Google place ID. This master table is what stops anyone appearing twice. |
| **Dedupe** | Phone numbers are also checked, because one business can have two Google listings. |
| **Follow-ups** | Reads every past sheet. The latest outcome per business decides if it comes back (see rules below). |
| **Audit** | Fetches each homepage and records only what it can see: errors, no HTTPS, slow load, no mobile layout, no quote form, no tap-to-call, dead quote buttons, leftover template text, old footer year, no reviews. It also notes tools they already have (booking, WhatsApp, live chat), which weaken the pitch. |
| **Rank** | Follow-ups first (`F1`, `F2`...), then new businesses ordered by number of problems found and score. Each row gets a one-line pitch based on its strongest problem. |

### Scoring model

Every prospect starts at 50.

| Signal | Points | Why it matters |
|---|---|---|
| No website | +20 | Enquiries can only come by phone |
| Basic site only (Wix, Facebook, Checkatrade...) | +12 | They don't own their enquiries |
| No Google reviews | +15 | Review requests are part of what we sell |
| Fewer than 10 reviews | +12 | Same |
| Rating under 4.0 | +15 | Unhappy reviews are costing them work |
| 10 to 150 reviews | +8 | Established independent, can afford to pay |
| Rating 4.7+ | +5 | Good business, worth helping |

Weights per sector live in `config.json`, so the same pipeline can serve clinics or events by switching a flag.

### Follow-up rules

| Last outcome | Comes back? |
|---|---|
| `callback` | Yes, on or after the follow-up date |
| `no answer` | Yes, 2+ days later, up to 3 tries |
| Carried follow-up with no outcome yet | Yes |
| `not interested`, `do not call`, closed | Never |

## Output

One row per call. See the full example from a demo run: [`sample_output/DEMO Fitters Call Sheet.csv`](sample_output/DEMO%20Fitters%20Call%20Sheet.csv). The phone numbers there are fake.

| Rank | Business | Area | Rating | Reviews | Problems found | Pitch angle |
|---|---|---|---|---|---|---|
| 1 | Hearth & Tile Installers | E5 | 5.0 | 6 | No website; only 6 Google reviews; no opening hours | You've only got a handful of Google reviews, so a competitor with 60 looks like the safer choice even if your work is better. |
| 2 | Greenway Bathroom Studio | N18 | 3.6 | 21 | Low Google rating (3.6); no proper website (Wix) | Your Google rating is under 4 stars, and most people won't call a fitter below that. |

Full columns: `Rank, Business, Vertical, Phone, Area, Website, Rating, Reviews, Problems found, Has already, Pitch angle, Why them, Opener, Google Maps, Outcome, Notes, Follow-up date`. The last three are filled in by the caller and feed the next day's run.

## AI fallback

The pipeline runs on a Mac with launchd. If the Mac job doesn't run, a scheduled Claude Code agent checks for today's sheet at 07:45. If it's missing, the agent rebuilds it in the same format: it reads past sheets for follow-ups and dedupe, searches Google Maps, and writes the CSV back to the shared folder. It marks any website it couldn't open as "not checked yet" instead of guessing.

## Data and compliance

- Public business listings only. No personal mobile numbers scraped from other sites.
- Every number is checked against the Corporate TPS before a first call, and `do not call` is permanent.
- Real call sheets, the master table and the API key are git-ignored. Everything in this repo uses made-up businesses.

## Run it

Needs Python 3.9+ and nothing else (standard library only).

```bash
# Demo with made-up businesses: no key, no network, costs nothing
python3 scout.py --demo
# -> output/Fitters/DEMO Fitters Call Sheet.csv

# Real run
cp .env.example .env          # add a Google Places API (New) key
python3 scout.py              # today's sheet, skipped if it already exists
python3 scout.py --force      # rebuild today's sheet
python3 scout.py --calls 30   # more rows

# Schedule weekdays at 07:30 (macOS)
./scheduling/install_macos.sh

# Tests: unit tests plus an end-to-end demo run
python3 -m unittest discover -s tests -v
```

Set `SCOUT_OUTPUT_DIR` to write sheets somewhere else, such as a shared folder.

## Project structure

```
scout.py                 the pipeline (extract, filter, score, dedupe, audit, rank, write)
config.json              sectors, search phrases, areas, chains to skip, scoring limits
data/demo_places.json    made-up API responses for the demo and tests
tests/test_scout.py      filter, scoring, follow-up and end-to-end tests
scheduling/              launchd install and uninstall scripts
sample_output/           a demo call sheet
```

## What I'd do next

- **Make outcome logging easy.** Push the sheet to Google Sheets with a dropdown for `Outcome`, so calls get logged from a phone.
- **Move the master table to Postgres** (or SQLite) and report on conversion by area, score band and problem type, to check the scoring model actually predicts who books a meeting.
- **Run it in GitHub Actions** instead of on a laptop, so it doesn't depend on one machine being awake.

## Tech

Python (standard library) · Google Places API (New) · CSV · launchd · GitHub Actions · Claude Code
