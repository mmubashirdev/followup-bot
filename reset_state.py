#!/usr/bin/env python3
"""Utility to clean up state.json before a fresh re-scan.

Usage:
  python reset_state.py                 # clear pending_ts only (safest)
  python reset_state.py --full          # also reset count/used per thread (full re-scan)
  python reset_state.py --dry-run       # show what would change, don't write

What it preserves no matter what:
  - stopped entries (bounced addresses, human replies, manual stop)
  - stopped_reason, stopped_ts, recipients, repliers (needed for cross-thread dedup)

What --full resets (in addition to pending_ts):
  - count      (follow-up step counter — bot restarts from step 1)
  - used       (wording rotation history)
  - last_sent_ts
"""

import argparse, json, os, shutil, time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "state.json")


def _write_private_file(path, content):
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
    except OSError:
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def reset_state(full=False, dry_run=False):
    if not os.path.exists(STATE_PATH):
        print("[reset] state.json not found — nothing to do.")
        return

    with open(STATE_PATH, encoding="utf-8") as f:
        state = json.load(f)

    threads = state.get("threads", {})
    total = len(threads)
    pending_cleared = 0
    full_reset = 0
    stopped_preserved = 0

    new_threads = {}
    for tid, entry in threads.items():
        if entry.get("stopped"):
            # Always preserve stopped entries — they carry bounce/reply/dedup data.
            stopped_preserved += 1
            new_threads[tid] = entry
            continue

        new_entry = dict(entry)

        if new_entry.pop("pending_ts", None) is not None:
            pending_cleared += 1

        if full:
            # Wipe progress so bot treats thread as never-followed-up.
            removed = []
            for key in ("count", "used", "last_sent_ts"):
                if key in new_entry:
                    new_entry.pop(key)
                    removed.append(key)
            if removed:
                full_reset += 1

        new_threads[tid] = new_entry

    # Also reset drafts_created counter so auto-mode trial tracking restarts.
    old_drafts_created = state.get("meta", {}).get("drafts_created", 0)
    if full:
        state.setdefault("meta", {})["drafts_created"] = 0

    print(f"[reset] Threads in state: {total}")
    print(f"[reset]   stopped (preserved): {stopped_preserved}")
    print(f"[reset]   pending_ts cleared: {pending_cleared}")
    if full:
        print(f"[reset]   count/used/last_sent_ts reset: {full_reset}")
        print(f"[reset]   drafts_created reset: {old_drafts_created} -> 0")

    if dry_run:
        print("[reset] Dry run — no changes written.")
        return

    # Backup before writing.
    backup = STATE_PATH + f".bak.{int(time.time())}"
    shutil.copy2(STATE_PATH, backup)
    print(f"[reset] Backup saved to {os.path.basename(backup)}")

    state["threads"] = new_threads
    tmp = STATE_PATH + ".tmp"
    _write_private_file(tmp, json.dumps(state, indent=2))
    os.replace(tmp, STATE_PATH)
    print("[reset] state.json updated.")
    if full:
        print("[reset] Done. Run 'python followup.py --mode draft' (or --mode send) for a clean re-scan.")
    else:
        print("[reset] Done. Stale pending_ts flags cleared. Run 'python followup.py --mode send' to process eligible threads.")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Clean up state.json before a fresh followup-bot re-scan.")
    ap.add_argument("--full", action="store_true",
                    help="Also reset count/used/last_sent_ts so the bot treats every thread as new (restarts from follow-up step 1).")
    ap.add_argument("--dry-run", action="store_true",
                    help="Show what would change without writing anything.")
    args = ap.parse_args()
    reset_state(full=args.full, dry_run=args.dry_run)
