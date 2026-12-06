# NEXUS AI — Verified B2B Lead Intelligence

A zero-budget platform that finds companies, checks them against evidence from
their own websites, and drafts outreach that a human approves before anything is
sent. It runs entirely on your laptop: FastAPI + SQLite + a dependency-free web
dashboard + a local Ollama model (`llama3:latest`).

## Lead tiers

Each lead gets one tier. The dashboard shows every check behind it.

- **VERIFIED:** the name was confirmed, and the company passed every check below.
- **LIKELY:** the same checks pass, except the name could not be confirmed
  automatically. Real small firms often fail the name check, so these leads are
  shown separately. They are never auto-sent.
- **UNVERIFIED:** anything else. A company whose identity was REJECTED is never promoted.

Checks:

| Check | Passes when |
|---|---|
| Identity validated | The identity validator marked the company `VERIFIED` (not a directory, listicle or generic page title). |
| Official domain known | A company domain was resolved. |
| Qualified by AI scoring | The qualifier classed it `HIGH PRIORITY` or `POTENTIAL` at or above the campaign's minimum score. |
| Evidence from own website | At least one stored page is served from the company's own domain (subdomains included). |

A VERIFIED or LIKELY lead is **contact-ready** when it also has a publicly listed
email whose source page is on the company's domain. Emails are never guessed.

## Pipeline funnel

The Overview page shows counts at each stage (discovered, homepage reached, identity
checked, own-site evidence, qualified, sourced email, drafted) and the biggest loss.
Use it to find where companies drop out on your machine. Common causes: the search
returns few results, sites block the crawler, or the identity name check fails.
Tune the query list and the campaign's minimum score against those numbers.

## Automatic outreach (opt-in)

Auto-send is **off** by default. Turn it on in `.env`:

```
AUTO_SEND_ENABLED=true
SENDER_POSTAL_ADDRESS=12 MG Road, Bengaluru 560001, India   # required
AUTO_SEND_INTERVAL_MINUTES=60
GMAIL_DAILY_SEND_LIMIT=50
```

Each cycle approves and sends only drafts that meet all of these rules:
- the company is VERIFIED (not LIKELY);
- the recipient is a publicly listed email on the company's own domain;
- the draft contains an opt-out line;
- the postal address is appended to the footer.

Sends go through the same path as manual sends, so the daily limit, suppression list
and duplicate-send checks still apply. You can also trigger a cycle from the
Outreach page or with `POST /api/outreach/auto-run`.

Before you turn this on, read the compliance notes below. Automatic sending to
people who have not agreed to hear from you can break the law where you live.

Verification is evidence-based, not a guarantee. Always open a lead and read its
sources before you contact anyone.

## Run it

Requirements: Python 3.11+, and optionally [Ollama](https://ollama.com) with
`llama3:latest` for qualification and drafting.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py                         # opens http://127.0.0.1:8000
```

- Dashboard: `http://127.0.0.1:8000/`
- API docs: `http://127.0.0.1:8000/docs`
- Live checks (need Ollama running and internet access): `NEXUS_LIVE=1 pytest`

Copy `.env.example` to `.env` to change limits, Ollama settings or Gmail settings.

## Dashboard

- **Overview:** verified and contact-ready counts, the verification rate, and the
  most common reasons companies fail verification.
- **Verified leads:** filter by search, country, minimum score, verified-only and
  contact-ready. Open any lead to see its checks, contacts with source links, and
  the evidence pages.
- **Campaigns:** create a campaign, run / pause / resume / cancel it, watch
  progress, and generate drafts for qualified companies.
- **Outreach:** approve or reject drafts, connect Gmail, and send approved drafts.
  Nothing is sent without approval, and sends respect the suppression list and the
  daily limit.

## API highlights

| Endpoint | Purpose |
|---|---|
| `GET /api/leads` | Leads with filters (`verified_only`, `contact_ready`, `min_score`, `country`, `q`, `limit`, `offset`). |
| `GET /api/leads/{id}` | Full lead: checks, contacts, evidence pages, AI assessment. |
| `GET /api/leads/summary` | Lead counts, failure reasons, pipeline and Gmail status. |
| `GET /api/leads/funnel` | Stage-by-stage counts and the biggest drop-off. |
| `POST /api/pipeline/import` | Add companies from your own list (validated, deduplicated). |
| `POST /api/pipeline/cycle`, `GET /api/pipeline/status` | Start a discovery cycle and check its progress. |
| `GET /api/pipeline/daily` | Objectives vs. actuals for today, with shortfall reasons. |
| `POST /api/pipeline/requeue-failed` | Put failed candidates back in the queue. |
| `GET /api/outreach/auto-status`, `POST /api/outreach/auto-run` | Auto-send state and a manual cycle. |
| `GET /api/drafts?status=` | Drafts by status, e.g. `PENDING_APPROVAL`. |
| `POST /api/campaigns`, `…/run`, `…/pause`, `…/resume`, `…/cancel` | Campaign control. |
| `POST /api/campaigns/{id}/generate-emails` | Create drafts for qualified companies. |
| `POST /api/email-drafts/{id}/approve` / `reject` | Human approval gate. |
| `POST /api/campaigns/{id}/send-approved` | Send approved drafts through Gmail. |

## Daily pipeline

```
Sources ─► discovery_queue (dedup, persists across days) ─► research ─► Ollama qualification
                                                                  │
                 approval queue ◄── drafts ◄── contact + MX check ◄┘
                      │
          controlled sending (warm-up cap, daily limit, suppression)
                      │
                 reply tracking
```

**Sources**

| Source | How | Notes |
|---|---|---|
| Web search | DuckDuckGo queries built from countries and industries | Free; rate-limited; directories filtered out |
| CSV / manual import | `POST /api/pipeline/import` or your own CSV | Use lists you're entitled to use: your CRM, conference lists, Maps exports you downloaded yourself |
| Google Places | Official API, needs `GOOGLE_PLACES_API_KEY` | Keeps only businesses with a website. Check Google's pricing and terms first |

Instagram and LinkedIn are not scraped. Automated scraping breaks their terms. To use
companies from those platforms, export or enter them yourself and import them.

**Queue rules.** A domain is queued once, ever. A company already in the database is
never queued again. Re-sightings only increase `times_seen`.

**Daily objectives.** `PIPELINE_DAILY_CANDIDATES` (default 300) is the target for new
unique candidates. Verified, likely and contact-ready counts are measured, not
forced. If the target is missed, the report says why, using the rejection reasons from
today's ledger.

**Email checks.** Every draft's recipient is checked for syntax and for a mail server
(MX record). Only `MX_OK` addresses can be drafted for auto-send. MX_OK means the domain
accepts mail, not that the mailbox exists.

**Warm-up.** The daily send cap ramps up: 20 on day 0, then +10 a day, never above
`GMAIL_DAILY_SEND_LIMIT`. This applies to manual and automatic sends.

**Running a cycle**

```bash
curl -X POST localhost:8000/api/pipeline/cycle -H 'content-type: application/json' -d '{"process_limit": 25}'
curl localhost:8000/api/pipeline/daily
```

Or click **Run discovery cycle** on the Overview page. A cycle runs in the background,
one at a time. Each candidate needs a crawl and an Ollama call, so on a laptop CPU, 300
candidates can take many hours. `process_limit` sets how many are researched per cycle.

## Zero-budget and compliance notes

- Discovery uses DuckDuckGo (`ddgs`) and crawling respects `robots.txt` and crawl delays.
- Only publicly listed contact details are stored, each with its source URL.
- Check the rules for your recipients before sending at scale (for example India's
  DPDP Act and IT Act, GDPR/PECR in the EU and UK, CAN-SPAM in the US). Keep
  opt-out language and a valid postal address in every email.
- Gmail's free accounts have daily sending limits. Keep `GMAIL_DAILY_SEND_LIMIT`
  low and warm up slowly.

## Tests

```bash
pytest                 # 68 offline tests (live tests skip by default)
NEXUS_LIVE=1 pytest    # also runs live Ollama and discovery tests
```

## Layout

```
app/
  main.py              FastAPI app; serves the dashboard at /
  web/                 Dashboard: index.html, styles.css, app.js (no build step)
  api/                 routes.py (health), v2_routes.py (campaigns, drafts, Gmail), leads_routes.py (verified leads)
  leads/verification.py  Verification rules: checks, contact-readiness, summaries
  campaigns/           Orchestrator with pause/resume/cancel and target-lead logic
  discovery/ research/ signals/ intelligence/ outreach/ exports/   Pipeline stages
tests/                 pytest suite
```
