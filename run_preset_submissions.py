import argparse
import csv
import json
import time
from typing import Any
from urllib import error, request

CSV_FILE = "leads.csv"
POLL_INTERVAL_SECONDS = 1.5
MAX_POLL_SECONDS = 45


PRESET_LEADS = [
    {
        "first_name": "Avery",
        "last_name": "Johnson",
        "email": "avery@northstar-properties.com",
        "company": "Northstar Properties",
        "city": "New York",
        "state": "NY",
        "address": "210 W 55th St",
        "country": "United States",
    },
    {
        "first_name": "Maya",
        "last_name": "Chen",
        "email": "maya@greenline-living.com",
        "company": "Greenline Living",
        "city": "Chicago",
        "state": "IL",
        "address": "1250 N Wells St",
        "country": "United States",
    },
    {
        "first_name": "Diego",
        "last_name": "Ramirez",
        "email": "diego@sunsetresidential.io",
        "company": "Sunset Residential",
        "city": "Austin",
        "state": "TX",
        "address": "500 W 2nd St",
        "country": "United States",
    }
]


def post_lead(base_url: str, lead: dict[str, Any]) -> tuple[int, str]:
    payload = json.dumps(lead).encode("utf-8")
    req = request.Request(
        f"{base_url.rstrip('/')}/submit",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with request.urlopen(req, timeout=45) as response:
            body = response.read().decode("utf-8")
            return response.status, body
    except error.HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        return exc.code, error_body
    except error.URLError as exc:
        return 0, f"Connection error: {exc.reason}"

def validate_submission_response(status: int, body: str) -> tuple[bool, str]:
    if not (200 <= status < 300):
        return False, f"HTTP status was {status}"

    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        return False, "Response body was not valid JSON"

    if status == 202:
        if parsed.get("status") != "processing":
            return False, "Expected status='processing' for async submit flow"
        if not parsed.get("message"):
            return False, "Missing async confirmation message"
        return True, "Accepted for background processing"

    if status == 200:
        # Backward-compatible check in case endpoint returns sync response.
        if "lead_score" not in parsed:
            return False, "Missing lead_score in sync response"
        if "priority" not in parsed:
            return False, "Missing priority in sync response"
        return True, "Received completed lead analysis payload"

    return False, f"Unexpected success status: {status}"

def validate_csv_row(email: str) -> tuple[bool, str]:
    deadline = time.time() + MAX_POLL_SECONDS
    target_email = email.strip().lower()

    while time.time() < deadline:
        try:
            with open(CSV_FILE, newline="", encoding="utf-8") as csv_file:
                rows = list(csv.DictReader(csv_file))
        except FileNotFoundError:
            time.sleep(POLL_INTERVAL_SECONDS)
            continue

        matching_row = None
        for row in reversed(rows):
            if (row.get("email") or "").strip().lower() == target_email:
                matching_row = row
                break

        if matching_row:
            required_fields = ["score", "score_reasoning", "lead_summary", "priority_level"]
            missing = [field for field in required_fields if not (matching_row.get(field) or "").strip()]
            if missing:
                return False, f"CSV row missing fields: {', '.join(missing)}"
            return True, "CSV contains enriched lead output"

        time.sleep(POLL_INTERVAL_SECONDS)

    return False, f"No CSV result found for {target_email} within {MAX_POLL_SECONDS}s"


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Submit preset lead data to the local Flask app."
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:5000",
        help="Flask app URL (default: http://127.0.0.1:5000)",
    )
    args = parser.parse_args()

    print(f"Submitting {len(PRESET_LEADS)} preset leads to {args.base_url}")
    print("-" * 72)

    success_count = 0
    validated_count = 0
    csv_validated_count = 0
    
    for idx, lead in enumerate(PRESET_LEADS, start=1):
        status, body = post_lead(args.base_url, lead)
        ok = 200 <= status < 300
        valid, validation_message = validate_submission_response(status, body)
        
        # Wait for the background thread in app.py to finish processing
        csv_valid, csv_validation_message = validate_csv_row(lead["email"])

        if ok:
            success_count += 1
        if valid:
            validated_count += 1
        if csv_valid:
            csv_validated_count += 1

        print(f"[{idx}] {lead['first_name']} {lead['last_name']} ({lead['email']})")
        print(f"    status: {status}")
        print(f"    response_check: {'PASS' if valid else 'FAIL'} - {validation_message}")
        print(f"    enrichment_check: {'PASS' if csv_valid else 'FAIL'} - {csv_validation_message}")
        print("-" * 72)

        # We sleep for 30 seconds after every lead except the last one
        if idx < len(PRESET_LEADS):
            print(f"Waiting 30 seconds before next submission to respect free-tier API limits...")
            time.sleep(30)

    print(f"Completed. {success_count}/{len(PRESET_LEADS)} requests succeeded.")
    print(f"Validated payloads: {validated_count}/{len(PRESET_LEADS)}.")
    print(f"Validated CSV enrichments: {csv_validated_count}/{len(PRESET_LEADS)}.")


if __name__ == "__main__":
    main()
