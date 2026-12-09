"""Hotel API explorer: call every endpoint, record raw responses, summarise their shape.

Standard library only (no installs). Reads HOTEL_KEY / HOTEL_BASE_URL from ../.env or the environment.

Usage (start a practice day on the interview page first):
  python tools/probe.py snapshot            # GET status, rooms, bookings, all events once
  python tools/probe.py watch [--minutes N] # follow the day live: print every event, re-snapshot rooms/bookings
  python tools/probe.py writes              # harmless POST probes with bogus ids, to see validation errors
  python tools/probe.py call GET rooms      # one manual call (also: call POST clean '{"room":"101"}')
                                            # (no leading slash: Git Bash rewrites /rooms into a Windows path)

Everything is written to observations/<timestamp>/ :
  requests.jsonl   every request + response + latency
  <name>.json      the latest raw body of each GET
  shapes.json      field names and value types seen per object kind
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


load_env()
BASE = os.environ.get("HOTEL_BASE_URL", "https://ai-interview.azzurrohotels.com:3007/api/hotel/v1").rstrip("/")
KEY = os.environ.get("HOTEL_KEY", "")
OUT = ROOT / "observations" / datetime.now().strftime("%Y%m%d-%H%M%S")


def ssl_context() -> ssl.SSLContext:
    """The Windows cert store on this machine holds an expired root that breaks the
    Let's Encrypt chain ("certificate has expired"). Prefer certifi, then Git's bundle."""
    for cafile in (os.environ.get("HOTEL_CA_FILE"), _certifi(), r"C:\Program Files\Git\mingw64\ssl\certs\ca-bundle.crt"):
        if cafile and Path(cafile).exists():
            return ssl.create_default_context(cafile=cafile)
    return ssl.create_default_context()


def _certifi():
    try:
        import certifi
        return certifi.where()
    except ImportError:
        return None


SSL_CTX = ssl_context()


class Client:
    """Rate-limited (<= 4 req/s, the limit is 5), retrying, logging HTTP client."""

    def __init__(self, min_gap: float = 0.25, retries: int = 3, timeout: float = 15):
        self.min_gap, self.retries, self.timeout = min_gap, retries, timeout
        self._last = 0.0
        OUT.mkdir(parents=True, exist_ok=True)
        self.log = (OUT / "requests.jsonl").open("a", encoding="utf-8")

    def request(self, method: str, path: str, body: dict | None = None, retry: bool = True):
        url = BASE + (path if path.startswith("/") else "/" + path)
        data = json.dumps(body).encode() if body is not None else None
        attempts = self.retries if retry else 1
        for attempt in range(1, attempts + 1):
            wait = self.min_gap - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            req = urllib.request.Request(url, data=data, method=method, headers={
                "Authorization": f"Bearer {KEY}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            })
            t0 = time.monotonic()
            status, text, err = None, "", None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout, context=SSL_CTX) as r:
                    status, text = r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                status, text = e.code, e.read().decode("utf-8", "replace")
            except Exception as e:  # timeout, reset, DNS ...
                err = f"{type(e).__name__}: {e}"
            ms = round((time.monotonic() - t0) * 1000)
            try:
                parsed = json.loads(text) if text else None
            except json.JSONDecodeError:
                parsed = text
            self.log.write(json.dumps({
                "at": datetime.now().isoformat(timespec="milliseconds"), "attempt": attempt,
                "method": method, "path": path, "body": body, "status": status,
                "ms": ms, "error": err, "response": parsed,
            }) + "\n")
            self.log.flush()
            transient = err is not None or status in (429, 500, 502, 503, 504)
            if not transient or attempt == attempts:
                return status, parsed, ms, err
            # NOTE: retrying a POST is only safe for idempotent actions; /reply is once-only.
            time.sleep(min(4.0, 0.5 * 2 ** (attempt - 1)))
        return None, None, 0, "unreachable"


# ---------- shape inference ----------
SHAPES: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))


def record_shape(kind: str, obj) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            SHAPES[kind][k][type(v).__name__] += 1
            if isinstance(v, dict):
                record_shape(f"{kind}.{k}", v)
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                for x in v:
                    record_shape(f"{kind}.{k}[]", x)


def save_shapes() -> None:
    out = {kind: {k: dict(c) for k, c in fields.items()} for kind, fields in SHAPES.items()}
    (OUT / "shapes.json").write_text(json.dumps(out, indent=2), encoding="utf-8")


def save(name: str, body) -> None:
    (OUT / f"{name}.json").write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")


def items(body, *keys):
    """Return the list inside a response, whatever key the API uses."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        for k in keys:
            if isinstance(body.get(k), list):
                return body[k]
        lists = [v for v in body.values() if isinstance(v, list)]
        if len(lists) == 1:
            return lists[0]
    return []


# ---------- commands ----------
def get(c: Client, path: str, name: str):
    status, body, ms, err = c.request("GET", path)
    print(f"GET {path:<22} -> {status} in {ms} ms {err or ''}")
    if status == 409:
        print("   ", body)
        sys.exit("No hotel day is running. Start a practice day on the interview page, then re-run.")
    save(name, body)
    record_shape(name, body)
    return body


def fetch_all_events(c: Client, after=0, quiet=False):
    events = []
    while True:
        status, body, ms, err = c.request("GET", f"/events?after={after}")
        if status != 200:
            print(f"GET /events?after={after} -> {status} {err or body}")
            return events, after
        batch = items(body, "events")
        record_shape("events_page", body)
        for e in batch:
            record_shape("event", e)
            record_shape(f"event:{e.get('type')}", e.get("data"))
        events.extend(batch)
        nxt = body.get("next") if isinstance(body, dict) else None
        if not quiet:
            print(f"GET /events?after={after:<6} -> {len(batch)} events, next={nxt}, hotel_time={body.get('hotel_time')}")
        if not batch or nxt is None or nxt == after:
            return events, (nxt if nxt is not None else after)
        after = nxt
        if len(batch) < 50:
            return events, after


def summarise(rooms, bookings, events) -> None:
    print("\n--- rooms ---")
    for r in items(rooms, "rooms"):
        print("  ", {k: r.get(k) for k in ("room", "floor", "type", "occupied_by", "clean", "cleaner_inside")},
              "" if set(r) <= {"room", "floor", "type", "occupied_by", "clean", "cleaner_inside"} else f"extra={sorted(set(r) - {'room','floor','type','occupied_by','clean','cleaner_inside'})}")
    bl = items(bookings, "bookings")
    print(f"\n--- bookings: {len(bl)} ---")
    print("   status:", dict(Counter(b.get("status") for b in bl)))
    print("   room_type:", dict(Counter(b.get("room_type") for b in bl)))
    print("   step_free:", sum(1 for b in bl if b.get("step_free")), " with children:", sum(1 for b in bl if b.get("children")))
    for b in bl:
        if b.get("comment"):
            print(f"   comment [{b.get('booking_id')}] ({b.get('room_type')}): {b['comment']}")
    print(f"\n--- events: {len(events)} ---")
    print("   types:", dict(Counter(e.get("type") for e in events)))
    for e in events:
        if e.get("type") in ("message.received", "notice", "booking.changed"):
            print(f"   {e.get('occurred_at')} {e.get('type')}: {json.dumps(e.get('data'), ensure_ascii=False)}")


def cmd_snapshot(c: Client) -> None:
    status = get(c, "/status", "status")
    print("   ", status)
    rooms = get(c, "/rooms", "rooms")
    bookings = get(c, "/bookings", "bookings")
    events, nxt = fetch_all_events(c)
    save("events", events)
    summarise(rooms, bookings, events)
    save_shapes()
    print(f"\nSaved to {OUT}")


def cmd_watch(c: Client, minutes: float) -> None:
    """Follow the day: new events every ~1.5 s, rooms every 20 s, bookings every 60 s (to see when the report refreshes)."""
    get(c, "/status", "status")
    all_events, after = fetch_all_events(c, quiet=True)
    for e in all_events:
        print_event(e)
    end = time.monotonic() + minutes * 60
    last_rooms = last_bookings = last_status = 0.0
    prev_bookings_sig = None
    n = 0
    while time.monotonic() < end:
        now = time.monotonic()
        new, after = fetch_all_events(c, after, quiet=True)
        for e in new:
            print_event(e)
        all_events.extend(new)
        if now - last_rooms > 20:
            rooms = get_quiet(c, "/rooms")
            if rooms is not None:
                n += 1
                save(f"rooms_{n:03d}", rooms)
            last_rooms = now
        if now - last_bookings > 60:
            b = get_quiet(c, "/bookings")
            if b is not None:
                sig = json.dumps(items(b, "bookings"), sort_keys=True)
                changed = sig != prev_bookings_sig
                prev_bookings_sig = sig
                print(f"   [bookings report @ {b.get('hotel_time') if isinstance(b, dict) else '?'}] {'CHANGED' if changed else 'unchanged'}")
                save(f"bookings_{n:03d}", b)
            last_bookings = now
        if now - last_status > 30:
            s = get_quiet(c, "/status")
            last_status = now
            print(f"   [status] {s}")
            if isinstance(s, dict) and (s.get("finished") or s.get("status") in ("finished", "ended", "over")):
                break
        time.sleep(1.5)
    save("events", all_events)
    save_shapes()
    print(f"\n{len(all_events)} events. Saved to {OUT}")


def get_quiet(c: Client, path: str):
    status, body, _, err = c.request("GET", path)
    if status != 200:
        print(f"   GET {path} -> {status} {err or body}")
        return None
    record_shape(path.strip("/"), body)
    return body


def print_event(e) -> None:
    record_shape("event", e)
    record_shape(f"event:{e.get('type')}", e.get("data"))
    print(f"#{e.get('event_id')} {e.get('occurred_at')} {e.get('type'):<18} {json.dumps(e.get('data'), ensure_ascii=False)}")


def cmd_writes(c: Client) -> None:
    """Only bogus ids / missing fields: learn the error format without changing the hotel."""
    probes = [
        ("/assign", {}),
        ("/assign", {"booking_id": "does-not-exist", "room": "101"}),
        ("/assign", {"booking_id": "does-not-exist", "room": "999"}),
        ("/clean", {}),
        ("/clean", {"room": "999"}),
        ("/repair", {"room": "999"}),
        ("/reply", {}),
        ("/reply", {"message_id": "does-not-exist", "text": "probe", "topics": ["question"], "escalate": False}),
        ("/reply", {"message_id": "does-not-exist", "text": "probe", "topics": ["not_a_topic"], "escalate": "no"}),
    ]
    for path, body in probes:
        status, resp, ms, err = c.request("POST", path, body, retry=False)
        print(f"POST {path:<8} {json.dumps(body):<95} -> {status} {err or json.dumps(resp, ensure_ascii=False)}")
    print(f"\nSaved to {OUT}")


def cmd_call(c: Client, method: str, path: str, body: str | None) -> None:
    status, resp, ms, err = c.request(method.upper(), path, json.loads(body) if body else None, retry=False)
    print(f"{method.upper()} {path} -> {status} in {ms} ms {err or ''}")
    print(json.dumps(resp, indent=2, ensure_ascii=False))


def main(argv: list[str]) -> None:
    if not KEY:
        sys.exit("HOTEL_KEY missing: put it in .env")
    cmd = argv[1] if len(argv) > 1 else "snapshot"
    c = Client()
    if cmd == "snapshot":
        cmd_snapshot(c)
    elif cmd == "watch":
        minutes = float(argv[argv.index("--minutes") + 1]) if "--minutes" in argv else 13
        cmd_watch(c, minutes)
    elif cmd == "writes":
        cmd_writes(c)
    elif cmd == "call" and len(argv) >= 4:
        cmd_call(c, argv[2], argv[3], argv[4] if len(argv) > 4 else None)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
