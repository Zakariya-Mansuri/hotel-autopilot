"""Hotel autopilot: runs a pretend 20-room hotel through its HTTP API.

Layers (each a sub-package):
    domain     rules from the brief, time parsing, the hotel clock
    api        HTTP client and typed results
    state      the program's own model of the hotel, built from events
    cognition  understanding text (rules now, LLM agents later)
    planning   pure functions that turn state into proposed actions
Top-level modules wire them together: guards, executor, decision_log, main.
"""
