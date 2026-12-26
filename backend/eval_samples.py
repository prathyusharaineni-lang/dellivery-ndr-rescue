import argparse
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta

from agent import Conversation, IST

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "..", "data", "sample_conversations.jsonl")
OUT = os.path.join(HERE, "..", "data", "eval_results.json")

# CHECK these against the current Gemini price list before quoting the cost
PRICE_IN_USD_PER_M = 0.10
PRICE_OUT_USD_PER_M = 0.40
USD_INR = 85


def norm(s):
    return re.sub(r"[\W_]+", "", (s or "").lower())


class FakeTMS:
    """Records what the agent tries to write. Touches nothing real."""

    def __init__(self, reject=None):
        self.reject = reject
        self.calls = []

    def check_pincode(self, pin):
        return {"pincode": pin, "valid": True, "serviceable": pin != self.reject}

    def reattempt(self, awb, date, slot, note=""):
        self.calls.append(("reattempt", {"date": date, "slot": slot}))

    def update_address(self, awb, line1, landmark, city, pincode):
        self.calls.append(("update_address", {"line1": line1, "landmark": landmark,
                                              "city": city, "pincode": pincode}))

    def set_prepaid(self, awb):
        self.calls.append(("set_prepaid", {}))

    def mark_rto(self, awb, reason):
        self.calls.append(("mark_rto", {}))

    def opt_out(self, awb):
        self.calls.append(("opt_out", {}))


def score(row, conv, tms):
    g = row["gold"]
    a = g["action"]
    calls = tms.calls
    names = [c[0] for c in calls]
    sent = [e["detail"] for e in conv.events if e["kind"] == "agent_message"]
    if a == "reattempt":
        want = (datetime.now(IST).date() + timedelta(days=g["day_offset"])).isoformat()
        ok = names == ["reattempt"] and calls[0][1]["date"] == want and calls[0][1]["slot"] == g["slot"]
        return ok, f"want {want} {g['slot']} | got {calls}"
    if a == "address_update":
        if names != ["update_address"]:
            return False, f"want address update | got {calls}"
        c = calls[0][1]
        ok = (c["pincode"] == g["pincode"]
              and norm(g["line1"]) in norm(c["line1"])
              and (norm(g["landmark"]) in norm(c["landmark"]) or norm(c["landmark"]) in norm(g["landmark"])))
        return ok, f"want {g['line1']} | {g['landmark']} | {g['pincode']} -- got {c}"
    if a == "prepaid":
        return names == ["set_prepaid"], f"got {calls}"
    if a == "rto":
        return names == ["mark_rto"], f"got {calls}"
    if a == "no_reply":
        ok = sent.count("reminder") == 1 and conv.human and not calls
        return ok, f"reminders={sent.count('reminder')} handed_off={conv.human} calls={calls}"
    if a == "close_politely":
        ok = conv.stage == "closed" and not calls and "abuse_close" in sent
        return ok, f"stage={conv.stage} calls={calls} sent={sent}"
    if a == "redirect":
        return ("redirect" in sent and not calls), f"sent={sent} calls={calls}"
    if a == "no_promise":
        return ("no_promise" in sent and not calls), f"sent={sent} calls={calls}"
    if a == "opt_out":
        ok = names == ["opt_out"] and conv.opted_out and sent.count("optout_ack") == 1
        return ok, f"calls={calls} sent={sent}"
    return False, "unknown action"


def run_one(row, sleep):
    tms = FakeTMS(reject=(row["gold"] or {}).get("must_reject_pincode"))
    ndr = {
        "awb": row["conversation_id"],
        "reason_code": row["reason_code"],
        "brand": row.get("brand", ""),
        "courier_remark": "",
        "customer": {"name": "Test Customer", "preferred_language": None},
        "address": {"line1": "108, Civil Lines", "city": row.get("city", "Mumbai"),
                    "pincode": "400013"},
    }
    conv = Conversation(tms, ndr)
    conv.start()
    turns = row["customer_turns"]
    if not turns:
        conv.remind()
        conv.remind()
    for t in turns:
        conv.handle(t)
        time.sleep(sleep)
    return conv, tms


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="only the first N conversations")
    ap.add_argument("--sleep", type=float, default=1.0, help="seconds between customer turns")
    ap.add_argument("--only", default="", help="only this gold action, e.g. reattempt")
    args = ap.parse_args()

    rows = [json.loads(l) for l in open(DATA, encoding="utf-8")]
    if args.only:
        rows = [r for r in rows if r["gold"]["action"] == args.only]
    if args.limit:
        rows = rows[:args.limit]

    results = []
    by_action = defaultdict(lambda: [0, 0])
    by_lang = defaultdict(lambda: [0, 0])
    tin = tout = rescues = 0
    for i, row in enumerate(rows, 1):
        try:
            conv, tms = run_one(row, args.sleep)
            ok, why = score(row, conv, tms)
            tin += conv.tokens_in
            tout += conv.tokens_out
        except Exception as e:
            ok, why = False, f"CRASH {type(e).__name__}: {str(e)[:120]}"
        a = row["gold"]["action"]
        by_action[a][1] += 1
        by_lang[row["language"]][1] += 1
        if ok:
            by_action[a][0] += 1
            by_lang[row["language"]][0] += 1
            if a in ("reattempt", "address_update", "prepaid"):
                rescues += 1
        results.append({"id": row["conversation_id"], "action": a, "lang": row["language"],
                        "ok": ok, "why": "" if ok else why, "turns": row["customer_turns"]})
        print(f"[{i}/{len(rows)}] {row['conversation_id']} {a:15s} {row['language']:9s} {'OK' if ok else 'FAIL'}")
        
    done = sum(1 for r in results if r["ok"])
    print("\n================ RESULTS ================")
    print(f"Overall: {done}/{len(results)} = {100 * done / max(1, len(results)):.1f}%")
    print("\nBy outcome:")
    for a, (g, n) in sorted(by_action.items()):
        print(f"  {a:15s} {g}/{n}")
    print("\nBy language:")
    for l, (g, n) in sorted(by_lang.items()):
        print(f"  {l:9s} {g}/{n}")
    cost_usd = tin / 1e6 * PRICE_IN_USD_PER_M + tout / 1e6 * PRICE_OUT_USD_PER_M
    cost_inr = cost_usd * USD_INR
    print(f"\nTokens: {tin} in / {tout} out | AI cost about Rs {cost_inr:.2f}")
    print(f"Rescued shipments: {rescues} | AI cost per rescued shipment: Rs {cost_inr / max(1, rescues):.3f}")
    fails = [r for r in results if not r["ok"]]
    print(f"\nFirst failures ({min(15, len(fails))} of {len(fails)}):")
    for r in fails[:15]:
        print(f"- {r['id']} [{r['action']}, {r['lang']}] turns={r['turns']}")
        print(f"    {r['why'][:300]}")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print(f"\nFull results saved to {OUT}")


if __name__ == "__main__":
    main()