# Hotel autopilot (Azzurro interview task)

A program that runs a pretend 20-room hotel through its API: assigns rooms, schedules cleaning and repairs,
answers guest messages and handles a mid-day incident notice.

- **Start here — code guide with figures and reading order:** [docs/05-code-guide.md](docs/05-code-guide.md)
- Architecture: [docs/04-architecture.md](docs/04-architecture.md)
- API behaviour (every input and response seen): [docs/03-response-clusters.md](docs/03-response-clusters.md)
- Design notes and practice-day findings: [docs/01-design-notes.md](docs/01-design-notes.md)

## Setup (Windows, Python 3.12)

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env      # then put HOTEL_KEY (and LLM_API_KEY) in .env
```

TLS uses the `certifi` CA bundle (the Windows store on the dev machine has an expired root).

## Run a day

Start a practice day on the interview page, then:

```powershell
.\.venv\Scripts\python -m hotel
```

The program waits for a day to start if none is running, runs until 22:00 hotel time, then stops.
Every decision is written to `logs/<run>/decisions.jsonl` and every API call to `logs/<run>/api.jsonl`.

## Quality checks

```powershell
.\scripts\check.ps1     # ruff format + ruff lint (PEP 8, docstrings) + mypy --strict + pytest
```

## Exploring the API

```powershell
python tools/probe.py snapshot          # status, rooms, bookings, all events -> observations/<time>/
python tools/probe.py watch             # follow the day live and record everything
python tools/edge_probe.py --safe       # edge-case requests that change nothing
python tools/cluster_responses.py       # group every recorded response
```

Postman: import `postman/hotel.postman_collection.json` and `postman/hotel.postman_environment.example.json`.
