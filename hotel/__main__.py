"""Command line entry point: `python -m hotel`.

Start a hotel day on the interview page first (or start this first: it waits for the day).
"""

from __future__ import annotations

import argparse
import asyncio
import logging

from rich.logging import RichHandler

from hotel.main import HotelRunner
from hotel.settings import Settings


def main() -> None:
    """Parse arguments, set up logging and run one hotel day."""
    parser = argparse.ArgumentParser(description="Run the hotel for one day.")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    args = parser.parse_args()  # command line options
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(show_path=False, show_time=False, markup=False)],
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is too much
    runner = HotelRunner(Settings.load())  # rules-only reader until the LLM reader is added
    logging.getLogger("hotel").info("decision log: %s", runner.decisions.run_dir)
    try:
        asyncio.run(runner.run())
    except KeyboardInterrupt:
        logging.getLogger("hotel").info("stopped by user")


if __name__ == "__main__":
    main()
