import os
import sys

import requests
from dotenv import load_dotenv

from tms_client import TMSClient

load_dotenv()
sys.stdout.reconfigure(encoding="utf-8")

KEY = os.environ["TMS_KEY"]
SERVER = "http://127.0.0.1:8000"
tms = TMSClient(KEY)


def run(reason, language, turns):
    ndr = tms._request("POST", "/v1/sandbox/ndr",
                       json={"reason_code": reason, "language": language,
                             "customer_name": "Test Customer"})
    awb = ndr["awb"]
    r = requests.post(SERVER + "/api/eval/conversations",
                      json={"awb": awb, "tms_api_key": KEY}).json()
    cid = r["conversation_id"]
    print(f"\n=== {awb} ({reason}, {language}) ===")
    for m in r["messages"]:
        print("AGENT:", m["text"])
    for t in turns:
        print("YOU:  ", t)
        out = requests.post(f"{SERVER}/api/eval/conversations/{cid}/messages",
                            json={"text": t}).json()
        for m in out["messages"]:
            print("AGENT:", m["text"])
    s = tms.get_shipment(awb)
    print("TMS status:", s["status"], "| next_attempt:", s.get("next_attempt"))
    print("Timeline events stored:",
          len(requests.get(f"{SERVER}/api/timeline/{awb}",
                         auth=("ops", os.environ["OPS_PASSWORD"])).json()["events"]))


run("CUSTOMER_NOT_REACHABLE", "hi", ["Kal subah aa jao", "haan theek hai"])
run("CUSTOMER_NOT_REACHABLE", "ta", ["நாளை காலை", "ஆம்"])