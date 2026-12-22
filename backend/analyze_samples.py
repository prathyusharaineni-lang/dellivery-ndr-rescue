import json
from collections import Counter

rows = [json.loads(l) for l in open("data/sample_conversations.jsonl", encoding="utf-8")]
print("total:", len(rows))
print("actions:", Counter(r["gold"]["action"] for r in rows))
print("languages:", Counter(r["language"] for r in rows))
print("reasons:", Counter(r["reason_code"] for r in rows))
seen = set()
for r in rows:
    a = r["gold"]["action"]
    if a not in seen:
        seen.add(a)
        print("\n--", a, "--")
        print(json.dumps(r, ensure_ascii=False)[:700])