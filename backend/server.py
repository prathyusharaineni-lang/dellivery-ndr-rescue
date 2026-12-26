import hashlib
import os
import secrets
import sqlite3
import threading
import time
import uuid

from dotenv import load_dotenv

load_dotenv()

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

from agent import Conversation
from tms_client import TMSClient, TMSError

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "..", "data", "events.db"))
EVAL_MODE = os.environ.get("EVAL_MODE", "0") == "1"
TMS_KEY = os.environ.get("TMS_KEY", "")
OPS_PASSWORD = os.environ.get("OPS_PASSWORD", "")
POLL = os.environ.get("POLL", "0") == "1"
POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "300"))
POLL_LIMIT = int(os.environ.get("POLL_LIMIT", "10"))
REMIND_SECONDS = int(os.environ.get("REMIND_SECONDS", "1800"))

app = FastAPI(title="Dellivery NDR Rescue")

# ---------------------------------------------------------------- database
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.execute("CREATE TABLE IF NOT EXISTS events ("
              "id INTEGER PRIMARY KEY AUTOINCREMENT, awb TEXT, at TEXT, kind TEXT, detail TEXT)")
_conn.execute("CREATE TABLE IF NOT EXISTS started (awb TEXT PRIMARY KEY)")
_conn.execute("CREATE TABLE IF NOT EXISTS optouts (who TEXT PRIMARY KEY)")
_conn.commit()
_db_lock = threading.Lock()


def db(sql, args=()):
    with _db_lock:
        rows = _conn.execute(sql, args).fetchall()
        _conn.commit()
    return rows


def who(ndr):
    """A hash of the customer's phone, so no number is stored."""
    raw = str(ndr.get("customer", {}).get("phone") or ndr["awb"])
    return hashlib.sha256(raw.encode()).hexdigest()


def save_event(awb, ev):
    db("INSERT INTO events (awb, at, kind, detail) VALUES (?,?,?,?)",
       (awb, ev["at"], ev["kind"], ev["detail"]))


# ---------------------------------------------------------------- conversations (in memory)
CONVS = {}  # conversation_id -> entry


def new_conversation(tms, ndr, source):
    conv = Conversation(tms, ndr, on_event=save_event)
    cid = str(uuid.uuid4())
    entry = {"conv": conv, "lock": threading.Lock(), "source": source,
             "started": time.time(), "resolved": None, "waiting_since": time.time()}
    msgs = conv.start()
    CONVS[cid] = entry
    return cid, msgs


def outcome(conv):
    writes = [e["detail"] for e in conv.events if e["kind"] == "tms_write"]
    if conv.opted_out:
        return "opted_out"
    if any(w.startswith(("reattempt", "prepaid", "address")) for w in writes):
        return "rescued"
    if any(w.startswith("rto") for w in writes):
        return "rto"
    if conv.human:
        return "needs_human"
    if conv.stage == "closed":
        return "closed"
    return "waiting"


def deliver(entry, text):
    """One customer message in, agent replies out."""
    conv = entry["conv"]
    with entry["lock"]:
        msgs = conv.handle(text)
        if conv.opted_out:
            db("INSERT OR IGNORE INTO optouts VALUES (?)", (who(conv.ndr),))
        if not entry["resolved"] and outcome(conv) in ("rescued", "rto", "opted_out"):
            entry["resolved"] = time.time()
        entry["waiting_since"] = time.time()
    return [{"text": m} for m in msgs]


# ---------------------------------------------------------------- orchestrator
_poll_lock = threading.Lock()


def poll_once(limit):
    """Start chats for open NDRs that have not been contacted yet."""
    if not TMS_KEY:
        raise RuntimeError("TMS_KEY is not set")
    count = 0
    with _poll_lock:
        tms = TMSClient(TMS_KEY)
        for ndr in tms.iter_open_ndrs():
            if count >= limit:
                break
            if db("SELECT 1 FROM started WHERE awb=?", (ndr["awb"],)):
                continue
            if db("SELECT 1 FROM optouts WHERE who=?", (who(ndr),)):
                continue
            new_conversation(tms, ndr, "live")
            db("INSERT OR IGNORE INTO started VALUES (?)", (ndr["awb"],))
            count += 1
    return count


def remind_due():
    for entry in list(CONVS.values()):
        if entry["source"] != "live" or time.time() - entry["waiting_since"] < REMIND_SECONDS:
            continue
        with entry["lock"]:
            entry["conv"].remind()  # one reminder, then hand to ops
            entry["waiting_since"] = time.time()


def background():
    next_poll = 0
    while True:
        try:
            if POLL and time.time() >= next_poll:
                next_poll = time.time() + POLL_SECONDS
                poll_once(POLL_LIMIT)
            remind_due()
        except Exception as e:
            print(f"[orchestrator] {str(e)[:200]}")
        time.sleep(5)


threading.Thread(target=background, daemon=True).start()

# ---------------------------------------------------------------- ops console
security = HTTPBasic()


def ops_only(c: HTTPBasicCredentials = Depends(security)):
    if not OPS_PASSWORD:
        raise HTTPException(503, "Set OPS_PASSWORD to use the console")
    if not secrets.compare_digest(c.password.encode(), OPS_PASSWORD.encode()):
        raise HTTPException(401, "wrong password", headers={"WWW-Authenticate": "Basic"})


def get_entry(cid):
    entry = CONVS.get(cid)
    if not entry:
        raise HTTPException(404, "unknown conversation")
    return entry


class StartReq(BaseModel):
    awb: str
    tms_api_key: str


class MsgReq(BaseModel):
    text: str


class PollReq(BaseModel):
    limit: int = 5


@app.get("/health")
def health():
    return {"ok": True, "eval_mode": EVAL_MODE}


@app.get("/", dependencies=[Depends(ops_only)])
def console():
    return FileResponse(os.path.join(STATIC, "console.html"))


@app.get("/api/ops/conversations", dependencies=[Depends(ops_only)])
def ops_list():
    rows = []
    for cid, e in list(CONVS.items()):
        c = e["conv"]
        rows.append({"id": cid, "awb": c.awb, "name": c.first, "reason": c.reason,
                     "language": c.lang, "status": outcome(c), "started": e["started"]})
    live = [e for e in list(CONVS.values())]
    done = [e["resolved"] - e["started"] for e in live if e["resolved"]]
    rescued = sum(r["status"] == "rescued" for r in rows)
    metrics = {"contacted": len(rows), "resolved": len(done),
               "rescued_pct": round(100 * rescued / len(rows), 1) if rows else 0,
               "avg_minutes_to_resolve": round(sum(done) / len(done) / 60, 1) if done else None}
    rows.sort(key=lambda r: r["started"], reverse=True)
    return {"metrics": metrics, "conversations": rows}


@app.get("/api/ops/conversations/{cid}", dependencies=[Depends(ops_only)])
def ops_view(cid: str):
    c = get_entry(cid)["conv"]
    return {"awb": c.awb, "human": c.human, "status": outcome(c),
            "history": [{"from": a, "text": t} for a, t in c.history], "events": c.events}


@app.post("/api/ops/conversations/{cid}/takeover", dependencies=[Depends(ops_only)])
def takeover(cid: str):
    e = get_entry(cid)
    with e["lock"]:
        e["conv"].human = True
        e["conv"].log("handoff", "taken over by ops")
    return {"ok": True}


@app.post("/api/ops/conversations/{cid}/release", dependencies=[Depends(ops_only)])
def release(cid: str):
    e = get_entry(cid)
    with e["lock"]:
        e["conv"].human, e["conv"].unclear = False, 0
        e["conv"].log("handoff", "returned to agent")
    return {"ok": True}


@app.post("/api/ops/conversations/{cid}/reply", dependencies=[Depends(ops_only)])
def ops_reply(cid: str, req: MsgReq):
    e = get_entry(cid)
    with e["lock"]:
        c = e["conv"]
        if not c.human or c.opted_out:
            raise HTTPException(409, "take over first (opted-out customers cannot be messaged)")
        c.history.append(("ops", req.text))
        c.log("ops_message", "sent by ops")
    return {"ok": True}


@app.post("/api/ops/poll", dependencies=[Depends(ops_only)])
def ops_poll(req: PollReq):
    try:
        return {"started": poll_once(max(1, min(req.limit, 50)))}
    except Exception as e:
        raise HTTPException(502, str(e)[:200])


@app.get("/api/timeline/{awb}", dependencies=[Depends(ops_only)])
def timeline(awb: str):
    rows = db("SELECT at, kind, detail FROM events WHERE awb=? ORDER BY id", (awb,))
    return {"awb": awb, "events": [{"at": a, "kind": k, "detail": d} for a, k, d in rows]}


# ---------------------------------------------------------------- customer chat
# The long random conversation id works as the customer's private link.
@app.get("/chat/{cid}")
def chat_page(cid: str):
    get_entry(cid)
    return FileResponse(os.path.join(STATIC, "chat.html"))


@app.get("/api/chat/{cid}")
def chat_history(cid: str):
    c = get_entry(cid)["conv"]
    return {"history": [{"from": a, "text": t} for a, t in c.history]}


@app.post("/api/chat/{cid}")
def chat_send(cid: str, req: MsgReq):
    return {"messages": deliver(get_entry(cid), req.text[:1000])}


# ---------------------------------------------------------------- eval hooks (only when EVAL_MODE=1)
def find_ndr(tms, awb):
    data = tms.get_ndr(awb)
    if isinstance(data, dict) and "data" in data:
        items = data["data"]
    elif isinstance(data, list):
        items = data
    else:
        items = [data]
    for it in items:
        if isinstance(it, dict) and it.get("awb") == awb:
            return it
    return None


if EVAL_MODE:

    @app.post("/api/eval/conversations")
    def eval_start(req: StartReq):
        tms = TMSClient(req.tms_api_key)
        try:
            ndr = find_ndr(tms, req.awb)
        except (TMSError, RuntimeError) as e:
            raise HTTPException(502, str(e)[:200])
        if not ndr:
            raise HTTPException(404, "no NDR found for that AWB")
        cid, msgs = new_conversation(tms, ndr, "eval")
        return {"conversation_id": cid, "messages": [{"text": m} for m in msgs]}

    @app.post("/api/eval/conversations/{cid}/messages")
    def eval_message(cid: str, req: MsgReq):
        return {"messages": deliver(get_entry(cid), req.text)}
