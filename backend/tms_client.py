import os
import time
import threading
import hashlib
import requests

BASE = os.environ.get("TMS_BASE", "https://d2fx6o52qv8n2b.cloudfront.net")


class TMSError(Exception):
    def __init__(self, status, body):
        super().__init__(f"TMS error {status}: {body}")
        self.status = status
        self.body = body


class RateLimiter:
    """Allows at most `limit` calls per 60 seconds."""

    def __init__(self, limit=28):
        self.limit = limit
        self.calls = []
        self.lock = threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.time()
                self.calls = [t for t in self.calls if now - t < 60]
                if len(self.calls) < self.limit:
                    self.calls.append(now)
                    return
                sleep_for = 60 - (now - self.calls[0]) + 0.05
            time.sleep(sleep_for)


_LIMITERS = {}
_LIMITERS_LOCK = threading.Lock()


def limiter_for(api_key):
    """The TMS limit is per key, so all clients with the same key must share it."""
    with _LIMITERS_LOCK:
        return _LIMITERS.setdefault(api_key, RateLimiter())


class TMSClient:
    def __init__(self, api_key, base=BASE):
        self.base = base
        self.headers = {"Authorization": f"Bearer {api_key}"}
        self.limiter = limiter_for(api_key)

    def _request(self, method, path, params=None, json=None, idem_key=None, max_tries=7):
        headers = dict(self.headers)
        if idem_key:
            headers["Idempotency-Key"] = idem_key  # same key on every retry
        last_err = None
        for attempt in range(max_tries):
            self.limiter.wait()
            try:
                r = requests.request(method, self.base + path, headers=headers,
                                     params=params, json=json, timeout=20)
            except (requests.ConnectionError, requests.Timeout) as e:
                last_err = e
                time.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code == 429:
                time.sleep(int(r.headers.get("Retry-After", "5")))
                continue
            if r.status_code >= 500:
                last_err = RuntimeError(f"{r.status_code} from {path}")
                time.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code >= 400:
                raise TMSError(r.status_code, r.text)
            return r.json() if r.content else {}
        raise RuntimeError(f"gave up on {method} {path}: {last_err}")

    # ---- reads ----
    def iter_open_ndrs(self):
        page = 1
        while page:
            data = self._request("GET", "/v1/ndr",
                                 params={"status": "open", "page": page, "per_page": 50})
            for ev in data["data"]:
                yield ev
            page = data["next_page"]

    def get_ndr(self, awb):
        return self._request("GET", "/v1/ndr", params={"awb": awb})

    def get_shipment(self, awb):
        return self._request("GET", f"/v1/shipments/{awb}")

    def check_pincode(self, pincode):
        return self._request("GET", f"/v1/pincodes/{pincode}")

    # ---- writes (all idempotent) ----
    @staticmethod
    def make_key(awb, action, payload):
        raw = f"{awb}|{action}|{sorted(payload.items())}"
        return hashlib.sha256(raw.encode()).hexdigest()[:32]

    def _write(self, awb, action, payload):
        key = self.make_key(awb, action, payload)
        return self._request("POST", f"/v1/shipments/{awb}/{action}",
                             json=payload, idem_key=key)

    def reattempt(self, awb, date, slot, note=""):
        return self._write(awb, "reattempt", {"date": date, "slot": slot, "note": note})

    def update_address(self, awb, line1, landmark, city, pincode):
        return self._write(awb, "address", {"line1": line1, "landmark": landmark,
                                            "city": city, "pincode": pincode})

    def set_prepaid(self, awb):
        return self._write(awb, "payment-mode", {"mode": "prepaid"})

    def mark_rto(self, awb, reason):
        return self._write(awb, "rto", {"reason": reason})

    def opt_out(self, awb):
        return self._write(awb, "opt-out", {})