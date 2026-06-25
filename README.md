# Lead Assessment Platform

A Flask-based web application that automatically enriches, scores, and generates outreach content for inbound leads — using a pipeline of public and commercial APIs and a Groq-hosted LLM.

---

## Overview

When a lead is submitted through the web form (or via the included batch script), the platform:

1. **Validates** the contact's email address (AbstractAPI).
2. **Enriches** the company with firmographic data — market cap, industry, employee count — via Yahoo Finance (public companies) or Firecrawl website crawls (private companies).
3. **Gathers recent news** about the company (NewsAPI).
4. **Looks up the domain** for technographics and employee metrics (Hunter.io).
5. **Scores** the lead deterministically (0–100) based on email deliverability, company scale, industry fit, tech stack, and growth signals.
6. **Calls a Groq LLM** to produce a personalized outreach email, a lead summary, and sales-rep insights — all informed by the real-time data collected above.
7. **Persists** every enriched record to `leads.csv` for export and review.

All enrichment runs asynchronously in a background thread; the web UI polls and displays results as they arrive.

---

## Architecture

```
Browser / run_preset_submissions.py
        │
        │  POST /submit
        ▼
    Flask (app.py)
        │
        ├─ normalize & validate
        │
        └─ Thread ──► process_lead()
                           │
                           ├─ AbstractAPI   (email deliverability)
                           ├─ Hunter.io     (domain / technographics)
                           ├─ Yahoo Finance (public company data)
                           ├─ NewsAPI       (recent headlines)
                           ├─ Firecrawl     (website crawl, private cos.)
                           │
                           ├─ extract_structured_company_fields()
                           │    └─ Groq llama-3.1-8b-instant (fast pass)
                           │
                           ├─ calculate_deterministic_score()
                           │
                           └─ Groq main model (outreach + insights)
                                    │
                                    └─ append row ──► leads.csv
```

---

## Project structure

```
.
├── app.py                      # Flask API and all enrichment logic
├── index.html                  # Single-file frontend (form + live table)
├── run_preset_submissions.py   # CLI batch-submission and validation script
├── leads.csv                   # Runtime output (git-ignored)
├── .env.example                # Environment variable template
├── .gitignore
├── LICENSE
├── CONTRIBUTING.md
└── README.md
```

---

## Prerequisites

- Python 3.10+
- API keys for each service (see [API keys](#api-keys) below)

---

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/your-username/lead-assessment-platform.git
cd lead-assessment-platform
```

### 2. Create a virtual environment

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

### 3. Install dependencies

```bash
pip install flask groq firecrawl-py yfinance requests python-dotenv
```

> **Note:** A `requirements.txt` is not included because the exact version constraints depend on your Python environment. Pin versions as needed for production deployments.

### 4. Configure environment variables

```bash
cp .env.example .env
```

Open `.env` and fill in each value (see [API keys](#api-keys)).

### 5. Run the server

```bash
python app.py
```

The app is available at [http://127.0.0.1:5000](http://127.0.0.1:5000).

---

## Usage

### Web form

Open [http://127.0.0.1:5000](http://127.0.0.1:5000), fill in the lead fields, and click **Submit lead**. The table polls automatically and shows enriched data when the background job completes (typically 15–60 seconds per lead, depending on API latency).

### Batch submission

```bash
python run_preset_submissions.py --base-url http://127.0.0.1:5000
```

This submits all leads in `PRESET_LEADS` and validates both the HTTP response and the resulting CSV rows. Edit `PRESET_LEADS` in the script to customize the test data.

### CSV export

Click **Download CSV** in the UI, or fetch directly:

```
GET /leads.csv
```

---

## API keys

| Variable | Service | Free tier |
|---|---|---|
| `GROQ_API_KEY` | [Groq](https://console.groq.com) | Yes |
| `ABSTRACT_API_KEY` | [AbstractAPI Email Validation](https://www.abstractapi.com/api/email-validation-verification-api) | Yes (100 req/month) |
| `HUNTER_API_KEY` | [Hunter.io](https://hunter.io) | Yes (25 searches/month) |
| `NEWS_API_KEY` | [NewsAPI](https://newsapi.org) | Yes (developer plan) |
| `FIRECRAWL_API_KEY` | [Firecrawl](https://www.firecrawl.dev) | Yes (limited crawls) |

All services have generous free tiers sufficient for evaluation and development.

---

## Configuration

Two optional variables in `.env` control behavior without code changes:

| Variable | Default | Description |
|---|---|---|
| `COMPANY_NAME` | `Your Company` | Name inserted into LLM-generated outreach emails |
| `GROQ_MAIN_MODEL` | `llama-3.3-70b-versatile` | Groq model used for the main analysis pass |

---

## Customizing the scoring model

The scoring logic lives in `calculate_deterministic_score()` in `app.py`. Two sets of keywords control the ICP (Ideal Customer Profile) match:

```python
TARGET_KEYWORDS = {
    "real estate", "healthcare", "medical",
    "multifamily", "housing", "senior living",
}

HIGH_VALUE_TECH = {"salesforce", "webflow", "google-analytics", "hubspot"}
```

Edit these sets to match your own target market. Adjusting the point values assigned to each factor is straightforward — every decision is documented with inline comments.

---

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Serves `index.html` |
| `POST` | `/submit` | Accepts a lead JSON body, returns 202 |
| `GET` | `/api/leads` | Returns all leads as JSON (`?email=` filter supported) |
| `GET` | `/leads.csv` | Downloads `leads.csv` |

### POST /submit — request body

```json
{
  "first_name": "Jane",
  "last_name": "Smith",
  "email": "jane@example.com",
  "company": "Acme Corp",
  "address": "123 Main St",
  "city": "Austin",
  "state": "TX",
  "country": "United States"
}
```

`first_name`, `last_name`, and `email` are required. All other fields are optional but improve enrichment quality.

---

## Known limitations

- **Concurrency:** `leads.csv` is a flat file with a threading lock; not suitable for high-volume concurrent writes. Replace with a database for production use.
- **Rate limits:** Free-tier API quotas are low. The batch script waits 30 seconds between submissions to avoid exhausting limits.
- **LLM hallucination:** Outreach emails and summaries are AI-generated and should be reviewed before use.
- **Firecrawl timeout:** Website crawls can take 30+ seconds for larger domains.

---

## License

MIT — see [LICENSE](LICENSE).
