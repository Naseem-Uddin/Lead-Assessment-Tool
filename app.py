"""Flask lead-capture API: enrichment, scoring, and LLM-generated outreach."""

from __future__ import annotations

import csv
import json
import os
from datetime import datetime, timedelta
from threading import Lock, Semaphore, Thread
from typing import Any, Dict, List, Mapping, Optional, Tuple

import requests
import yfinance as yf
from firecrawl import Firecrawl
from flask import Flask, jsonify, request, send_from_directory
from groq import Groq

app = Flask(__name__)

CSV_FILE = "leads.csv"
FIRECRAWL_LOCK = Semaphore(1)
CSV_RW_LOCK = Lock()
MAX_PREPROCESS_PROMPT_CHARS = 9000
MAX_MAIN_PROMPT_CHARS = 14000

# ---------------------------------------------------------------------------
# Configuration — override via environment variables in .env
# ---------------------------------------------------------------------------

# Display name used in AI-generated outreach emails (set in .env)
COMPANY_NAME: str = os.getenv("COMPANY_NAME", "Your Company")

# Groq model used for the main analysis / outreach generation step.
# Must be a valid model available on your Groq account.
# Recommended: "llama-3.3-70b-versatile" or "mixtral-8x7b-32768"
GROQ_MAIN_MODEL: str = os.getenv("GROQ_MAIN_MODEL", "llama-3.3-70b-versatile")

# ---------------------------------------------------------------------------
# CSV schema
# ---------------------------------------------------------------------------

# CSV column order (must match writer row keys)
CSV_FIELDNAMES: List[str] = [
    "score",
    "score_reasoning",
    "outreach_subject",
    "outreach_body",
    "lead_summary",
    "priority_level",
    "sales_rep_insights",
    "first_name",
    "last_name",
    "email",
    "company",
    "address",
    "city",
    "state",
    "country",
]


def read_leads_from_disk() -> List[Dict[str, str]]:
    """Return all CSV rows as dicts (empty list if file missing). Thread-safe."""
    if not os.path.isfile(CSV_FILE):
        return []

    with CSV_RW_LOCK:
        with open(CSV_FILE, newline="", encoding="utf-8") as csv_file:
            return list(csv.DictReader(csv_file))


LeadPayload = Dict[str, Any]
CompanyIntel = Dict[str, Any]
EmailIntel = Dict[str, Any]
HunterIntel = Dict[str, Any]


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------


def normalize_text(value: Any) -> str:
    """Return stripped string form of value, or empty string for None."""
    if value is None:
        return ""
    return str(value).strip()


def normalize_for_compare(value: Any) -> str:
    """Lowercase stripped text for case-insensitive comparisons."""
    return normalize_text(value).lower()


def truncate_text(value: Any, max_chars: int) -> str:
    """Truncate text to max_chars with an ellipsis marker if shortened."""
    text = normalize_text(value)
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + " ...[truncated]"


def to_compact_json(data: Any, max_chars: int) -> str:
    """Serialize data as compact JSON and truncate to max_chars."""
    try:
        serialized = json.dumps(data, ensure_ascii=True, separators=(",", ":"))
    except (TypeError, ValueError):
        serialized = "{}"
    return truncate_text(serialized, max_chars)


def estimate_tokens_from_chars(text: str) -> int:
    """Rough token estimate (~4 characters per token for English-like text)."""
    return max(1, len(normalize_text(text)) // 4)


def coerce_to_int(value: Any) -> Optional[int]:
    """Parse ints from int, float, or digit-containing strings; else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = normalize_text(value)
    if not text:
        return None
    digits_only = "".join(ch for ch in text if ch.isdigit())
    if not digits_only:
        return None
    try:
        return int(digits_only)
    except ValueError:
        return None


def format_title_text(value: Any) -> str:
    """Title-case display text."""
    normalized = normalize_text(value)
    return normalized.title() if normalized else ""


def split_full_name(full_name: Any) -> Tuple[str, str]:
    """Split a single full name string into (first, last) title-cased parts."""
    name = normalize_text(full_name)
    if not name:
        return "", ""
    parts = name.split()
    if len(parts) == 1:
        return format_title_text(parts[0]), ""
    return format_title_text(parts[0]), format_title_text(" ".join(parts[1:]))


def is_valid_email(email: Any) -> bool:
    """Basic structural email validation."""
    normalized_email = normalize_for_compare(email)
    if "@" not in normalized_email:
        return False
    local_part, _, domain_part = normalized_email.partition("@")
    return bool(local_part and domain_part and "." in domain_part)


# ---------------------------------------------------------------------------
# Validation and normalization
# ---------------------------------------------------------------------------


def validate_lead_data(lead: LeadPayload) -> List[str]:
    """Return a list of validation error messages (empty if valid)."""
    errors: List[str] = []
    if not lead.get("first_name"):
        errors.append("First name is required.")
    if not lead.get("last_name"):
        errors.append("Last name is required.")
    if not lead.get("email"):
        errors.append("Email is required.")
    elif not is_valid_email(lead.get("email")):
        errors.append("Email format is invalid.")
    return errors


def normalize_input_data(payload: Optional[Mapping[str, Any]]) -> LeadPayload:
    """Normalize incoming JSON lead fields for storage and APIs."""
    lead: LeadPayload = dict(payload or {})
    first_name = format_title_text(lead.get("first_name"))
    last_name = format_title_text(lead.get("last_name"))

    if not first_name and not last_name:
        first_name, last_name = split_full_name(lead.get("name"))

    lead["first_name"] = first_name
    lead["last_name"] = last_name
    lead["name"] = f"{first_name} {last_name}".strip()
    lead["email"] = normalize_for_compare(lead.get("email"))
    lead["company"] = format_title_text(lead.get("company"))
    lead["address"] = format_title_text(lead.get("address"))
    lead["city"] = format_title_text(lead.get("city"))
    lead["state"] = format_title_text(lead.get("state"))
    lead["country"] = format_title_text(lead.get("country"))

    return lead


# ---------------------------------------------------------------------------
# Company intelligence
# ---------------------------------------------------------------------------


def extract_structured_company_fields(
    raw_scraped_markdown: str,
    raw_news_articles: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """
    Run a fast LLM pass to pull structured fields from noisy scrape + news text.

    Returns parsed JSON dict or None on failure.
    """
    groq_client = Groq()
    trimmed_scrape = truncate_text(raw_scraped_markdown, 5000)
    trimmed_news_json = to_compact_json(raw_news_articles, 2500)

    extraction_prompt = f"""
    Extract only the following information from the provided text and news.
    If a data point is missing, return "Unknown".

    DATA POINTS:
    - Industry (Be specific: e.g., 'Multifamily Real Estate' or 'Primary Care Healthcare')
    - Estimated Employee Count
    - Is the company hiring for sales, leasing, or administrative roles? (True/False)
    - Sentiment of recent news (Positive/Negative/Neutral)
    - Key Business focus (1 sentence)

    RAW SCRAPED TEXT:
    {trimmed_scrape}

    RAW NEWS DATA:
    {trimmed_news_json}

    RETURN ONLY VALID JSON:
    {{
        "industry": "",
        "employee_estimate": null,
        "is_hiring": false,
        "news_sentiment": "",
        "business_focus": ""
    }}
    """

    extraction_prompt = truncate_text(extraction_prompt, MAX_PREPROCESS_PROMPT_CHARS)

    print(
        f"Preprocess prompt size: {len(extraction_prompt)} chars "
        f"(~{estimate_tokens_from_chars(extraction_prompt)} tokens)"
    )

    try:
        completion = groq_client.chat.completions.create(
            model="llama-3.1-8b-instant",
            temperature=0.0,
            messages=[{"role": "user", "content": extraction_prompt}],
            response_format={"type": "json_object"},
        )

        content = completion.choices[0].message.content
        parsed_data = json.loads(content)

        if isinstance(parsed_data, list) and len(parsed_data) > 0:
            parsed_data = parsed_data[0]

        if not isinstance(parsed_data, dict):
            print("Extraction LLM returned invalid structure.")
            return None

        return parsed_data

    except Exception as exc:
        print(f"Extraction LLM failed: {exc}")
        return None


def fetch_company_intelligence(company_name: str, email_domain: str) -> CompanyIntel:
    """
    Build company intel: Yahoo Finance (public), NewsAPI, optional Firecrawl (private),
    then merge LLM-extracted structured fields.
    """
    company_intel: CompanyIntel = {
        "market_cap": None,
        "industry": "Unknown",
        "employees": None,
        "is_private": True,
        "news": [],
        "scraped_hiring": False,
        "scraped_description": "",
        "news_sentiment": "Neutral",
    }

    combined_scrape_markdown = ""
    news_articles_raw: List[Dict[str, Any]] = []

    # 1. Yahoo Finance (public companies)
    try:
        search = yf.Search(company_name, max_results=1)
        if search.quotes:
            ticker_symbol = search.quotes[0]["symbol"]
            info = yf.Ticker(ticker_symbol).info
            if "marketCap" in info:
                company_intel.update(
                    {
                        "market_cap": info.get("marketCap"),
                        "industry": info.get("industry", "Unknown"),
                        "employees": info.get("fullTimeEmployees"),
                        "is_private": False,
                        "source": "Yahoo Finance",
                    }
                )
    except Exception:
        pass

    # 2. NewsAPI — recent articles about the company
    one_week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    try:
        query = f'"{company_name}" AND (funding OR hiring OR expansion)'
        news_url = (
            f"https://newsapi.org/v2/everything?q={query}&from={one_week_ago}"
            f"&apiKey={os.getenv('NEWS_API_KEY')}"
        )
        news_response = requests.get(news_url, timeout=30).json()
        news_articles_raw = news_response.get("articles", [])[:5]
        company_intel["news"] = [
            {"title": article.get("title"), "desc": article.get("description")}
            for article in news_articles_raw
        ]
    except Exception:
        pass

    # 3. Firecrawl — website scrape for private companies
    if company_intel.get("is_private"):
        try:
            with FIRECRAWL_LOCK:
                firecrawl = Firecrawl(api_key=os.getenv("FIRECRAWL_API_KEY"))
                crawl_job = firecrawl.crawl(
                    url=f"https://{email_domain}",
                    limit=5,
                    scrape_options={"formats": ["markdown", "html"]},
                )

            crawl_payload: Any = (
                crawl_job.model_dump() if hasattr(crawl_job, "model_dump") else crawl_job
            )

            if (
                isinstance(crawl_payload, dict)
                and crawl_payload.get("status") == "completed"
                and "data" in crawl_payload
            ):
                documents = crawl_payload["data"]
                combined_scrape_markdown = "\n\n".join(
                    doc.get("markdown", "")
                    for doc in documents
                    if isinstance(doc, dict)
                )
                print(f"Successfully crawled {len(documents)} pages for {email_domain}")
            else:
                status = (
                    crawl_payload.get("status")
                    if isinstance(crawl_payload, dict)
                    else "unknown"
                )
                print(f"Crawl for {email_domain} did not return data. Status: {status}")

        except Exception as exc:
            print(f"Firecrawl crawl failed: {exc}")

    # 4. LLM extraction pass — merge structured fields from scraped content
    extracted = extract_structured_company_fields(combined_scrape_markdown, news_articles_raw)

    if extracted:
        company_intel.update(
            {
                "industry": extracted.get("industry", "Unknown"),
                "employees": extracted.get("employee_estimate") or company_intel["employees"],
                "scraped_hiring": extracted.get("is_hiring", False),
                "scraped_description": extracted.get("business_focus", ""),
                "news_sentiment": extracted.get("news_sentiment", "Neutral"),
            }
        )

    return company_intel


# ---------------------------------------------------------------------------
# Lead scoring
# ---------------------------------------------------------------------------


def calculate_deterministic_score(
    lead: LeadPayload,
    email_intel: EmailIntel,
    hunter_intel: HunterIntel,
    company_intel: CompanyIntel,
) -> Tuple[int, str]:
    """
    Compute a 0–100 lead quality score with human-readable reasoning.

    Scoring factors:
      - Email deliverability  (AbstractAPI)
      - Company scale         (Yahoo Finance / Firecrawl / Hunter.io)
      - Target industry       (configurable keywords checked against industry + Hunter tags)
      - Digital maturity      (Hunter.io technographics)
      - Growth momentum       (news sentiment + active hiring)

    Customize TARGET_KEYWORDS and HIGH_VALUE_TECH to match your ideal customer profile.
    """
    score = 0
    reasons: List[str] = []

    # --- Configurable ICP parameters ---
    # Industries you want to prioritize. Checked against both the company's
    # industry field and Hunter.io tags (case-insensitive substring match).
    TARGET_KEYWORDS = {
        "real estate",
        "healthcare",
        "medical",
        "multifamily",
        "housing",
        "senior living",
    }

    # Tech stack signals that indicate digital maturity / sales-tool familiarity.
    HIGH_VALUE_TECH = {"salesforce", "webflow", "google-analytics", "hubspot"}

    # Extract Hunter-specific data
    h_data = hunter_intel.get("data", {})
    h_tags = [t.lower() for t in h_data.get("tags", [])]
    h_tech = [t.lower() for t in h_data.get("tech", [])]

    # 1. Email deliverability
    deliverability = normalize_for_compare(
        email_intel.get("deliverability")
        or email_intel.get("email_deliverability", {}).get("status")
    )
    if deliverability == "deliverable":
        score += 20
        reasons.append("+20: Verified deliverable email; AbstractAPI\n")
    else:
        score -= 30
        reasons.append("-30: Email not deliverable; AbstractAPI\n")

    # 2. Company scale
    market_cap = coerce_to_int(company_intel.get("market_cap")) or 0
    employee_count = coerce_to_int(company_intel.get("employees")) or coerce_to_int(
        h_data.get("metrics", {}).get("employees")
    )

    if market_cap > 1_000_000_000:
        score += 25
        reasons.append("+25: Enterprise scale (public); Yahoo Finance / Firecrawl\n")
    elif employee_count and employee_count > 250:
        score += 15
        reasons.append("+15: Large organization; Yahoo Finance / Firecrawl\n")
    elif employee_count and employee_count > 50:
        score += 8
        reasons.append("+8: Mid-sized organization; Yahoo Finance / Firecrawl\n")

    # 3. Target industry match
    industry_norm = normalize_for_compare(company_intel.get("industry", ""))
    if any(k in industry_norm for k in TARGET_KEYWORDS) or any(
        k in h_tags for k in TARGET_KEYWORDS
    ):
        score += 35
        reasons.append(
            "+35: Target industry match; Yahoo Finance / Firecrawl / Hunter.io\n"
        )
    else:
        score -= 15
        reasons.append(
            "-15: Outside target industry; Yahoo Finance / Firecrawl / Hunter.io\n"
        )

    # 4. Digital maturity (technographics)
    if any(t in h_tech for t in HIGH_VALUE_TECH):
        score += 10
        reasons.append("+10: Modern tech stack detected; Hunter.io\n")

    # 5. Growth momentum
    sentiment = normalize_for_compare(company_intel.get("news_sentiment"))
    if sentiment == "positive":
        score += 10
        reasons.append("+10: Positive news sentiment; NewsAPI / Firecrawl\n")

    if company_intel.get("scraped_hiring"):
        score += 10
        reasons.append("+10: Active hiring detected; Firecrawl\n")

    score = max(0, min(100, score))
    return score, "; ".join(reasons)


# ---------------------------------------------------------------------------
# Lead processing
# ---------------------------------------------------------------------------


def process_lead(lead: LeadPayload) -> Optional[Dict[str, Any]]:
    """
    Fetch third-party intelligence, score the lead, call the main LLM, return parsed JSON.

    Returns None if any critical step fails.
    """
    try:
        # Email reputation check (AbstractAPI)
        abstract_url = (
            "https://emailreputation.abstractapi.com/v1/"
            f"?api_key={os.getenv('ABSTRACT_API_KEY')}&email={lead['email']}"
        )
        email_response = requests.get(abstract_url, timeout=30)
        email_intel: EmailIntel = email_response.json()

        email_domain = lead["email"].split("@", 1)[1]

        # Company domain lookup (Hunter.io)
        hunter_url = (
            "https://api.hunter.io/v2/companies/find"
            f"?domain={email_domain}&api_key={os.getenv('HUNTER_API_KEY')}"
        )
        hunter_response = requests.get(hunter_url, timeout=30)
        hunter_intel: HunterIntel = hunter_response.json()

        # Multi-source company intelligence
        company_intel = fetch_company_intelligence(lead.get("company", ""), email_domain)

        # Deterministic scoring
        deterministic_score, score_reasons = calculate_deterministic_score(
            lead, email_intel, hunter_intel, company_intel
        )

        main_prompt = f"""
            TASK:
            You are an expert B2B SaaS sales analyst.
            A lead has been scored {deterministic_score}/100 by our system.
            Score breakdown: {score_reasons}
            (Each factor notes which API provided the signal.)

            Instructions:
            1. Evaluate the news. If it shows growth or hiring, increase priority.
               If it shows layoffs or controversy, decrease priority.
            2. Provide specific sentiment-based insights in the 'sales_rep_insights' block.
            3. Draft a concise professional outreach email (≤125 words) from a sales
               development representative at {COMPANY_NAME} to the lead below.
               The email should open a conversation about how {COMPANY_NAME} can help
               their organization.

            INPUT DATA:
            Name: {lead.get('first_name')} {lead.get('last_name')}
            Email: {lead.get('email')}
            Company: {lead.get('company')}
            Location: {lead.get('address')}, {lead.get('city')}, {lead.get('state')}, {lead.get('country')}

            Email Intelligence: {json.dumps(email_intel)}
            Company Intelligence: {json.dumps(hunter_intel)}

            LEAD NEWS (Last 7 Days):
            {json.dumps(company_intel.get("news", []))}

            FINANCIAL CONTEXT:
            {json.dumps(company_intel)}

            Return ONLY valid JSON in the format below:
            {{
                "outreach_email_subject": "",
                "outreach_email_body": "",
                "sales_rep_insights": {{
                    "lead_summary": "",
                    "value_drivers": [],
                    "risks_or_concerns": [],
                    "research_recommendations": [],
                    "personalization_angles": [],
                    "priority_level": "High/Medium/Low based on score {deterministic_score}"
                }}
            }}
        """

        main_prompt = truncate_text(main_prompt, MAX_MAIN_PROMPT_CHARS)

        print(
            f"Main LLM prompt size: {len(main_prompt)} chars "
            f"(~{estimate_tokens_from_chars(main_prompt)} tokens)"
        )

        groq_client = Groq()
        completion = groq_client.chat.completions.create(
            model=GROQ_MAIN_MODEL,
            temperature=0.3,
            messages=[{"role": "user", "content": main_prompt}],
        )

        raw_llm_text = completion.choices[0].message.content or ""
        raw_llm_text = raw_llm_text.strip()
        raw_llm_text = raw_llm_text.replace("```json", "").replace("```", "").strip()

        json_start = raw_llm_text.find("{")
        json_end = raw_llm_text.rfind("}") + 1
        llm_result: Dict[str, Any] = json.loads(raw_llm_text[json_start:json_end])

        llm_result["lead_score"] = deterministic_score
        llm_result["score_reasoning"] = score_reasons

        return llm_result

    except Exception as exc:
        print(f"Processing error: {exc}")
        return None


# ---------------------------------------------------------------------------
# Background worker
# ---------------------------------------------------------------------------


def run_enrichment_in_background(lead: LeadPayload) -> None:
    """Background worker: process lead and append one row to the leads CSV."""
    print(f"Starting background enrichment for: {lead['email']}")
    llm_result = process_lead(lead)

    if not llm_result:
        return

    csv_row = {
        "score": llm_result["lead_score"],
        "score_reasoning": llm_result["score_reasoning"],
        "outreach_subject": llm_result["outreach_email_subject"],
        "outreach_body": llm_result["outreach_email_body"],
        "lead_summary": llm_result["sales_rep_insights"]["lead_summary"],
        "priority_level": llm_result["sales_rep_insights"]["priority_level"],
        "sales_rep_insights": json.dumps(llm_result["sales_rep_insights"], ensure_ascii=True),
        "first_name": lead["first_name"],
        "last_name": lead["last_name"],
        "email": lead["email"],
        "company": lead.get("company", ""),
        "address": lead.get("address", ""),
        "country": lead.get("country", ""),
        "city": lead.get("city", ""),
        "state": lead.get("state", ""),
    }

    file_exists = os.path.isfile(CSV_FILE)

    with CSV_RW_LOCK:
        with open(CSV_FILE, "a", newline="", encoding="utf-8") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDNAMES)
            if not file_exists:
                writer.writeheader()
            writer.writerow(csv_row)

    print(f"Lead saved successfully: {lead['email']}")


# ---------------------------------------------------------------------------
# Flask routes
# ---------------------------------------------------------------------------


@app.route("/")
def index() -> Any:
    """Serve the lead capture HTML."""
    return send_from_directory(".", "index.html")


@app.route("/api/leads", methods=["GET"])
def api_list_leads() -> Any:
    """
    Return saved leads as JSON for the dashboard.

    Query params:
        email: optional filter — only rows matching that email (newest first).
    """
    email_filter = normalize_for_compare(request.args.get("email", ""))
    rows = read_leads_from_disk()
    rows = list(reversed(rows))

    if email_filter:
        rows = [
            row
            for row in rows
            if normalize_for_compare(row.get("email", "")) == email_filter
        ]

    return jsonify({"leads": rows})


@app.route("/leads.csv", methods=["GET"])
def download_leads_csv() -> Any:
    """Download the leads CSV file."""
    if not os.path.isfile(CSV_FILE):
        return jsonify({"error": "No leads file yet. Submit a lead first."}), 404

    return send_from_directory(
        ".",
        CSV_FILE,
        mimetype="text/csv",
        as_attachment=True,
        download_name="leads.csv",
    )


@app.route("/submit", methods=["POST"])
def submit() -> Tuple[Any, int]:
    """Accept a lead JSON payload; validate, enqueue enrichment, return 202."""
    lead = normalize_input_data(request.json)
    validation_errors = validate_lead_data(lead)

    if validation_errors:
        return jsonify({"error": "Validation failed", "details": validation_errors}), 400

    worker = Thread(target=run_enrichment_in_background, args=(lead,))
    worker.start()

    return (
        jsonify(
            {
                "message": "Lead received. Analyzing company data and news in the background.",
                "status": "processing",
            }
        ),
        202,
    )


if __name__ == "__main__":
    app.run(debug=True)
