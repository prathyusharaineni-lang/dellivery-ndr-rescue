import os
import time
import json
import requests

BASE = "https://d2fx6o52qv8n2b.cloudfront.net"
KEY = os.environ["TMS_KEY"]
HEADERS = {"Authorization": f"Bearer {KEY}"}


def get(path, params=None):
    """GET with retries: waits on 429, backs off on 5xx."""
    for attempt in range(6):
        r = requests.get(BASE + path, headers=HEADERS, params=params, timeout=20)
        if r.status_code == 429:
            wait = int(r.headers.get("Retry-After", "5"))
            print(f"429, waiting {wait}s")
            time.sleep(wait)
            continue
        if r.status_code >= 500:
            wait = 2 ** attempt
            print(f"{r.status_code}, retrying in {wait}s")
            time.sleep(wait)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("too many retries")


def fetch_all_open():
    events, page = [], 1
    while page:
        data = get("/v1/ndr", {"status": "open", "page": page, "per_page": 50})
        events.extend(data["data"])
        print(f"page {page}: total so far {len(events)}")
        page = data["next_page"]
        time.sleep(2.1)  # stay under 30 requests per minute
    return events


if __name__ == "__main__":
    events = fetch_all_open()
    os.makedirs("data", exist_ok=True)
    with open("data/ndr_all.json", "w", encoding="utf-8") as f:
        json.dump(events, f)

    from collections import Counter
    print("\nBy reason:", Counter(e["reason_code"] for e in events))
    print("By language:", Counter(e["customer"]["preferred_language"] for e in events))