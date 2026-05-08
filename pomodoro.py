"""
pomodoro.py — A terminal Pomodoro timer that logs your work to CSV.

USAGE:
    python pomodoro.py                               # Start a new session
    python pomodoro.py --summary                     # Show today's summary
    python pomodoro.py --summary --date 2026-05-01   # Show a specific day

HOW IT WORKS:
    1. You're prompted to name your task before each session starts.
    2. A 25-minute countdown runs in the terminal, refreshing in place.
    3. When the session ends, macOS sends a notification and the terminal bell rings.
    4. The session is appended to ~/pomodoro_log.csv — never overwritten.
    5. After every 4 pomodoros, you're offered a long break.
    6. Press Ctrl+C at any time — the partial session is still logged honestly.
    7. Press 'p' during a session to pause/resume.

LOG FORMAT (~/pomodoro_log.csv):
    date,start_time,end_time,duration_mins,task,status
    2026-05-07,09:00,09:25,25,Writing tests,completed
    2026-05-07,09:30,09:41,11,Code review,interrupted
"""

import argparse
import csv
import os
import select
import subprocess
import sys
import termios
import threading
import time
import tty
from datetime import datetime, date
from pathlib import Path

# ── Constants ─────────────────────────────────────────────────────────────────

LOG_FILE = Path.home() / "pomodoro_log.csv"

WORK_MINS = 25
SHORT_BREAK_MINS = 5
LONG_BREAK_MINS = 20
POMODOROS_BEFORE_LONG_BREAK = 4


# ── Logging ───────────────────────────────────────────────────────────────────

def ensure_log_exists():
    """Create the CSV with a header row if it doesn't exist yet.
    We check existence rather than always writing the header so that
    appending new rows to an existing log doesn't duplicate it."""
    if not LOG_FILE.exists():
        with open(LOG_FILE, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["date", "start_time", "end_time", "duration_mins", "task", "status"])


def log_session(start: datetime, end: datetime, task: str, status: str):
    """Append one completed (or interrupted) session to the CSV.
    Duration is floored to whole minutes — a 24m 58s session counts as 24m,
    which keeps the log honest rather than rounding up partial effort."""
    duration_mins = int((end - start).total_seconds() // 60)
    with open(LOG_FILE, "a", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([
            start.strftime("%Y-%m-%d"),
            start.strftime("%H:%M"),
            end.strftime("%H:%M"),
            duration_mins,
            task,
            status,
        ])


# ── Notifications ─────────────────────────────────────────────────────────────

def notify(title: str, message: str):
    """Send a macOS notification via osascript and ring the terminal bell.
    The bell is a belt-and-suspenders fallback for when notifications are silenced."""
    print("\a", end="", flush=True)  # terminal bell
    subprocess.run(
        ["osascript", "-e", f'display notification "{message}" with title "{title}"'],
        check=False,  # don't crash the timer if notifications are blocked in System Settings
    )


# ── Keyboard listener (non-blocking) ─────────────────────────────────────────

# We want to detect 'p' (pause/resume) without requiring the user to press Enter.
# The approach: a background thread reads single characters in raw terminal mode.
# A threading.Event acts as the shared pause flag — cleaner than polling a global bool.

_pause_event = threading.Event()    # set = paused, clear = running
_stop_listener = threading.Event()  # signals the listener thread to exit


def _key_listener():
    """Background thread: reads single keypresses in raw mode.
    Raw mode disables line buffering so characters arrive immediately.
    We restore the original terminal settings in the finally block so the
    shell isn't left in a broken state after the program exits."""
    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        while not _stop_listener.is_set():
            # select() with a short timeout lets us check _stop_listener
            # periodically without blocking forever waiting for a keypress.
            readable, _, _ = select.select([sys.stdin], [], [], 0.1)
            if readable:
                ch = sys.stdin.read(1)
                if ch.lower() == "p":
                    if _pause_event.is_set():
                        _pause_event.clear()   # resume
                    else:
                        _pause_event.set()     # pause
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def start_key_listener():
    t = threading.Thread(target=_key_listener, daemon=True)
    t.start()
    return t


def stop_key_listener():
    _stop_listener.set()
    _pause_event.clear()
    _stop_listener.clear()  # reset for the next session


# ── Countdown ─────────────────────────────────────────────────────────────────

def run_countdown(label: str, total_seconds: int) -> int:
    """Count down from total_seconds, printing a live-updating single line.
    Returns the number of seconds actually elapsed.
    Pause works by freezing the elapsed counter — the clock stops, the display updates."""
    start_key_listener()
    elapsed = 0

    try:
        while elapsed < total_seconds:
            remaining = total_seconds - elapsed
            mins, secs = divmod(remaining, 60)

            if _pause_event.is_set():
                print(f"\r  {label} | ⏸  PAUSED | Time remaining: {mins:02d}:{secs:02d}   ", end="", flush=True)
                time.sleep(0.5)
                continue  # don't increment elapsed while paused

            print(f"\r  {label} | Time remaining: {mins:02d}:{secs:02d}   ", end="", flush=True)
            time.sleep(1)
            elapsed += 1

    except KeyboardInterrupt:
        # Don't handle the interrupt here — propagate it up so the session
        # runner can log the partial session before exiting.
        raise

    finally:
        stop_key_listener()
        print()  # move past the \r line before printing anything else

    return elapsed


# ── Session runner ────────────────────────────────────────────────────────────

def prompt_task() -> str:
    """Ask what the user is working on. Re-prompt on blank input.
    Naming your work before you start it is half the point of this tool —
    it forces a moment of intention. Don't let an accidental Enter skip it."""
    while True:
        task = input("\n  What are you working on? ").strip()
        if task:
            return task
        print("  Please enter a task name to continue.")


def run_session(pomodoro_number: int):
    """Prompt, count down, log, and notify for one full work session."""
    task = prompt_task()
    start = datetime.now()

    label = f"Pomodoro {pomodoro_number} | {task}"
    print(f"\n  Starting {WORK_MINS}-minute session. 'p' to pause, Ctrl+C to stop.\n")

    try:
        elapsed = run_countdown(label, WORK_MINS * 60)
        end = datetime.now()
        log_session(start, end, task, "completed")
        notify("Pomodoro complete!", f'"{task}" — nice work. Take a break.')
        print(f"  ✓ Session complete. Logged to {LOG_FILE.name}.\n")

    except KeyboardInterrupt:
        end = datetime.now()
        log_session(start, end, task, "interrupted")
        mins_elapsed = int((end - start).total_seconds() // 60)
        print(f"\n\n  ✗ Session interrupted — {mins_elapsed}m logged.\n")
        raise  # let main() decide whether to exit or continue


def run_break(minutes: int, label: str):
    """Run a break countdown. Breaks aren't logged — only focus time counts."""
    print(f"\n  {label} — {minutes} minutes. Ctrl+C to skip.\n")
    try:
        run_countdown(label, minutes * 60)
        print("  Break over. Back to it.\n")
    except KeyboardInterrupt:
        print("\n  Break skipped.\n")


# ── Summary ───────────────────────────────────────────────────────────────────

def print_summary(target_date: date):
    """Read the log file and print a formatted report for the given date.
    We read the whole CSV every time — the file will never be large enough
    to make this slow, and it keeps the code simple and auditable."""
    if not LOG_FILE.exists():
        print("  No log file found. Complete a session first.")
        return

    date_str = target_date.strftime("%Y-%m-%d")
    rows = []

    with open(LOG_FILE, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row["date"] == date_str:
                rows.append(row)

    if not rows:
        print(f"  No sessions found for {date_str}.")
        return

    header_date = target_date.strftime("%B %-d %Y")
    width = 44
    print(f"\n── {header_date} {'─' * (width - len(header_date) - 3)}")

    total_mins = 0
    for i, row in enumerate(rows, 1):
        status_icon = "✓" if row["status"] == "completed" else "✗"
        interrupted = " interrupted" if row["status"] == "interrupted" else ""
        task = row["task"][:24].ljust(24)
        mins = row["duration_mins"].rjust(3)
        print(f"  {i:>2}. {row['start_time']} → {row['end_time']}  {task}  {mins}m  {status_icon}{interrupted}")
        total_mins += int(row["duration_mins"])

    session_word = "session" if len(rows) == 1 else "sessions"
    print(f"\n  Total focus time: {total_mins} minutes across {len(rows)} {session_word}")
    print(f"{'─' * width}\n")


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Terminal Pomodoro timer")
    parser.add_argument("--summary", action="store_true", help="Print a summary report")
    parser.add_argument("--date", type=str, default=None, help="Date for summary: YYYY-MM-DD (default: today)")
    args = parser.parse_args()

    if args.summary:
        target = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else date.today()
        print_summary(target)
        return

    # ── Timer mode ────────────────────────────────────────────────────────────
    ensure_log_exists()
    pomodoro_count = 0

    print("\n  🍅 Pomodoro Timer  —  Ctrl+C at any time to stop.\n")

    while True:
        pomodoro_count += 1

        try:
            run_session(pomodoro_count)
        except KeyboardInterrupt:
            print("  Exiting. Good work today.\n")
            sys.exit(0)

        # Every 4 pomodoros, offer a long break instead of a short one
        if pomodoro_count % POMODOROS_BEFORE_LONG_BREAK == 0:
            answer = input(f"  {POMODOROS_BEFORE_LONG_BREAK} pomodoros done! Long break? (y/n): ").strip().lower()
            if answer == "y":
                run_break(LONG_BREAK_MINS, "Long break")
            else:
                print("  Skipping long break.\n")
        else:
            answer = input("  Short break? (y/n): ").strip().lower()
            if answer == "y":
                run_break(SHORT_BREAK_MINS, "Short break")
            else:
                print("  No break — straight into the next one.\n")


if __name__ == "__main__":
    main()
