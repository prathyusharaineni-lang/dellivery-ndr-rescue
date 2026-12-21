import os
import json
from datetime import datetime, timedelta, timezone
from tms_client import TMSClient, TMSError

c = TMSClient(os.environ["TMS_KEY"])

# 1. Make a fresh test NDR
resp = c._request("POST", "/v1/sandbox/ndr", json={
    "reason_code": "CUSTOMER_NOT_REACHABLE",
    "language": "en",
    "customer_name": "Test Customer",
})
print("created:", json.dumps(resp, indent=2)[:800])

awb = resp.get("awb") or resp.get("data", {}).get("awb")
if not awb:
    raise SystemExit("Could not find awb in the response above. Send me that output.")
print("AWB:", awb)

# 2. Pick a valid date: tomorrow (IST), skipping Sunday
ist = timezone(timedelta(hours=5, minutes=30))
d = datetime.now(ist).date() + timedelta(days=1)
while d.weekday() == 6:
    d += timedelta(days=1)
date = d.isoformat()
print("using date:", date)

# 3. Reschedule twice with identical values (second must NOT duplicate)
print("first :", c.reattempt(awb, date, "morning", "test"))
print("second:", c.reattempt(awb, date, "morning", "test"))

# 4. Look at the shipment and its timeline
print(json.dumps(c.get_shipment(awb), indent=2)[:1800])

# 5. A bad pincode should give a clear result or error
try:
    print("pincode:", c.check_pincode("000000"))
except TMSError as e:
    print("pincode error (expected):", e)