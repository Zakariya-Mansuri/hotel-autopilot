"""Edge-case probe: record every kind of response each hotel API endpoint can give.

Run ONLY on a practice day (some scenarios change hotel state, marked state=True):
  python tools/edge_probe.py            # all scenarios
  python tools/edge_probe.py --safe     # skip state-changing scenarios
  python tools/edge_probe.py --no-burst # skip the rate-limit burst

Picks real ids from live state (rooms, all booking pages, events) so scenarios hit real
branches. Stays at <= 2 req/s (a watcher may use the rest of the 5 req/s budget), except
the single rate-limit burst. Results: observations/<ts>/edge_results.jsonl (one line per
scenario: category, name, why, state, request, status, body, headers, ms, skipped).
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probe import BASE, KEY, OUT, SSL_CTX  # noqa: E402

GAP = 0.5
_last = [0.0]
OUT.mkdir(parents=True, exist_ok=True)
RESULTS = (OUT / "edge_results.jsonl").open("a", encoding="utf-8")
KEEP_HEADERS = ("retry-after", "x-ratelimit", "ratelimit", "content-type", "allow", "www-authenticate", "x-request-id")


def raw(method: str, path: str, body=None, *, auth: str | None = "default", ctype: str | None = "application/json",
        raw_body: bytes | None = None, throttle: bool = True):
    """One request, no retry. Returns dict(status, body, headers, ms, error). auth=None sends no header."""
    if throttle:
        wait = GAP - (time.monotonic() - _last[0])
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.monotonic()
    url = BASE + "/" + path.lstrip("/") if path else BASE
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    headers = {"Accept": "application/json"}
    if auth == "default":
        headers["Authorization"] = f"Bearer {KEY}"
    elif auth is not None:
        headers["Authorization"] = auth.replace("KEY", KEY)
    if ctype and data is not None:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    t0 = time.monotonic()
    status, text, hdrs, err = None, "", {}, None
    try:
        with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
            status, text, hdrs = r.status, r.read().decode("utf-8", "replace"), dict(r.headers)
    except urllib.error.HTTPError as e:
        status, text, hdrs = e.code, e.read().decode("utf-8", "replace"), dict(e.headers)
    except Exception as e:
        err = f"{type(e).__name__}: {e}"
    try:
        parsed = json.loads(text) if text else None
    except json.JSONDecodeError:
        parsed = text[:500]
    hdrs = {k: v for k, v in hdrs.items() if any(k.lower().startswith(p) for p in KEEP_HEADERS)}
    return {"status": status, "body": parsed, "headers": hdrs, "ms": round((time.monotonic() - t0) * 1000), "error": err}


def redact(s):
    return s.replace(KEY, "KEY") if isinstance(s, str) and KEY else s


def record(cat, name, why, state, request, res=None, skipped=None):
    line = {"at": datetime.now().isoformat(timespec="milliseconds"), "category": cat, "name": name, "why": why,
            "state_changing": state, "request": request, "skipped": skipped}
    if res:
        line.update(res)
    RESULTS.write(json.dumps(line, ensure_ascii=False) + "\n")
    RESULTS.flush()
    if skipped:
        print(f"[SKIP] {cat:<9} {name}: {skipped}")
    else:
        b = json.dumps(res["body"], ensure_ascii=False)
        print(f"[{res['status']}] {cat:<9} {name:<44} {res['error'] or b[:160]}")
    return res


def run(cat, name, why, method, path, body=None, state=False, **kw):
    req = {"method": method, "path": path, "body": body}
    if "auth" in kw:
        req["auth"] = redact(kw["auth"]) if kw["auth"] else None
    if "ctype" in kw:
        req["content_type"] = kw["ctype"]
    if "raw_body" in kw:
        req["raw_body"] = kw["raw_body"].decode("utf-8", "replace")
    return record(cat, name, why, state, req, raw(method, path, body, **kw))


def skip(cat, name, why, reason, state=False):
    record(cat, name, why, state, None, skipped=reason)


# ---------------- live state ----------------
def live_state():
    st = raw("GET", "status")
    if st["status"] != 200:
        return st, None, None, None
    rooms = raw("GET", "rooms")["body"] or {}
    rooms = rooms.get("rooms", []) if isinstance(rooms, dict) else []
    first = raw("GET", "bookings?page=1")["body"] or {}
    bookings = list(first.get("bookings", []))
    for p in range(2, int(first.get("pages") or 1) + 1):
        b = raw("GET", f"bookings?page={p}")["body"] or {}
        bookings += b.get("bookings", [])
    events, after = [], 0
    for _ in range(20):
        e = raw("GET", f"events?after={after}")["body"] or {}
        batch = e.get("events", [])
        events += batch
        if not batch or e.get("next") in (None, after):
            break
        after = e["next"]
    return st, rooms, bookings, events


def pick(seq, pred):
    return next((x for x in seq if pred(x)), None)


SIZE = {"single": 1, "double": 2, "family": 3}


def main(argv):
    safe, burst = "--safe" in argv, "--no-burst" not in argv
    st, rooms, bookings, events = live_state()
    record("state", "status", "is a day running?", False, {"method": "GET", "path": "status"}, st)
    if st["status"] != 200 or (isinstance(st["body"], dict) and st["body"].get("finished")):
        print("\nNo day running (or finished): only the 409/auth paths were tested. Start a practice day and re-run.")
        run("auth", "no day: missing header", "401 vs 409 precedence", "GET", "rooms", auth=None)
        run("format", "no day: unknown path", "409 even on unknown path?", "GET", "nope")
        print(f"\nSaved to {OUT / 'edge_results.jsonl'}")
        return
    (OUT / "edge_state.json").write_text(json.dumps({"rooms": rooms, "bookings": bookings, "events": events}, indent=1), encoding="utf-8")
    room_ids = {r["room"] for r in rooms}
    occ = [r for r in rooms if r.get("occupied_by")]
    free = [r for r in rooms if not r.get("occupied_by")]
    by_status = {}
    for b in bookings:
        by_status.setdefault(b.get("status"), []).append(b)
    print(f"state: {len(rooms)} rooms ({len(occ)} occupied), {len(bookings)} bookings {dict((k, len(v)) for k, v in by_status.items())}, {len(events)} events")
    expected = by_status.get("expected", [])
    in_house = [b for b in by_status.get("in_house", []) if b.get("room")]
    msgs = [e for e in events if e.get("type") == "message.received"]

    # ---------- auth ----------
    A = "auth"
    run(A, "no Authorization header", "401 body to recognise", "GET", "status", auth=None)
    run(A, "scheme Token", "only Bearer accepted?", "GET", "status", auth="Token KEY")
    run(A, "lowercase bearer", "case-sensitive scheme?", "GET", "status", auth="bearer KEY")
    run(A, "extra spaces", "lenient parsing?", "GET", "status", auth="Bearer   KEY ")
    run(A, "key only, no scheme", "", "GET", "status", auth="KEY")
    run(A, "wrong key on POST", "auth before validation on POST?", "POST", "clean", {"room": 101}, auth="Bearer wrong")

    # ---------- transport / format ----------
    F = "format"
    run(F, "malformed JSON body", "400 or 500?", "POST", "clean", raw_body=b"{room: 101,")
    run(F, "text/plain body", "content-type enforced?", "POST", "clean", raw_body=b'{"room": 999}', ctype="text/plain")
    run(F, "no body at all", "", "POST", "clean", ctype=None)
    run(F, "JSON array body", "", "POST", "clean", raw_body=b"[1,2]")
    run(F, "GET on /assign", "405?", "GET", "assign")
    run(F, "POST on /rooms", "405?", "POST", "rooms", {})
    run(F, "PUT on /clean", "", "PUT", "clean", {"room": 999})
    run(F, "unknown path", "", "GET", "nope")
    run(F, "trailing slash /rooms/", "", "GET", "rooms/")
    run(F, "uppercase /ROOMS", "", "GET", "ROOMS")
    for q in ("abc", "-1", "999999999", "1.5", ""):
        run(F, f"events?after={q}", "cursor validation", "GET", f"events?after={q}")
    run(F, "events no param", "", "GET", "events")
    for q in ("abc", "-1", "999", "2.5"):
        run(F, f"bookings?page={q}", "page validation", "GET", f"bookings?page={q}")
    run(F, "rooms?junk=1", "ignored?", "GET", "rooms?junk=1")

    # ---------- /assign ----------
    S = "assign"
    if safe:
        print("--safe: skipping every scenario that returns ok:true")
    run(S, "booking ok, room 106 (not in hotel)", "room existence check", "POST", "assign",
        {"booking_id": (bookings[0]["booking_id"] if bookings else "x"), "room": 106})
    for bad in (0, 501, -1, "abc", None) + (() if safe else (101.0,)):  # 101.0 is a real room: may move a guest
        run(S, f"room={bad!r}", "room type/validation", "POST", "assign",
            {"booking_id": (bookings[0]["booking_id"] if bookings else "x"), "room": bad})
    run(S, "booking_id lowercase", "case-sensitive ids?", "POST", "assign",
        {"booking_id": (bookings[0]["booking_id"].lower() if bookings else "x"), "room": 101})
    run(S, "booking_id as int", "", "POST", "assign", {"booking_id": 4222, "room": 101})
    if expected and occ and not safe:
        b = expected[0]
        run(S, "expected -> occupied room", "occupied check", "POST", "assign", {"booking_id": b["booking_id"], "room": occ[0]["room"]}, state=True)
    else:
        skip(S, "expected -> occupied room", "", "no expected booking or no occupied room")
    if in_house and not safe:
        b = in_house[0]
        run(S, "in_house -> its own room", "no-op allowed?", "POST", "assign", {"booking_id": b["booking_id"], "room": b["room"]}, state=True)
    else:
        skip(S, "in_house -> its own room", "", "no in_house booking with room")
    for s in ("cancelled", "checked_out", "lost", "no_show"):
        if by_status.get(s) and not safe:
            run(S, f"{s} booking -> free room", "status check", "POST", "assign",
                {"booking_id": by_status[s][0]["booking_id"], "room": (free[0]["room"] if free else 101)}, state=True)
        else:
            skip(S, f"{s} booking -> free room", "", f"no booking with status {s} (statuses: {sorted(map(str, by_status))})")
    # smaller room than booked
    big = pick(expected, lambda b: b.get("room_type") in ("double", "family"))
    small = pick(free, lambda r: big and SIZE.get(r["type"], 0) < SIZE.get(big["room_type"], 0))
    if big and small and not safe:
        run(S, f"{big['room_type']} booking -> free {small['type']}", "type/size check?", "POST", "assign",
            {"booking_id": big["booking_id"], "room": small["room"]}, state=True)
    else:
        skip(S, "smaller room than booked", "", "no candidate pair or --safe")
    # re-assign a pre-assigned booking, then two bookings to same room
    same_type = [r for r in free]
    if len(expected) >= 2 and len(free) >= 2 and not safe:
        b1, b2 = expected[0], expected[1]
        r1 = pick(free, lambda r: r["type"] == b1.get("room_type")) or free[0]
        r2 = pick(free, lambda r: r["type"] == b1.get("room_type") and r is not r1) or pick(free, lambda r: r is not r1)
        run(S, "pre-assign b1 -> r1", "baseline", "POST", "assign", {"booking_id": b1["booking_id"], "room": r1["room"]}, state=True)
        run(S, "re-assign b1 -> r1 (same)", "idempotent?", "POST", "assign", {"booking_id": b1["booking_id"], "room": r1["room"]}, state=True)
        run(S, "re-assign b1 -> r2", "move a pre-assignment", "POST", "assign", {"booking_id": b1["booking_id"], "room": r2["room"]}, state=True)
        run(S, "b2 -> r2 (already pre-assigned to b1)", "double-booking a room", "POST", "assign", {"booking_id": b2["booking_id"], "room": r2["room"]}, state=True)
        run(S, "rooms after pre-assign", "does pre-assignment show anywhere?", "GET", "rooms")
        run(S, "bookings after pre-assign", "", "GET", "bookings")
    else:
        skip(S, "re-assign / two-to-one", "", "need 2 expected bookings and 2 free rooms, or --safe", state=True)
    # move an in-house guest and back (reversible)
    if in_house and free and not safe:
        b = in_house[-1]
        tgt = pick(free, lambda r: r["type"] == b.get("room_type") and r.get("clean")) or pick(free, lambda r: r["type"] == b.get("room_type"))
        if tgt:
            run(S, "MOVE in_house guest -> free room", "does assign move arrived guests? (reverted next)", "POST", "assign",
                {"booking_id": b["booking_id"], "room": tgt["room"]}, state=True)
            run(S, "rooms after move", "", "GET", "rooms")
            r = run(S, "MOVE BACK in_house guest -> original room", "revert (old room turns dirty on move: 409 seen)", "POST", "assign",
                    {"booking_id": b["booking_id"], "room": b["room"]}, state=True)
            if r["status"] != 200:
                print(f"  NOTE: {b['booking_id']} stays in {tgt['room']} (its old room {b['room']} is now dirty)")
        else:
            skip(S, "move in_house guest", "", "no free room of same type", state=True)
    else:
        skip(S, "move in_house guest", "", "no in_house/free room or --safe", state=True)

    # ---------- /clean ----------
    C = "clean"
    # re-read: the assign scenarios above changed occupancy/cleanliness (a stale list once sent a
    # cleaner into a room a guest had just been moved into)
    rooms = (raw("GET", "rooms")["body"] or {}).get("rooms", rooms)
    occ = [r for r in rooms if r.get("occupied_by")]
    free = [r for r in rooms if not r.get("occupied_by")]
    dirty_free = [r for r in free if not r.get("clean") and not r.get("cleaner_inside")]
    clean_free = [r for r in free if r.get("clean") and not r.get("cleaner_inside")]
    inside = [r for r in rooms if r.get("cleaner_inside")]
    run(C, "room 106 (nonexistent)", "", "POST", "clean", {"room": 106})
    run(C, "room as '101 ' with space", "string parsing", "POST", "clean", {"room": "101 "})
    run(C, "room null", "", "POST", "clean", {"room": None})
    if inside and not safe:
        run(C, "room with cleaner inside", "", "POST", "clean", {"room": inside[0]["room"]}, state=True)
    else:
        skip(C, "room with cleaner inside", "", "no cleaner inside any room")
    if not safe:
        if clean_free:
            run(C, "already-clean free room", "rejected or wastes a cleaner?", "POST", "clean", {"room": clean_free[0]["room"]}, state=True)
        if occ:
            run(C, "OCCUPIED room (practice only)", "brief says never: what happens?", "POST", "clean", {"room": occ[0]["room"]}, state=True)
        for r in dirty_free[:3]:
            run(C, f"dirty free room {r['room']}", "normal + exhaust cleaners", "POST", "clean", {"room": r["room"]}, state=True)
        run(C, "rooms after cleaning", "cleaner_inside / clean flags", "GET", "rooms")
    else:
        skip(C, "state-changing clean scenarios", "", "--safe", state=True)

    # ---------- /repair ----------
    R = "repair"
    run(R, "room 106 (nonexistent)", "", "POST", "repair", {"room": 106})
    run(R, "room 'abc'", "", "POST", "repair", {"room": "abc"})
    if not safe:
        live = (raw("GET", "rooms")["body"] or {}).get("rooms", rooms)  # re-read: earlier moves changed occupancy
        lfree = [r for r in live if not r.get("occupied_by")] or live
        tgt = lfree[-1]
        free = lfree
        run(R, f"repair free room {tgt['room']}", "baseline", "POST", "repair", {"room": tgt["room"]}, state=True)
        run(R, "repair second room while busy", "one repair person?", "POST", "repair", {"room": (free or rooms)[0]["room"]}, state=True)
        if occ:
            run(R, "repair OCCUPIED room", "allowed?", "POST", "repair", {"room": occ[-1]["room"]}, state=True)
        run(R, "rooms after repair", "is there an out_of_order flag?", "GET", "rooms")
    else:
        skip(R, "state-changing repair scenarios", "", "--safe", state=True)

    # ---------- /reply ----------
    P = "reply"
    # Verified 2026-12-09: a reply that passes validation CONSUMES the message (invalid topic and
    # escalate-as-string are accepted!). So each variant gets its own message, newest first; a 400
    # leaves the message unreplied, so it is reused by the next variant.
    mids = [(m.get("data") or {}).get("message_id") for m in reversed(msgs)]
    mids = [m for m in mids if m]
    variants = (("empty topics", {"topics": []}), ("topics as string", {"topics": "question"}),
                ("missing text", {"text": None}), ("empty text", {"text": ""}), ("1-char text", {"text": "k"}),
                ("invalid topic", {"topics": ["bogus"]}), ("escalate as string", {"escalate": "no"}),
                ("missing escalate", {"escalate": None}), ("duplicate topics", {"topics": ["question", "question"]}))
    base = {"text": "Thank you, we are on it.", "topics": ["question"], "escalate": False}
    if not safe and mids:
        i = 0
        for name, patch in variants:
            if i >= len(mids):
                skip(P, name, "", "no unreplied message left", state=True)
                continue
            body = {k: v for k, v in {**base, "message_id": mids[i], **patch}.items() if v is not None}
            r = run(P, f"{name} ({mids[i]})", "validated, or accepted and consumed?", "POST", "reply", body, state=True)
            if r["status"] == 200:  # consumed: prove once-only on it, then move on
                run(P, f"second reply {mids[i]}", "once-only rejection", "POST", "reply", body, state=True)
                i += 1
    else:
        for name, _ in variants:
            skip(P, name, "", "no message.received event yet" if not mids else "--safe", state=True)

    # ---------- events after our actions ----------
    after = max((e.get("seq", 0) for e in events), default=0)  # cursor is seq, NOT event_id (E26 != 26)
    run("events", "events after our writes", "do our actions emit events?", "GET", f"events?after={after}")

    # ---------- rate limit (once) ----------
    if burst:
        reqs = [{"method": "GET", "path": "status"}] * 8
        with ThreadPoolExecutor(8) as ex:
            res = list(ex.map(lambda _: raw("GET", "status", throttle=False), range(8)))
        for i, r in enumerate(res):
            record("ratelimit", f"burst #{i+1}/8 parallel", "what does 429 look like?", False, reqs[i], r)
        time.sleep(2)
    print(f"\nSaved to {OUT / 'edge_results.jsonl'}")


if __name__ == "__main__":
    if not KEY:
        sys.exit("HOTEL_KEY missing: put it in .env")
    main(sys.argv)
