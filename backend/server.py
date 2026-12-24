import os
import sqlite3
import threading
import uuid

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from agent import Conversation
from tms_client import TMSClient, TMSError

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "..", "data", "events.db"))
EVAL_MODE = os.environ.get("EVAL_MODE", "0") == "1"

app = FastAPI(title="Dellivery NDR Rescue")

# ---------------------------------------------------------------- timeline database
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.execute(
    "CREATE TABLE IF NOT EXISTS events ("
    "id INTEGER PRIMARY KEY AUTOINCREMENT, awb TEXT, at TEXT, kind TEXT, detail TEXT)")
_conn.commit()
_db_lock = threading.Lock()


def save_event(awb, ev):
    with _db_lock:
        _conn.execute("INSERT INTO events (awb, at, kind, detail) VALUES (?,?,?,?)",
                      (awb, ev["at"], ev["kind"], ev["detail"]))
        _conn.commit()


# ---------------------------------------------------------------- conversations in memory
CONVS = {}  # conversation_id -> {"conv": Conversation, "lock": Lock}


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


class StartReq(BaseModel):
    awb: str
    tms_api_key: str


class MsgReq(BaseModel):
    text: str


@app.get("/health")
def health():
    return {"ok": True, "eval_mode": EVAL_MODE}


@app.get("/api/timeline/{awb}")
def timeline(awb: str):
    with _db_lock:
        rows = _conn.execute(
            "SELECT at, kind, detail FROM events WHERE awb=? ORDER BY id", (awb,)).fetchall()
    return {"awb": awb, "events": [{"at": a, "kind": k, "detail": d} for a, k, d in rows]}


# ---------------------------------------------------------------- eval hooks (only when EVAL_MODE=1)
if EVAL_MODE:

    @app.post("/api/eval/conversations")
    def eval_start(req: StartReq):
        tms = TMSClient(req.tms_api_key)
        try:
            ndr = find_ndr(tms, req.awb)
        except TMSError as e:
            raise HTTPException(status_code=502, detail=str(e))
        if not ndr:
            raise HTTPException(status_code=404, detail="no NDR found for that AWB")
        conv = Conversation(tms, ndr, on_event=save_event)
        cid = str(uuid.uuid4())
        CONVS[cid] = {"conv": conv, "lock": threading.Lock()}
        msgs = conv.start()
        return {"conversation_id": cid, "messages": [{"text": m} for m in msgs]}

    @app.post("/api/eval/conversations/{cid}/messages")
    def eval_message(cid: str, req: MsgReq):
        entry = CONVS.get(cid)
        if not entry:
            raise HTTPException(status_code=404, detail="unknown conversation")
        with entry["lock"]:
            msgs = entry["conv"].handle(req.text)
        return {"messages": [{"text": m} for m in msgs]}