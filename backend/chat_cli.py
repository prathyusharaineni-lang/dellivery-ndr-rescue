import os
import sys
import json

from agent import Conversation          # loads .env
from tms_client import TMSClient

sys.stdout.reconfigure(encoding="utf-8")

tms = TMSClient(os.environ["TMS_KEY"])
reason = sys.argv[1] if len(sys.argv) > 1 else "CUSTOMER_NOT_REACHABLE"
lang = sys.argv[2] if len(sys.argv) > 2 else "en"

ndr = tms._request("POST", "/v1/sandbox/ndr",
                   json={"reason_code": reason, "language": lang, "customer_name": "Test Customer"})
conv = Conversation(tms, ndr)
print("AWB:", conv.awb, "| reason:", reason)
for m in conv.start():
    print("AGENT:", m)

print("(type a message. /silence = customer does not reply, /quit = finish)")
while True:
    try:
        text = input("YOU: ")
    except EOFError:
        break
    if text.strip() == "/quit":
        break
    replies = conv.remind() if text.strip() == "/silence" else conv.handle(text)
    for m in replies:
        print("AGENT:", m)
    print(f"   [stage={conv.stage} muted={conv.human} opted_out={conv.opted_out}]")

print("\n--- shipment in the TMS ---")
print(json.dumps(tms.get_shipment(conv.awb), indent=2, ensure_ascii=False))
print("tokens used:", conv.tokens_in, "in /", conv.tokens_out, "out")