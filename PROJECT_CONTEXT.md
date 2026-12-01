# Project context

## Purpose

This is a local Python command-line tool that reviews a Gmail mailbox for
follow-ups to job applications and creates drafts or sends messages. It is not a
web service. Gmail API access is authorized through an installed-app OAuth flow.

## Architecture

- `followup.py` is the entry point and orchestration layer. It loads settings,
  obtains Gmail access, discovers and fetches candidate threads, applies
  decisions, builds messages, and creates drafts or sends.
- `logic.py` contains pure eligibility, timing, label matching, reply handling,
  and recipient de-duplication rules. Keep Gmail I/O out of this module.
- `messages.py` selects a message variant, derives a conservative greeting,
  builds plain-text and HTML bodies, and validates the final plain-text message
  before any Gmail mutation.
- `config.json` contains non-secret behavior defaults. `.env` can override
  identity/signature values and selected paths/limits; `.env.example` documents
  the supported variables.
- `templates.json` contains seven ordered follow-up steps, their wording
  variants, and optional closers. The decision logic expects exactly seven
  steps.
- `overrides.json` optionally maps recipient addresses to greeting names;
  `overrides.example.json` shows the shape without real recipient data.
- `state.json` is created at runtime. It tracks per-thread progress and stops,
  pending drafts, message variants already used, and daily counts.
- `tests/` contains offline assertion-based tests and `fake_gmail.py`, an
  in-memory Gmail API substitute used to exercise the application flow without
  network access.

## Runtime flow

1. Load configuration, templates, local state, and optional name overrides.
2. Authenticate with Gmail when a service is not injected by a test. Gmail
   authorization uses the `gmail.modify` scope.
3. Discover threads using configured labels, qualifying unlabeled sent-mail
   searches, and previously tracked active threads.
4. Fetch candidate threads and keep only threads started by the mailbox owner.
   Classify messages from others as human replies, automated replies, or
   bounces. Apply labels, lookback, recipient, reply, and timing rules.
5. De-duplicate active work by recipient, prioritizing the oldest due threads.
   Mutating modes fetch each thread again before acting to catch changes since
   the initial scan.
6. Build and validate a message, then either create a Gmail draft or send it.
   Persist progress and daily counts to the local state file.

The default CLI mode is `dry`: it does not send or create drafts, but still
connects to Gmail and can initialize the configured active label or update
local state. `draft` only creates drafts, `send` sends immediately, and `auto`
creates the configured number of trial drafts before sending subsequent
follow-ups. Trial progress is persisted in `state.json`.

## Eligibility and stop rules

- Only threads started by the account owner are eligible.
- Included labels are configurable. Unlabeled threads can optionally qualify
  via subject keywords, a recipient-count limit, and the configured search and
  lookback windows.
- Excluded labels and the explicit stop label take precedence over inclusion.
- A human reply stops a cold thread and suppresses other cold threads to the
  same recipient. Configured warm-lead labels are an exception and can continue
  after a human reply.
- Automated replies do not count as human replies. Bounces stop follow-ups.
- Follow-up intervals are stable per thread/step within the configured day
  range. Weekends, per-day limits, per-run limits, and send jitter are
  configurable.
- A zero `max_cycles` means there is no cycle cap. The default configuration
  currently sets both daily and per-run limits to 75.

## Working on the project

Run commands from the project root. Install dependencies with
`pip install -r requirements.txt`. The documented focused checks are:

```sh
python tests/test_logic.py
python tests/test_messages.py
```

Additional offline scripts cover candidate discovery, daily limits, and a
multi-day simulated run:

```sh
python tests/test_candidate_ids.py
python tests/test_daily_cap.py
python tests/test_simulation.py
```

Use the fake Gmail service and injected clock/state file in tests; do not make
live Gmail calls to validate business logic. Keep changes to `logic.py`
independently testable, update directly affected tests/docs, and preserve the
pre-send re-fetch and message-validation steps when changing send behavior.

## Data handling and publication

OAuth credentials, OAuth tokens, mailbox state, recipient-name overrides,
environment files, and logs are local/private data. `.gitignore` excludes the expected credential, token, state, override,
environment, log, generated email-sample, and virtual environment paths. Before
publishing, verify that no such files are tracked or included in an upload;
ignore rules do not remove files already tracked or protect a manually uploaded
archive. Revoke any previously exposed OAuth token and rotate exposed OAuth
client credentials before publication. Use the example files as templates and
never include live Gmail data or OAuth material in commits or test fixtures.
