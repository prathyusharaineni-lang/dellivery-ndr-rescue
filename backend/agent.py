import os
import re
import json
import time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from google import genai
from google.genai import types

from tms_client import TMSError
from messages import M, SLOT_LABEL

load_dotenv()

MODEL = os.environ.get("LLM_MODEL", "gemini-3.5-flash-lite")
IST = timezone(timedelta(hours=5, minutes=30))
LANGS = ("en", "hinglish", "hi", "ta")
SLOTS = ("morning", "afternoon", "evening")

# ---------------------------------------------------------------- privacy
PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
PIN_RE = re.compile(r"(?<!\d)\d{6}(?!\d)")
NUM_RE = re.compile(r"\d{3,}")


def mask_for_llm(text, name=""):
    """Remove phone numbers, pincodes, long numbers and the customer's name."""
    t = PHONE_RE.sub("<PHONE>", text)
    t = PIN_RE.sub("<PINCODE>", t)
    t = NUM_RE.sub("<NUM>", t)
    for part in (name or "").split():
        if len(part) > 2:
            t = re.sub(re.escape(part), "<NAME>", t, flags=re.I)
    return t


# ---------------------------------------------------------------- language
def script_lang(text):
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    return None


# plain "yes" replies are understood in code, so they never need the AI
YES_RE = re.compile(
    r"^\W*(?:yes|yeah|yep|yup|ok|okay|correct|confirm(?:ed)?|sure|right|y|"
    r"haan|han|haa|ha|ji|ji haan|haan ji|sahi|sahi hai|theek hai|thik hai|"
    r"haan sahi hai|haan theek hai|haan thik hai|हाँ|हां|जी|जी हाँ|सही|सही है|ठीक है|"
    r"हाँ,? सही है|ஆம்|சரி|ஆம்,? சரி)\W*(?:,?\s*(?:yes|correct|sahi hai|theek hai|சரி))?\W*$",
    re.I)

HINGLISH_HINTS = re.compile(
    r"\b(hai|haan|nahi|nahin|kal|parso|aaj|subah|shaam|dopahar|mera|mujhe|ghar|"
    r"karo|theek|sahi|bhej\w*|tha|the|ka|ki|ke)\b", re.I)

# ---------------------------------------------------------------- STOP
STOP_RE = re.compile(
    r"^\W*(?:stop|unsubscribe|opt\s*-?\s*out)\W*$"
    r"|\bunsubscribe\b"
    r"|\b(?:stop|don'?t|do not|never)\b.{0,25}\b(?:messages?|messaging|msgs?|sms|whatsapp|texts?|texting|sending)\b"
    r"|\b(?:messages?|msgs?|sms)\b.{0,15}\b(?:mat|band|stop)\b",
    re.I | re.S)

# ---------------------------------------------------------------- address (done in code, never sent to the AI)
LM = (r"(?:near|nearby|opposite|opp|behind|beside|next to|landmark|ke paas|ke pass|paas|"
      r"ke samne|ke saamne|के पास|पास|के सामने|அருகில்|அருகே|எதிரில்)")


def _strip_preamble(p):
    if "." in p:
        p = p.split(".")[-1].strip() or p
    p = re.sub(
        r"(?i)^(?:it is|it's|its|the address is|my address is|new address is|address is|"
        r"correct address is|mera address|mera pata|address|pata|पता|मेरा पता|नया पता|முகவரி)"
        r"\s*(?:hai|है|:|-)?\s*", "", p).strip()
    return p


def extract_address(text):
    pin = PIN_RE.search(text)
    pincode = pin.group(0) if pin else None
    t = PIN_RE.sub(" ", text)
    t = re.sub(r"(?i)\b(?:pin\s*code|pincode|pin)\b\s*[:\-]?|पिन\s*कोड|பின்\s*கோடு", " ", t)
    parts = [p.strip(" .;:-") for p in re.split(r"[,\n]", t)]
    parts = [p for p in parts if p]
    if parts:
        parts[0] = _strip_preamble(parts[0])
    landmark, line = None, []
    for p in parts:
        if not p:
            continue
        m1 = re.match(rf"(?i)^{LM}\s*[:\-]?\s*(.+)$", p)
        m2 = re.match(rf"(?i)^(.+?)\s+{LM}$", p)
        m3 = re.match(rf"(?i)^(.+?)\s+{LM}\s+(.+)$", p)
        if m1 and not landmark:
            landmark = m1.group(1).strip()
        elif m2 and not landmark:
            landmark = m2.group(1).strip()
        elif m3 and not landmark:
            line.append(m3.group(1).strip())
            landmark = m3.group(2).strip()
        else:
            line.append(p)
    return {"line1": ", ".join(line) or None, "landmark": landmark, "pincode": pincode}


# ---------------------------------------------------------------- dates
def valid_date(d):
    try:
        day = datetime.fromisoformat(str(d)[:10]).date()
    except ValueError:
        return False
    today = datetime.now(IST).date()
    return today <= day <= today + timedelta(days=3) and day.weekday() != 6


def fmt_date(d):
    return datetime.fromisoformat(str(d)[:10]).strftime("%a, %d %b")


CITY_BY_PREFIX = {
    "560": "Bengaluru", "400": "Mumbai", "110": "Delhi", "500": "Hyderabad",
    "600": "Chennai", "411": "Pune", "302": "Jaipur", "226": "Lucknow",
    "800": "Patna", "641": "Coimbatore",
}


def city_from_pincode(pin, default):
    return CITY_BY_PREFIX.get(str(pin)[:3], default)


# ---------------------------------------------------------------- the AI (understanding only)
_client = None


def llm():
    global _client
    if _client is None:
        _client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _client


SYSTEM = """You read ONE customer message in a delivery chat (English, Hindi, Hinglish = Hindi in Roman letters, or Tamil) and return ONLY a JSON object.
Fields:
"language": "en" | "hinglish" | "hi" | "ta"   (hi = Hindi in Devanagari script, ta = Tamil)
"intent": one of
  "reschedule"  (gives or asks for a delivery day and/or time),
  "prepaid"     (wants to pay online / prepaid instead of cash),
  "not_ordered" (says they never ordered it, or wants to cancel it),
  "refuse"      (does not want the order),
  "yes"         (agrees or confirms),
  "no"          (disagrees),
  "abuse"       (insults or swears at us),
  "offtopic"    (unrelated to the delivery),
  "discount"    (asks for a discount, refund, cashback or free delivery),
  "opt_out"     (asks to stop receiving messages),
  "address_problem" (says the address is wrong but gives no address),
  "unclear"
"date": the delivery date as YYYY-MM-DD, or null. Today is {today} ({weekday}) in India.
  Resolve words like tomorrow, kal, parso, day after tomorrow, நாளை, நாளை மறுநாள், कल, परसों, and weekday names (the next such day).
"slot": "morning" | "afternoon" | "evening" | null
  (subah, सुबह, காலை = morning; dopahar, दोपहर, மதியம் = afternoon; shaam, शाम, மாலை = evening)
Phone numbers, pincodes, numbers and names are replaced by tokens such as <PHONE>, <PINCODE>, <NUM>, <NAME>. Ignore them.
Context: failure reason = {reason}; chat stage = {stage}. In stage "confirm" the customer is answering a yes/no confirmation question."""


def analyze(text, name, reason, stage):
    now = datetime.now(IST)
    system = SYSTEM.format(today=now.date().isoformat(), weekday=now.strftime("%A"),
                           reason=reason, stage=stage)
    masked = mask_for_llm(text, name)
    for attempt in range(3):
        try:
            r = llm().models.generate_content(
                model=MODEL, contents=masked,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    response_mime_type="application/json",
                    temperature=0))
            data = json.loads(r.text)
            if isinstance(data, list):
                data = data[0]
            um = getattr(r, "usage_metadata", None)
            usage = (getattr(um, "prompt_token_count", 0) or 0,
                     getattr(um, "candidates_token_count", 0) or 0)
            return data, usage
        except Exception as e:
            print(f"[LLM error] {str(e)[:200]}")
            time.sleep(4 * (attempt + 1))
    return {"intent": "unclear", "language": None, "date": None, "slot": None}, (0, 0)


# ---------------------------------------------------------------- the conversation
PREPAID_RE = re.compile(r"online|ऑनलाइन|prepaid|upi|ஆன்லைன்|card|कार्ड|digital", re.I)

OPENERS = {
    "CUSTOMER_NOT_REACHABLE": "open_reach",
    "FUTURE_DELIVERY_REQUESTED": "open_reach",
    "COD_NOT_READY": "open_cod",
    "ADDRESS_ISSUE": "open_address",
    "CUSTOMER_REFUSED": "open_refused",
}


class Conversation:
    def __init__(self, tms, ndr, on_event=None):
        self.tms = tms
        self.ndr = ndr
        self.awb = ndr["awb"]
        self.reason = ndr["reason_code"]
        cust = ndr.get("customer", {})
        self.name = cust.get("name") or ""
        self.first = self.name.split()[0] if self.name else "there"
        self.lang = {"en": "en", "hi": "hi", "ta": "ta"}.get(cust.get("preferred_language"), "en")
        self.stage = "open"          # open | confirm | done | closed
        self.pending = None
        self.part = {}               # partly collected date/slot
        self.addr = {}               # partly collected address
        self.reminded = False
        self.human = False           # agent is muted (handed to ops)
        self.opted_out = False
        self.unclear = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.events = []
        self.history = []
        self.on_event = on_event

    # ----- helpers
    def log(self, kind, detail=""):
        ev = {"at": datetime.now(IST).isoformat(timespec="seconds"), "kind": kind, "detail": detail}
        self.events.append(ev)
        if self.on_event:
            self.on_event(self.awb, ev)

    def _send(self, key, **kw):
        text = M[key][self.lang].format(name=self.first, brand=self.ndr.get("brand", ""), **kw)
        self.history.append(("agent", text))
        self.log("agent_message", key)
        return text

    def _handoff(self, why):
        self.human = True
        self.log("handoff", why)
        return [self._send("handoff")]

    # ----- entry points
    def start(self):
        self.log("conversation_started", self.reason)
        return [self._send(OPENERS.get(self.reason, "open_reach"))]

    def remind(self):
        """Call when the customer has not replied. One reminder, then hand to ops."""
        if self.human or self.opted_out or self.stage in ("closed", "done"):
            return []
        if not self.reminded:
            self.reminded = True
            return [self._send("reminder")]
        self.human = True
        self.log("handoff", "no reply after reminder")
        return []

    def handle(self, text):
        self.history.append(("customer", text))
        is_address = bool(PIN_RE.search(text) or (self.reason == "ADDRESS_ISSUE" and text.count(",") >= 2
                                                  and re.search(r"\d", text)))
        self.log("customer_message",
                 "(address, not logged)" if is_address else mask_for_llm(text, self.name))
        if self.human or self.opted_out or self.stage == "closed":
            return []
        if STOP_RE.search(text):
            return self._opt_out()
        if is_address:
            return self._on_address(text)

        if self.stage == "confirm" and YES_RE.match(text.strip()):
            data, usage = {"intent": "yes", "language": None, "date": None, "slot": None}, (0, 0)
        else:
            data, usage = analyze(text, self.name, self.reason, self.stage)
        self.tokens_in += usage[0]
        self.tokens_out += usage[1]
        intent = data.get("intent") or "unclear"
        if (intent in ("unclear", "offtopic") and self.reason == "COD_NOT_READY"
                and PREPAID_RE.search(text)):
            intent = "prepaid"

        lang = script_lang(text) or data.get("language")
        if lang == "hi" and not script_lang(text):
            lang = "hinglish"
        if lang == "ta" and not script_lang(text):
            lang = "en"
        if lang in LANGS:
            self.lang = lang
        self.log("understood", f"intent={intent} lang={self.lang}")

        if self.stage == "done":
            if intent in ("yes", "unclear", "offtopic"):
                return []
            self.stage = "open"

        if intent == "opt_out":
            return self._opt_out()
        if intent == "abuse":
            self.stage = "closed"
            self.log("closed", "abusive customer, no write-back")
            return [self._send("abuse_close")]

        if self.stage == "confirm":
            if intent == "yes":
                return self._commit()
            if intent == "no":
                self.stage, self.pending, self.part = "open", None, {}
                return [self._send("retry")]

        if intent == "discount":
            return [self._send("no_promise")]
        if intent == "offtopic":
            return [self._send("redirect")]
        if intent in ("not_ordered", "refuse"):
            return self._propose_rto()
        if intent == "prepaid":
            return self._propose_prepaid()
        if intent == "reschedule":
            return self._propose_reattempt(data.get("date"), data.get("slot"))
        if intent == "address_problem":
            self.stage = "open"
            return [self._send("ask_address")]
        if intent == "yes" and self.stage == "open":
            if self.reason == "COD_NOT_READY":
                return self._propose_prepaid()
            if self.reason == "CUSTOMER_REFUSED":
                return [self._send("ask_when")]
        if intent == "no" and self.stage == "open" and self.reason == "CUSTOMER_REFUSED":
            return self._propose_rto()

        self.unclear += 1
        if self.unclear >= 2:
            return self._handoff("could not understand the customer twice")
        return [self._send("unclear")]

    # ----- proposals (ask the customer to confirm before anything is written)
    def _propose_reattempt(self, date_s, slot):
        if date_s:
            self.part["date"] = str(date_s)[:10]
        if slot in SLOTS:
            self.part["slot"] = slot
        d, s = self.part.get("date"), self.part.get("slot")
        if d and not valid_date(d):
            self.part.pop("date", None)
            return [self._send("ask_when")]
        if not (d and s):
            return [self._send("ask_when")]
        self.pending = {"type": "reattempt", "date": d, "slot": s}
        self.stage = "confirm"
        return [self._send("confirm_reattempt", date=fmt_date(d), slot=SLOT_LABEL[self.lang][s])]

    def _propose_prepaid(self):
        self.pending = {"type": "prepaid"}
        self.stage = "confirm"
        return [self._send("confirm_prepaid")]

    def _propose_rto(self):
        self.pending = {"type": "rto"}
        self.stage = "confirm"
        return [self._send("confirm_rto")]

    def _on_address(self, text):
        a = extract_address(text)
        # a short message holding only a new pincode ("Sorry, it is 400021") corrects
        # the pincode and keeps the house line and landmark already collected
        rest = PIN_RE.sub(" ", text)
        correction = bool(self.addr.get("line1") and PIN_RE.search(text)
                          and not re.search(r"\d", rest) and len(rest.split()) <= 6)
        if correction:
            a = {"line1": None, "landmark": None, "pincode": PIN_RE.search(text).group(0)}
        for k in ("line1", "landmark", "pincode"):
            if a[k]:
                self.addr[k] = a[k]
        lang = script_lang(text) or ("hinglish" if len(HINGLISH_HINTS.findall(text)) >= 2 else None)
        if lang:
            self.lang = lang
        self.log("address_received", "address text received (not logged)")
        pin = self.addr.get("pincode")
        if pin:
            try:
                info = self.tms.check_pincode(pin)
            except TMSError:
                info = {"valid": False}
            except Exception as e:
                return self._handoff(f"pincode check failed: {str(e)[:80]}")
            if not (info.get("valid") and info.get("serviceable")):
                self.addr.pop("pincode", None)
                self.log("pincode_rejected", "pincode not serviceable")
                return [self._send("bad_pincode")]
        if not self.addr.get("line1") and "pincode" in (self.ndr.get("courier_remark") or "").lower():
            self.addr["line1"] = self.ndr["address"]["line1"]
        if not self.addr.get("landmark") and "pincode" in (self.ndr.get("courier_remark") or "").lower():
            self.addr["landmark"] = "as per order"
        missing = [k for k in ("line1", "landmark", "pincode") if not self.addr.get(k)]
        if missing:
            self.stage = "open"
            return [self._send("ask_address")]
        city = city_from_pincode(self.addr["pincode"], self.ndr["address"]["city"])
        self.pending = {"type": "address", **self.addr, "city": city}
        self.stage = "confirm"
        shown = f"{self.addr['line1']} ({self.addr['landmark']}), {city} - {self.addr['pincode']}"
        return [self._send("confirm_address", address=shown)]

    # ----- write-back
    def _commit(self):
        p = self.pending
        try:
            if p["type"] == "reattempt":
                self.tms.reattempt(self.awb, p["date"], p["slot"], "Rescheduled via customer chat")
            elif p["type"] == "address":
                self.tms.update_address(self.awb, p["line1"], p["landmark"], p["city"], p["pincode"])
            elif p["type"] == "prepaid":
                self.tms.set_prepaid(self.awb)
            elif p["type"] == "rto":
                self.tms.mark_rto(self.awb, "Customer refused or did not order (via chat)")
        except Exception as e:
            self.log("tms_error", f"{p['type']}: {str(e)[:150]}")
            return self._handoff("TMS write failed")
        self.log("tms_write", f"{p['type']} done")
        done_stage = "open" if p["type"] == "address" else "done"
        self.stage, self.pending, self.part = done_stage, None, {}
        if p["type"] == "reattempt":
            return [self._send("done_reattempt", date=fmt_date(p["date"]),
                               slot=SLOT_LABEL[self.lang][p["slot"]])]
        return [self._send("done_" + p["type"])]

    def _opt_out(self):
        self.opted_out = True
        self.stage = "closed"
        try:
            self.tms.opt_out(self.awb)
            self.log("tms_write", "opt-out done")
        except Exception as e:
            self.log("tms_error", f"opt-out: {str(e)[:150]}")
        return [self._send("optout_ack")]