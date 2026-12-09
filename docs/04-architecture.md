# Architecture

Status 2026-12-10: steps 1–2 built (rule-only hotel, 125 tests passing). Practice day 2 scored 80/100 and day 3
95/100; every failure since is fixed and covered by regression tests (`tests/replay/`). LLM agents, the incident loop, the live console and the end-of-run
report come next. For a guided walk through the code see [05-code-guide.md](05-code-guide.md).

## Principle

**The LLM decides what text means; code decides and executes everything with a right answer.**
Agents only *propose*; guards check every action against our own model of the hotel; the executor sends it.
The hotel API checks almost nothing ([03-response-clusters.md](03-response-clusters.md)), so the guards are the safety net.

```
 Hotel API ──► pollers ──► HotelState ──► planners ──► guards ──► executor ──► Hotel API
                (events,    (the only       (pure        (refuse     (in-flight keys,
                 rooms,      writer;         functions)   anything    cooldowns, result
                 bookings)   idempotent)        ▲         unsafe)     -> state updates)
                                 │              │
                                 └─► readers ───┘   comment -> RoomNeeds
                                     (rules now,     message -> MessageAnalysis (+ reply)
                                      LLM next)      notice  -> NoticeGoal (policy blocks)
```

## Runtime

One asyncio process ([hotel/main.py](../hotel/main.py)):

| Loop | Every | Does |
|---|---|---|
| events | 1 s | `GET /events?after=<seq>` (all pages) → `state.apply_events` |
| rooms | 2 s | `GET /rooms` → `state.apply_rooms`; once per hotel hour all `/bookings` pages |
| status | 15 s | stops when `finished` |
| tick | 0.5 s | start readings → plan → guard → send |
| summary | 20 s | one console line |

**Level-triggered:** every tick re-plans from the state, so a failed call is simply proposed again.
The state can be rebuilt by replaying `/events` from 0, so nothing is saved to disk; a crash or restart mid-day is safe.

## Packages

| Package / module | Responsibility |
|---|---|
| `domain/rules.py` | every number from the brief, `RoomType`, `Topic`, `should_escalate` |
| `domain/timeparse.py` | `"14:20"` / `"2:20pm"` ↔ minutes since midnight |
| `domain/clock.py` | hotel time between responses; learns real seconds per hotel minute |
| `api/client.py` | async httpx, ≤ 4 req/s, ≤ 4 in flight, certifi TLS, GET retries, single-shot POSTs |
| `api/catalog.py`, `api/results.py` | every known response → `ResultKind` (`OK, BUSY, CONFLICT, NOT_FOUND, INVALID, TRANSIENT, NO_DAY, DAY_OVER, AUTH, UNKNOWN`) |
| `state/models.py` | Room, Booking, Message, RepairJob, Notice, Staff (facts vs. our own fields) |
| `state/store.py` | applies events (dedupe by `event_id`, cancel tombstones), room snapshots, stale reports |
| `state/policy.py` | notice building blocks as time windows: empty+clean, blocked, cleaner capacity, no repairs |
| `cognition/schemas.py` | `RoomNeeds`, `MessageAnalysis`, `NoticeGoal` (pydantic: also the LLM output schema) |
| `cognition/fallbacks.py` | keyword rules + reply templates (en/es/fr/de); the always-available fallback |
| `cognition/reader.py` | `TextReader` protocol; `RuleReader` now, LLM reader next |
| `planning/assign.py` | holds + commits (see below) |
| `planning/housekeeping.py` | cleaning: waiting guests first, then EDF, already-late rooms last; forecast warns before a room misses the 4-hour limit |
| `planning/repairs.py` | one repair person, safety first, then oldest report |
| `planning/replies.py` | reply per understood message; `escalate` computed by code |
| `planning/notice.py` | `plan_moves` → `MovePlan(actions, targets, stuck, no_room_for)`: notice and guest-request moves, planned **before** assignments |
| `planning/suitability.py` | size / step-free / comment floor rules and the shared `placement_cost`, used by planners and guards |
| `guards.py` | refuses unsafe actions (occupied, dirty, too small, wrong floor, promised, blocked, bad topics, wrong escalate, money promises, moves that are not for a notice or the guest's own request) |
| `executor.py` | sends actions, maps every result to a state change (see below) |
| `decision_log.py` | `logs/<run>/decisions.jsonl` + `api.jsonl` |

## Room assignment

1. Order: waiting guests → arrival time → fewest suitable rooms.
2. Hard filter: suitable, not blocked by the notice, not taken in this pass, free in time
   (free now, or the occupant's `checkout_due` + 30 + 30 ≤ arrival).
3. Cost: upgrade ×10 per size, floor 1 wasted +4, not ready +3 (+50 if the guest is waiting), occupied +6,
   quiet wish +1 per floor below 4, keeping last tick's hold −5.
4. Commit `/assign` only when the held room is ready **now** and the guest is waiting or arrives within 90 min.
   A waiting guest is never sent to a dirty room (the grader logs that immediately); instead the room is held
   and housekeeping cleans it first.
5. A guest waiting more than 30 minutes is gone (`lost`) and no longer planned.

## Moves (planned first)

Only two causes move a staying guest (`MoveCause`), and the guard checks them again:

- **NOTICE**: a notice window needs the room empty (inspection) or closed. Floor wishes may be relaxed if no room
  meets them; size and step-free access never are.
- **GUEST_REQUEST**: the guest explicitly asked to change rooms and a spare, ready, suitable room exists (nothing planned
  for an arrival). Otherwise they stay and the reply says no room is free.

A fault, even an unsafe one, is repaired in place (practice day 3: a move after a burning-smell message was graded
"moved for no reason").

### Notice moves

Each tick runs `plan_moves` **before** `plan_assignments`, because a move has a hard deadline and arrivals can wait
for a hold to shift:

1. Every guest in a room the notice needs empty or closed gets a target. Committed rooms are excluded;
   rooms only *held* for future arrivals are allowed.
2. Target cost = `placement_cost` (same as assignment: floor 1 wasted +4, upgrades, quiet wish) **+ 8** if the
   room's holder still has another feasible room once the moving guest's room is vacated (plan B), **+ 40** if it was
   their last option.
3. The targets are passed to `plan_assignments(reserved=...)`, so arrivals are re-planned around them.
4. A guest with nowhere to go is reported in `MovePlan.stuck` and logged once as an alert.

This fixes both day-2 failures: the room-105 guest was never moved (held rooms were excluded), and a move took floor-1
room 101 that a wheelchair user needed.

## Executor result handling

| Result | Assign | Clean | Repair | Reply |
|---|---|---|---|---|
| OK | record assigned room; a move frees + dirties the old room | cleaner inside until `ready_at` | job dispatched, busy until `ready_at` | replied |
| TRANSIENT | retry next tick after 1 s | same | same | same |
| BUSY(T) | – | all cleaners busy until T | busy until T | – |
| CONFLICT | "could not move" → room is dirty, re-plan | "cleaner already in room" → our earlier call worked | – | "already has a reply" → our earlier call worked |
| NOT_FOUND / INVALID / UNKNOWN | cool down 5 s, give up after 3 and alert | same | same | INVALID → switch to the safe template text |
| DAY_OVER / AUTH | stop | stop | stop | stop |

## Next steps

1. Model evaluation (Jev Router, GPT-6 Luna, GPT-6.2 Sol) on the golden set → choose fast and big tiers.
2. `cognition/llm.py` + LLM reader (Preference, Guest-care with reply checker, Incident, Triage) behind `TextReader`,
   with deadline-aware timeouts, rule fallback and the safety cross-check.
3. Incident loop: understand → plan backwards → act → re-check at checkpoints, fully autonomous.
4. Live console and the end-of-run report built from `decisions.jsonl`.
5. A practice day with the rule-only build to measure the baseline score.
