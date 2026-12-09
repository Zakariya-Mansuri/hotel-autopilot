# Code guide: how the hotel autopilot works

This guide walks through the code from the outside in: what the program does, how one "tick" flows
through it, then every package in depth, with worked examples taken from real practice days.
Read it next to the code: every section names the files and functions it describes.

> **Viewing the diagrams.** The `.svg` figures show everywhere. The flow diagrams are written in
> Mermaid: they render on GitHub, and in VS Code with the extension
> *Markdown Preview Mermaid Support* (`bierner.markdown-mermaid`).

Contents
1. [Where to start: reading order](#1-where-to-start-reading-order)
2. [The problem in one page](#2-the-problem-in-one-page)
3. [The big picture](#3-the-big-picture)
4. [One tick, step by step](#4-one-tick-step-by-step)
5. [The data model](#5-the-data-model)
6. [Package by package](#6-package-by-package)
7. [Case study: practice day 2](#7-case-study-practice-day-2)
8. [Tests](#8-tests)
9. [How to change things](#9-how-to-change-things)
10. [Glossary](#10-glossary)
11. [Complete file list](#11-complete-file-list)

---

## 1. Where to start: reading order

Follow the data: rules → how the API is called → how state is kept → how decisions are made → how they are sent.
Each step only uses things from earlier steps. Times are rough reading times.

| # | File | Why read it now | Time |
|---|---|---|---|
| 1 | [README.md](../README.md) | how to run, check and explore | 3 min |
| 2 | this guide, sections 2–5 | the mental model | 15 min |
| 3 | [hotel/domain/rules.py](../hotel/domain/rules.py) | every number from the brief; `RoomType`, `Topic` | 5 min |
| 4 | [hotel/domain/timeparse.py](../hotel/domain/timeparse.py) | "14:20" and "2:20pm" → minutes | 3 min |
| 5 | [hotel/domain/clock.py](../hotel/domain/clock.py) | hotel time between responses | 5 min |
| 6 | [hotel/api/results.py](../hotel/api/results.py) + [catalog.py](../hotel/api/catalog.py) | the 10 result kinds | 5 min |
| 7 | [hotel/api/client.py](../hotel/api/client.py) | every HTTP call, rate limit, retries | 10 min |
| 8 | [hotel/state/models.py](../hotel/state/models.py) | Room, Booking, Message, Staff... | 10 min |
| 9 | [hotel/state/store.py](../hotel/state/store.py) | how events and snapshots change the state | 15 min |
| 10 | [hotel/state/policy.py](../hotel/state/policy.py) | notice time windows | 5 min |
| 11 | [hotel/cognition/schemas.py](../hotel/cognition/schemas.py) → [reader.py](../hotel/cognition/reader.py) → [fallbacks.py](../hotel/cognition/fallbacks.py) | understanding text | 15 min |
| 12 | [hotel/actions.py](../hotel/actions.py) | the 4 action types | 3 min |
| 13 | [hotel/planning/suitability.py](../hotel/planning/suitability.py) | "does this room suit this guest?" | 5 min |
| 14 | [hotel/planning/assign.py](../hotel/planning/assign.py) | the core: room assignment | 15 min |
| 15 | [hotel/planning/notice.py](../hotel/planning/notice.py) | moves for the notice and safety | 10 min |
| 16 | [hotel/planning/housekeeping.py](../hotel/planning/housekeeping.py), [repairs.py](../hotel/planning/repairs.py), [replies.py](../hotel/planning/replies.py) | the other planners | 10 min |
| 17 | [hotel/guards.py](../hotel/guards.py) | the safety net | 10 min |
| 18 | [hotel/executor.py](../hotel/executor.py) | sending and reacting to results | 15 min |
| 19 | [hotel/main.py](../hotel/main.py) | how it all runs together | 15 min |
| 20 | [hotel/decision_log.py](../hotel/decision_log.py), [hotel/\_\_main\_\_.py](../hotel/__main__.py) | logging and the entry point | 5 min |
| 21 | [tests/](../tests) | executable examples of everything above | 20 min |

Shortcut for a first pass (≈ 45 min): `rules.py` → `models.py` → `assign.py` → `guards.py` → `executor.py` → `main.py::tick`.

---

## 2. The problem in one page

![The hotel](images/hotel-map.svg)

- **Rooms:** 20 rooms, 4 floors. Size comes from the last digit. Bigger is allowed, smaller never.
  `step_free` guests must be on floor 1. Room 105 is the only family room on floor 1, so it is the scarcest room.
- **Guests:** they book, cancel, change bookings, arrive, check out and send messages. A guest without a usable
  room (free, clean, suitable) **waits 30 hotel minutes, then leaves**.
- **Staff:** 2 cleaners (30 min per room, within 4 h of checkout, never into an occupied room) and
  1 repair person (45 min, sent within 2 h of a fault).
- **Messages:** reply once, within 2 h (30 min if someone could get hurt), with the right topics; `escalate` is
  true exactly for refund or safety; never promise money back.
- **The notice:** one incident mid-day with a deadline (practice: "rooms X and Y must be empty and clean at T").
- **Scoring:** rooms 30, guest comments 15, cleaning 10, messages and repairs 20, notice 25.

**Time.** The day runs 06:00–22:00 hotel time: 12 real minutes in practice (about 0.75 s per hotel minute),
60 minutes in the final run (about 3.75 s). Inside the program every time is an **int of minutes since midnight**.

**What makes it hard** (all found by probing, see [03-response-clusters.md](03-response-clusters.md)):
the server accepts almost any action, even wrong ones; events arrive twice and out of order; the booking report
is up to an hour old; about 5–8% of calls return 503; our own actions produce no events.

---

## 3. The big picture

![Pipeline](images/tick-pipeline.svg)

```mermaid
flowchart LR
    API[(Hotel API)]
    subgraph Inputs
        EP[events poller<br/>1 s]
        RP[rooms poller<br/>2 s]
        BP[bookings poller<br/>each hotel hour]
    end
    ST[HotelState<br/>state/store.py]
    RD[Text readers<br/>cognition/]
    subgraph Tick["tick every 0.5 s (main.py)"]
        MV[1 moves<br/>notice.py]
        AS[2 assign<br/>assign.py]
        CL[3 cleaning<br/>housekeeping.py]
        RE[4 repairs<br/>repairs.py]
        RY[5 replies<br/>replies.py]
    end
    GD{Guards<br/>guards.py}
    EX[Executor<br/>executor.py]
    LOG[(decision log)]

    API --> EP & RP & BP --> ST
    ST -- new comment / message / notice --> RD -- needs / analysis / policy --> ST
    ST --> MV --> AS --> CL --> RE --> RY --> GD
    GD -- safe --> EX -- POST --> API
    GD -- refused + reason --> LOG
    EX -- result changes state --> ST
    EX --> LOG
```

Four ideas carry the whole design:

1. **One writer.** Only `HotelState` methods and the executor's result handling change the state, always on the
   single asyncio thread, so there are no locks and no races.
2. **Level-triggered planning.** Each tick plans *everything still needed* from the current state. Nothing is
   remembered as "to do": if a call fails, the next tick simply plans it again. This removes most retry logic.
3. **Propose → check → send.** Planners (and, later, LLM agents) only *propose* actions. Guards refuse anything
   unsafe. Only the executor talks to the API with a write.
4. **Rebuildable.** The state can be rebuilt by replaying `/events` from 0, so a crash or restart mid-day is safe
   and nothing is saved to disk.

---

## 4. One tick, step by step

```mermaid
sequenceDiagram
    autonumber
    participant L as main.tick()
    participant R as readers
    participant S as HotelState
    participant M as plan_moves
    participant A as plan_assignments
    participant H as cleaning / repairs / replies
    participant G as guards.check
    participant E as Executor
    participant API as Hotel API

    L->>R: start readings for new comments, messages, notice (background tasks)
    R-->>S: booking.needs, message.analysis (+ RepairJob), policy windows
    L->>M: plan_moves(state, now)
    M-->>L: MovePlan(actions, targets, stuck)
    L->>A: plan_assignments(state, now, reserved=targets)
    A-->>L: AssignmentPlan(holds, actions, unplaced)
    L->>S: booking.hold = planned room
    L->>H: plan_cleaning(holds), plan_repairs, plan_replies
    H-->>L: actions
    L->>E: dispatch(all actions)
    loop each action, most urgent deadline first
        E->>G: check(action, state, now)
        alt refused
            G-->>E: reasons (logged once per reason)
        else safe
            E->>API: POST (background task)
            API-->>E: ApiResult
            E->>S: apply result (room dirty, cleaner busy, replied...)
        end
    end
```

The order matters: **moves first** (they have a deadline now), then arrivals planned *around* the move targets,
then cleaning, which needs the holds to know which dirty rooms are needed soonest.

---

## 5. The data model

```mermaid
classDiagram
    class HotelState {
        rooms: dict~int, Room~
        bookings: dict~str, Booking~
        messages: dict~str, Message~
        notices: list~Notice~
        repairs: list~RepairJob~
        staff: Staff
        policy: Policy
        seen_events, cancelled, moved_for
        events_after: int
        apply_events() apply_rooms() apply_bookings_report()
    }
    class Room {
        number, occupied_by, clean, cleaner_inside
        dirty_since, cleaning_until, repair_until
        floor / type / free / ready (derived)
    }
    class Booking {
        booking_id, guest, room_type, children, step_free
        nights, status, room, comment, arrival, checkout_due
        needs: RoomNeeds
        hold, assigned_room, arrived_at
    }
    class Message {
        message_id, booking_id, text, received_at
        analysis: MessageAnalysis
        replied
        deadline()
    }
    class Staff {
        cleaners_free_at: list~float~
        repair_free_at: float
    }
    class Policy {
        empty_clean, blocked, capacity, repair_off
        rooms_unavailable() cleaners_at()
    }
    HotelState *-- Room
    HotelState *-- Booking
    HotelState *-- Message
    HotelState *-- Staff
    HotelState *-- Policy
    Booking --> RoomNeeds : read from comment
    Message --> MessageAnalysis : read from text
```

**Facts vs. ours.** Fields that come from the API are *facts* (`occupied_by`, `status`, `comment`...).
Fields that exist only in the program are *ours*. The API never shows them, so we must track them:

| Field | Meaning | Why we need it |
|---|---|---|
| `Booking.hold` | room planned for this booking | `/rooms` never shows plans; stops two guests getting the same room |
| `Booking.assigned_room` | room our last successful `/assign` gave | a pre-assignment is invisible in `/rooms` |
| `Booking.needs` | requirements read from the comment | the comment is free text |
| `Room.dirty_since` | when the 4-hour cleaning clock started | the deadline |
| `Staff.*_free_at` | when cleaners / repair person are free | from `ready_at` and "busy until" answers |
| `Message.replied` | reply accepted | there is no GET for replies |

### Booking lifecycle

```mermaid
stateDiagram-v2
    [*] --> expected : booking.created / report
    expected --> expected : booking.changed
    expected --> cancelled : booking.cancelled
    expected --> in_house : /assign before arrival, then guest.arrived
    expected --> waiting : guest.arrived, no room yet (ours)
    waiting --> in_house : /assign to a ready room
    waiting --> lost : 30 min without a usable room
    in_house --> in_house : move (/assign: notice or guest's own request only)
    in_house --> checked_out : guest.checked_out
    cancelled --> [*]
    lost --> [*]
    checked_out --> [*]
```

### Room lifecycle

```mermaid
stateDiagram-v2
    state "free + clean (ready)" as ready
    state "occupied" as occupied
    state "free + dirty" as dirty
    state "cleaner inside" as cleaning
    [*] --> ready
    ready --> occupied : guest arrives / moved in
    occupied --> dirty : guest.checked_out or moved out
    dirty --> cleaning : POST /clean (only if free)
    cleaning --> ready : cleaning.finished (30 min)
```

---

## 6. Package by package

### 6.1 `domain/`: rules, time, clock (no I/O)

**[rules.py](../hotel/domain/rules.py)** holds every number from the brief (`ARRIVAL_PATIENCE = 30`,
`CLEAN_DEADLINE = 240`, `CLEANERS = 2`...). If the brief changes, this is the only file to edit.
`RoomType` is an `IntEnum`, so "big enough" is one comparison: `room.type >= needed`.
`should_escalate(topics)` is the single definition of the escalate rule.

**[timeparse.py](../hotel/domain/timeparse.py)**

| Input | `parse_hotel_time` |
|---|---|
| `"14:20"` | 860 |
| `"2:20pm"` | 860 |
| `"12:30am"` | 30 |
| `"25:00"`, `"noon"` | `ValueError` (`parse_optional` → `None`) |

**[clock.py](../hotel/domain/clock.py)** `HotelClock` keeps an *anchor* (hotel minute seen, real moment seen) and the
learned `seconds_per_minute`. `now()` = anchor + elapsed real time ÷ speed. Because `"07:42"` means "somewhere in
[07:42, 07:43)", `observe()` pulls the estimate back into that range if it drifts:

```mermaid
flowchart LR
    O["observe('07:42')"] --> Q{estimate vs 07:42}
    Q -- below 07:42 --> F[jump forward to 07:42]
    Q -- above 07:43 --> B[pull back to 07:43]
    Q -- inside --> K[keep: estimate is fine]
```

### 6.2 `api/`: talking to the hotel

**[client.py](../hotel/api/client.py)** `HotelApi`. Every call goes through `request()`:

1. `RateLimiter.wait()`: start times spaced ≥ 0.25 s apart (4/s, below the 5/s limit).
2. `Semaphore(max_in_flight=4)`: at most 4 requests at once (each takes about 1 s).
3. httpx call with the **certifi** CA bundle (`ssl_context()`): the dev machine's Windows store has an expired root.
4. `classify()` turns status + body into an `ApiResult`. Network errors become `TRANSIENT`; it never raises.
5. `hotel_time` from the body feeds the clock; the logging hook writes `api.jsonl`.

Reads (`get()`) retry `TRANSIENT` up to 4 times with doubling waits, which is safe because reads change nothing.
Writes are sent **once**; the executor decides about retries.
`bookings_all_pages()` reads page 1, learns `pages`, then reads the rest.

**[catalog.py](../hotel/api/catalog.py) + [results.py](../hotel/api/results.py)**: `(status, start of error sentence) → ResultKind`:

| Kind | Example | What happens next |
|---|---|---|
| `OK` | `{"ok": true, "ready_at": "08:34"}` | executor applies the effect |
| `BUSY` | `409 No cleaner is free until 08:34.` | `busy_until = 514`; staff timer updated |
| `CONFLICT` | `409 This message already has a reply.` | often proves an earlier call worked |
| `NOT_FOUND` | `404 No such room.` | our bug: cool down, give up after 3 |
| `INVALID` | `400 The reply text is too short.` | our bug: fix and retry |
| `TRANSIENT` | `503 The hotel system is not responding.` | try again next tick |
| `NO_DAY` / `DAY_OVER` | `409` before the day / `410` after it | wait / stop |
| `AUTH` | `401 Your key is missing or wrong.` | stop |
| `UNKNOWN` | anything else | log loudly, no retry |

### 6.3 `state/`: the program's memory

**[store.py](../hotel/state/store.py)** `HotelState` has three inputs with different freshness:

| Input | Freshness | Method | Rule |
|---|---|---|---|
| `/events` | live, but repeated and out of order | `apply_events` | skip seen `event_id`s; one handler per type in `_EVENT_HANDLERS` |
| `/rooms` | live snapshot | `apply_rooms` | physical facts overwrite ours; a newly dirty room starts its 4 h clock |
| `/bookings` | built once per hotel hour | `apply_bookings_report` | used only if newer than our last event-based change to that booking |

Handling events that are repeated or out of order, with real examples from day 1:

```mermaid
flowchart TD
    E[event arrives] --> S{event_id seen?}
    S -- yes: re-delivery (E1 at seq 1 and 23) --> X[ignore]
    S -- no --> H[run its handler]
    H --> C{booking.created for a cancelled id?}
    C -- yes: cancel came first (E11 after E12) --> X
    C -- no --> U[update state, updated_at = occurred_at]
```

`_fill_booking()` copies only the fields present (so `booking.changed` updates just what changed), clears
`needs` when the comment changes (so it is read again), and never lets an older "expected" undo our "waiting".

**[policy.py](../hotel/state/policy.py)** `Policy` turns a `NoticeGoal` into time windows:
`empty_clean` (must be empty and clean), `blocked` (no new guests), `capacity` (fewer cleaners), `repair_off`.
Planners only ask two questions: `rooms_unavailable(start, end)` and `cleaners_at(minute)`.
So a new kind of notice needs no new planner code, as long as it fits these building blocks.

**[models.py](../hotel/state/models.py)** is covered in section 5. Note `Room.ready` (free, clean, no cleaner): it is the
only condition under which a room may be assigned.

### 6.4 `cognition/`: understanding text

```mermaid
flowchart LR
    C[booking comment] --> RC[read_comment] --> N[RoomNeeds<br/>min_type, floor_min/max,<br/>step_free, quiet]
    M[guest message] --> RM[read_message] --> MA[MessageAnalysis<br/>topics, needs_repair,<br/>move_requested, language, reply_text]
    T[notice text] --> RN[read_notice] --> G[NoticeGoal<br/>windows: empty_clean, blocked,<br/>cleaner_capacity, repair_unavailable]
```

- **[schemas.py](../hotel/cognition/schemas.py)**: the three pydantic outputs. The same classes will validate LLM JSON.
- **[reader.py](../hotel/cognition/reader.py)**: the `TextReader` protocol (3 async methods) and `RuleReader`.
  The orchestrator only knows `TextReader`, so the LLM reader can replace the rules without other changes.
- **[fallbacks.py](../hotel/cognition/fallbacks.py)**: the rules.
  - `_has()` matches keyword fragments **at the start of a word**, so "light" does not match "f**light**".
  - Topics: a keyword table per topic in English, Spanish, French and German. `QUESTION` needs a real information
    request ("what time", "is there"), not just a "?": "Can someone talk to them?" is a noise complaint.
  - Replies: `compose_reply()` = greeting + one sentence per topic (most urgent first) + closing, in the detected
    language. None of the templates mentions refunds.
  - Comments: regexes for floor limits; "nothing **above** the second floor" is a maximum, never a minimum.
  - Notice: room numbers, times and "for one hour" → a window; unrecognised text → `understood=False` + alert.

Worked example (real message M109, day 1):

| Step | Value |
|---|---|
| text | "There is a burning smell coming from the power socket by my bed." |
| topics | `safety` ("burning"), `room_problem` ("socket") |
| needs_repair / move_requested | true / false (a fault is not a request to move) |
| reply deadline | received + 30 min (safety) |
| escalate (by code) | true |
| side effects | `RepairJob(safety=True)` → repaired first; the guest stays (day 3: moving them was graded "no reason") |

### 6.5 `actions.py`: what can be done

Four frozen dataclasses: `AssignAction`, `CleanAction`, `RepairAction`, `ReplyAction`. Each has a `deadline`
(orders the queue), a `reason` (decision log) and a `key` (e.g. `("clean", "405")`) so the same action is never in
flight twice. `AssignAction.is_move` marks a move, `move_cause` says why (`NOTICE` or `GUEST_REQUEST`, nothing else), and
`message_id` links a guest-request move to the message that asked for it.

### 6.6 `planning/`: deciding what to do (pure functions)

#### Suitability and placement cost ([suitability.py](../hotel/planning/suitability.py))

`unfit_reason(booking, room)` is the hard rule: size ≥ `required_type` (booked type, raised by the comment), floor 1
if step-free (flag *or* comment), comment floor limits. `placement_cost(booking, room)` is the soft cost used by **both**
assignment and moves:

| Cost | Value | Why |
|---|---|---|
| per size step above needed | +10 | family and double rooms are scarce |
| floor-1 room for a guest who does not need it | +4 | keep floor 1 for step-free guests |
| quiet wish, per floor below 4 | +1 | higher floors are quieter |

#### Room assignment ([assign.py](../hotel/planning/assign.py))

```mermaid
flowchart TD
    P[pending = expected guests + waiting guests within 30 min] --> O[sort: waiting first, then arrival time,<br/>then fewest feasible rooms]
    O --> K{earlier /assign still valid?}
    K -- yes --> KEEP[keep it]
    K -- no --> F[feasible_rooms: suits guest, not blocked,<br/>not taken, free in time]
    F --> E{any?}
    E -- no --> UN[unplaced: logged]
    E -- yes --> B[pick lowest cost:<br/>placement_cost + not ready +3/+50<br/>+ occupied +6 − keep hold 5]
    B --> H[hold the room]
    H --> R{room ready now AND<br/>guest waiting or arrives within 90 min?}
    R -- yes --> A[AssignAction]
    R -- no --> W[wait; housekeeping cleans it in time]
```

- **Free in time** (`_free_in_time`): free now, or being vacated by a move, or the occupant's `checkout_due` + 30 + 30 ≤ arrival.
- **Commit rule:** a waiting guest is only ever sent to a room that is ready **now**. On day 1 the grader flagged
  "sent to room 201, but the room had not been cleaned" the moment it happened.
- **Stability:** keeping last tick's hold costs 5 less, so plans don't flip back and forth between ticks.

Worked example (unit test `test_scarce_family_room_goes_to_family`): 105, 205 and 305 are occupied; a single arrives
at 12:10 and a family at 12:20. The single is planned first (earlier) but its cheapest rooms are singles upstairs
(cost 0) rather than 405 (cost +20). The family gets 405.

#### Moves ([notice.py](../hotel/planning/notice.py))

```mermaid
flowchart TD
    W[each empty_clean or closed window not ended] --> G{guest in the room?}
    G -- no --> SKIP[nothing to move]
    G -- yes --> L{checks out early enough?}
    L -- yes --> SKIP
    L -- no --> T[_best_target]
    T --> X[exclude: rooms given by /assign, blocked, used this pass, not ready, unsuitable]
    X --> C["cost = placement_cost + (8 if planned for an arrival who has a plan B,<br/>40 if it is that arrival's last option)"]
    C --> M{any option?}
    M -- yes --> A[move, cause NOTICE]
    M -- no --> RX{retry with floor wishes relaxed<br/>size and step-free stay hard}
    RX -- found --> A
    RX -- none --> STUCK[stuck: alert logged]
    S[message with move_requested, not answered] --> T2[_best_target among spare rooms only<br/>nothing planned for an arrival]
    T2 -- found --> B[move, cause GUEST_REQUEST; reply names the room]
    T2 -- none --> NR[no move; reply says no room is free]
```

**Only two causes move a guest**, and the guard checks them again (`_move_cause_problems`): a notice window that
needs the guest's room, or the guest's own explicit request. A fault, even a dangerous one, is repaired in place:
on practice day 3 a move after a "burning smell" message was graded "moved for no reason" (see
[test_day3_regressions.py](../tests/replay/test_day3_regressions.py)).

The plan-B check (`feasible_rooms(..., vacating=...)`) counts the room the moving guest leaves, judged at the arrival's
own time, so a guest arriving after the inspection window can use it. See the [case study](#7-case-study-practice-day-2).

#### Cleaning ([housekeeping.py](../hotel/planning/housekeeping.py)): Earliest Deadline First

For each free, dirty room with no cleaner inside, the latest start time is the earliest of:

| Source | Latest start |
|---|---|
| 4-hour rule | `dirty_since + 240 − 30` |
| a planned guest needs it | `arrival − 30` (now, if they are waiting) |
| the notice needs it | `window.start − 30` |

Send as many rooms as there are free cleaners (fewer if the notice cuts capacity), in three tiers:

1. rooms a **waiting** guest is held for (a guest leaves after 30 minutes);
2. everything else by latest start (EDF);
3. rooms that **already missed** the 4-hour limit and nobody needs: the penalty is taken, so they must not push
   another room past its limit too.

A **forecast** runs the cleaners forward over today's dirty rooms. A room that would miss only its 4-hour limit goes
behind the rooms that can still make it (the Moore–Hodgson idea: lose as few rooms as possible). `CleaningPlan`
reports `will_miss` (logged once as a `warning`) and `missed` (logged once as an `alert`) by
`HotelRunner._log_cleaning_limits`. Tests: [test_cleaning.py](../tests/unit/test_cleaning.py).

```mermaid
gantt
    title Example: 3 dirty rooms, 2 cleaners (hotel time)
    dateFormat HH:mm
    axisFormat %H:%M
    section Cleaner 1
    201 (dirty since 08:40, start by 12:10)  :a1, 12:00, 30m
    203 (dirty since 10:20, start by 13:50)  :a2, after a1, 30m
    section Cleaner 2
    202 (arrival 13:00, start by 12:30)      :b1, 12:00, 30m
```

At 12:00 the two earliest latest-starts (201 at 12:10, 202 at 12:30) go first; 203 waits for the first free cleaner.

#### Repairs and replies

- [repairs.py](../hotel/planning/repairs.py): one repair person. Open jobs are sorted safety first, then oldest report. At most one action per tick.
- [replies.py](../hotel/planning/replies.py): one `ReplyAction` per understood, unanswered message. Topics are de-duplicated,
  and `escalate = should_escalate(topics)` is **always computed by code**.

### 6.7 `guards.py`: the safety net

The hotel API returns 200 for occupied rooms, too-small rooms, made-up topics and `escalate: "no"`.
So `check(action, state, now)` runs **right before every send**:

| Action | Refused when |
|---|---|
| assign | booking unknown / not active (unless a move); move without a reason; room occupied, dirty or being cleaned; unsuitable (size, floor, comment); planned for another active booking; blocked by the notice |
| clean | room occupied ("never clean an occupied room"); already clean; cleaner inside; no cleaner free (policy-aware) |
| repair | no open fault in that room; repair person busy; notice forbids repairs there |
| reply | already answered; topic not in the list; `escalate` ≠ refund-or-safety; under 20 characters; mentions refunds or compensation in any of 4 languages |

A refusal is logged once per distinct reason (planners propose again every tick, so this keeps the log readable).

### 6.8 `executor.py`: sending and learning from results

```mermaid
flowchart TD
    D[dispatch: actions by deadline] --> F{in flight, cooling down,<br/>or given up?}
    F -- yes --> SK[skip this tick]
    F -- no --> G{guards OK?}
    G -- no --> RF[log refusal]
    G -- yes --> SEND[send in background]
    SEND --> R{result}
    R -- OK --> OK1[apply effect: assigned room / cleaner busy until ready_at /<br/>repair dispatched / replied; a move dirties the old room]
    R -- TRANSIENT --> T1[cool down 1 s; next tick re-plans]
    R -- BUSY T --> B1[staff busy until T]
    R -- CONFLICT --> C1{proves success?}
    C1 -- already replied / cleaner already in room --> OK2[treat as done]
    C1 -- could not move --> C2[target was dirty: re-plan]
    R -- NOT_FOUND / INVALID / UNKNOWN --> E1[cool down 5 s; give up after 3, alert;<br/>bad reply text → safe template]
    R -- DAY_OVER / AUTH --> STOP[stop the day]
```

**Why "409 after 503" means success:** a 503 does not prove the call failed. If the retry says "This message already
has a reply" or "A cleaner is already in that room", our first call landed. There is no GET for replies, so this is
the only way to know.

### 6.9 `main.py`: running it all

`HotelRunner.run()`: wait for a day (`/status` 200 and `finished: false`; an ended day also answers 200) →
initial sync (rooms, all booking pages, all events) → run 5 loops together until `day_over`:

| Loop | Every | Work |
|---|---|---|
| `_events_loop` | 1 s | all new event pages; log notices loudly |
| `_rooms_loop` | 2 s | rooms snapshot; all `/bookings` pages when the hotel hour changes |
| `_status_loop` | 15 s | stop when `finished` |
| `_tick_loop` | 0.5 s | `tick()`; one failing tick is logged and never stops the hotel |
| `_summary_loop` | 20 s | one console line |

Readings run as background tasks (at most 4 at once), each tracked by id so the same text is never read twice at the
same time. If a reader throws, the rule reader is used instead. A notice that the main reader could not understand is
tried with the rules too.

### 6.10 `decision_log.py`: explaining the run

`logs/<run>/decisions.jsonl` has one line per decision, and `api.jsonl` one line per HTTP call. Real lines from day 2:

```json
{"hotel": "08:24", "kind": "sent", "message": "repair 102 (fault reported in M100)"}
{"hotel": "08:24", "kind": "sent", "message": "reply M100 [room_problem] escalate=False (room_problem (rules, es))"}
{"hotel": "13:49", "kind": "reading", "message": "notice -> rooms [105, 301] empty and clean 16:48-17:48"}
{"hotel": "13:50", "kind": "sent", "message": "move B7160 -> 101 (notice: room 301 must be empty and clean ...)"}
```

The last line is from **before the fix**: it is the move that used up floor-1 room 101 and left Will Murphy without
a step-free room (section 7). The fixed planner moves that guest to an upper floor instead.

| kind | Meaning |
|---|---|
| `event` | an event applied for the first time |
| `reading` | a comment, message or notice understood |
| `sent` | an action accepted by the API (with its reason) |
| `refused` | a guard blocked a proposal |
| `retry` / `busy` / `failed` | a transient error / resource busy / unexpected answer |
| `unplaced` / `alert` | no room for a booking / something a human should look at |

---

## 7. Case study: practice day 2

Rules only, score **80/100** (rooms 26.7, comments 11.3, cleaning 10, messages and repairs 19.8, notice 12.5).
Two lines in "what went wrong" came from **one** cause.

![Day 2 incident](images/day2-incident.svg)

| What the grader said | What the logs showed |
|---|---|
| 16:48 "1 of 2 rooms were not ready" | B7162 (family, staying on) was never moved out of 105. 205 and 405 were free and clean, but the planner had tentatively given them to later arrivals (B7219 and B7257), and moves treated *planned* rooms as off limits. No move was proposed and nothing was logged. |
| 19:50 "Will Murphy waited 30 minutes ... and left" | His comment "My father uses a wheelchair." was read correctly (floor 1). The move for 301 had chosen **101**, "the smallest room with the lowest number", ignoring that floor 1 is scarce. Floor 1 was full when he arrived. |

**Fixes**

1. **Moves plan first** (`main.tick`), and arrivals are planned around the move targets (`plan_assignments(reserved=...)`).
2. **One cost for both planners**: `placement_cost` in `suitability.py` (no needless upgrade, keep floor 1).
3. **Planned rooms can be taken**, at a cost: +8 if the arrival has a plan B, +40 if it would be their last option.
   The plan-B check counts the room being vacated, judged at the arrival's time (`feasible_rooms(..., vacating=...)`).
4. **No silent failure**: `MovePlan.stuck` → an `alert` line in the decision log.

**Regression tests** ([tests/replay/test_day2_regressions.py](../tests/replay/test_day2_regressions.py)) rebuild the real
state at 13:49 from the recorded API responses ([tests/fixtures/day2/](../tests/fixtures/day2)). They check that both
rooms get emptied, that no moved guest takes floor 1, that every arrival keeps a room (B7162 → 205, B7219 keeps 405,
B7257 → 105 after the inspection), and that Will Murphy gets floor 1. With the old logic patched back in, 4 of these
5 tests fail.

---

## 8. Tests

```
tests/
  conftest.py                  helpers: state fixture, add_booking(), occupy(), load_fixture()
  unit/test_domain.py          time formats, room types, escalate rule, clock
  unit/test_catalog.py         every observed error sentence -> ResultKind
  unit/test_client.py          GET retries, POST sent once, BUSY time, network error, paging (respx mocks)
  unit/test_store.py           duplicates, cancel-before-create, checkout, waiting, stale report
  unit/test_fallbacks.py       11 real messages, 7 real comments, the practice notice (golden set)
  unit/test_guards.py          every "OK-but-wrong" case is refused
  unit/test_planning.py        assignment, cleaning EDF, repairs, replies, notice moves
  replay/test_day1_replay.py   all day-1 events applied; every planned action passes the guards
  replay/test_day2_regressions.py   the two day-2 failures, on the real data
  replay/test_day3_regressions.py   day 3: no move for a fault; move rules, honest replies
  fixtures/day1, day2          recorded API responses
```

Run everything (format, lint, types, tests): `.\scripts\check.ps1`. Run one file: `.venv\Scripts\python -m pytest tests/unit/test_guards.py -v`.

---

## 9. How to change things

| I want to... | Change | Then |
|---|---|---|
| change a rule number (e.g. patience) | `domain/rules.py` | run checks |
| recognise a new message keyword | `_TOPIC_WORDS` / `_REPAIR_WORDS` in `cognition/fallbacks.py` | add the text to `GOLDEN_MESSAGES` |
| recognise a new comment wording | `_STEP_FREE_WORDS`, `_BIGGER_WORDS`, floor regexes in `fallbacks.py` | add a case to `test_comments` |
| tune room choice | costs in `suitability.py` (shared) or `assign.py` (timing costs) | planning and replay tests |
| handle a new kind of notice | if it fits the windows: only the reader (`read_notice` / LLM). Otherwise add a field to `NoticeGoal`, a list to `Policy`, and read it in the planners | add a planning test |
| react to a new API response | `KNOWN_ERRORS` in `api/catalog.py`, then the executor's `_apply` | add to `test_catalog.py` |
| add a new event type | a handler in `state/store.py` + `_EVENT_HANDLERS` | add to `test_store.py` |
| plug in the LLM | implement `TextReader` (3 methods) and pass it to `HotelRunner(settings, reader)` | the guards still check everything |

---

## 10. Glossary

| Term | Meaning |
|---|---|
| hotel minute | minutes since midnight of the hotel day (int or float) |
| hold | the room the planner intends for a booking (ours, invisible to the API) |
| commit | sending the `/assign` for a hold |
| ready | free + clean + no cleaner inside |
| waiting | arrived, no room yet; leaves after 30 minutes (becomes `lost`) |
| move | `/assign` for a guest already staying; the old room becomes dirty |
| plan B | another suitable room for an arriving guest if their planned room is taken by a move |
| tick | one planning pass (every 0.5 s) |
| level-triggered | re-plan everything from state each tick instead of queueing one-off jobs |
| guard | a check that refuses an unsafe action before it is sent |
| window | a time range from the notice during which rooms are blocked or must be empty and clean |
| EDF | Earliest Deadline First (cleaning order) |
| golden set | real texts with known correct answers, used to test the readers |

---

## 11. Complete file list

| Path | Lines | Purpose |
|---|---|---|
| **Entry and wiring** | | |
| [hotel/\_\_main\_\_.py](../hotel/__main__.py) | 38 | `python -m hotel`: logging setup, runs one day |
| [hotel/main.py](../hotel/main.py) | 328 | `HotelRunner`: pollers, readings, the tick, console summary |
| [hotel/settings.py](../hotel/settings.py) | 72 | typed settings from `.env` |
| **Domain** | | |
| [hotel/domain/rules.py](../hotel/domain/rules.py) | 100 | numbers from the brief, `RoomType`, `Topic`, escalate rule |
| [hotel/domain/timeparse.py](../hotel/domain/timeparse.py) | 55 | parse and format hotel times |
| [hotel/domain/clock.py](../hotel/domain/clock.py) | 85 | `HotelClock` |
| **API** | | |
| [hotel/api/client.py](../hotel/api/client.py) | 200 | `HotelApi`, `RateLimiter`, TLS |
| [hotel/api/catalog.py](../hotel/api/catalog.py) | 66 | known responses → `ResultKind` |
| [hotel/api/results.py](../hotel/api/results.py) | 49 | `ApiResult`, `ResultKind` |
| **State** | | |
| [hotel/state/models.py](../hotel/state/models.py) | 160 | Room, Booking, Message, RepairJob, Notice, Staff |
| [hotel/state/store.py](../hotel/state/store.py) | 293 | `HotelState` and every event handler |
| [hotel/state/policy.py](../hotel/state/policy.py) | 112 | notice windows |
| **Cognition** | | |
| [hotel/cognition/schemas.py](../hotel/cognition/schemas.py) | 85 | `RoomNeeds`, `MessageAnalysis`, `NoticeGoal` |
| [hotel/cognition/reader.py](../hotel/cognition/reader.py) | 51 | `TextReader` protocol, `RuleReader` |
| [hotel/cognition/fallbacks.py](../hotel/cognition/fallbacks.py) | 528 | keyword rules, move-request detection, reply templates (4 languages), notice patterns |
| **Decisions** | | |
| [hotel/actions.py](../hotel/actions.py) | 88 | the 4 action types + `MoveCause` |
| [hotel/planning/suitability.py](../hotel/planning/suitability.py) | 63 | hard fit rules + shared placement cost |
| [hotel/planning/assign.py](../hotel/planning/assign.py) | 197 | holds and `/assign` commits |
| [hotel/planning/notice.py](../hotel/planning/notice.py) | 165 | notice and guest-request moves |
| [hotel/planning/housekeeping.py](../hotel/planning/housekeeping.py) | 151 | cleaning: tiers, EDF, 4-hour forecast |
| [hotel/planning/repairs.py](../hotel/planning/repairs.py) | 33 | repairs |
| [hotel/planning/replies.py](../hotel/planning/replies.py) | 57 | replies (incl. the outcome of a room-change request) |
| [hotel/guards.py](../hotel/guards.py) | 164 | the safety net (incl. the two move causes) |
| [hotel/executor.py](../hotel/executor.py) | 231 | sending, result handling |
| [hotel/decision_log.py](../hotel/decision_log.py) | 76 | JSONL logs |
| **Project** | | |
| [pyproject.toml](../pyproject.toml) | | ruff, mypy, pytest settings |
| [requirements.txt](../requirements.txt) | | pinned dependencies |
| [scripts/check.ps1](../scripts/check.ps1) | | all quality gates in one command |
| [.env.example](../.env.example) | | settings template (real keys go in `.env`, never committed) |
| **Tools (exploration, not part of the program)** | | |
| [tools/probe.py](../tools/probe.py) | | call every endpoint, watch a day |
| [tools/edge_probe.py](../tools/edge_probe.py) | | edge-case requests |
| [tools/cluster_responses.py](../tools/cluster_responses.py) | | group recorded responses |
| [postman/](../postman) | | Postman collection and environment template |
| **Docs** | | |
| [docs/01-design-notes.md](01-design-notes.md) | | first design, practice-day findings |
| [docs/02-api-catalog.md](02-api-catalog.md) | | edge-probe catalog |
| [docs/03-response-clusters.md](03-response-clusters.md) | | every API input and response |
| [docs/04-architecture.md](04-architecture.md) | | architecture summary and next steps |
| docs/05-code-guide.md | | this guide |
