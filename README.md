# Gmail job-application follow-up bot

Follows up on job applications nobody has replied to, using a different one-line message
each time, and keeps going until a real person replies.

## Setup (once)
1. Put your downloaded OAuth file in this folder, named `credentials.json`.
2. `pip install -r requirements.txt`
3. Review `config.json` (name, title, link, labels) and `templates.json` (wordings).
   Run `python followup.py --preview` to see sample emails and every wording.
4. Offline checks: `python tests/test_logic.py && python tests/test_messages.py`

## Run
    python followup.py                # dry run (no sends/drafts; may initialize Gmail label and local state)
    python followup.py --mode auto    # first 5 follow-ups become DRAFTS, then auto-send
    python followup.py --mode draft   # drafts only
    python followup.py --mode send    # always send

First real run opens a browser to authorize Gmail (creates `token.json`).
Before publishing a copy of this project, revoke any OAuth token or client secret
that has been exposed, and ensure credentials, tokens, state, overrides, and
personal email samples are not included.

## Daily automation (Linux, weekdays 10:00)
    crontab -e
    0 10 * * 1-5 cd /path/to/followup-bot && python3 followup.py --mode auto >> log.txt 2>&1

## Who gets a follow-up
Only threads **you started**, labeled `outbound` or `warm leads` (the mailbox names are
`d. 𝐎𝐮𝐭𝐛𝐨𝐮𝐧𝐝 ✉` and `c. 𝐖𝐚𝐫𝐦 𝐋𝐞𝐚𝐝𝐬`; matching ignores bold styling and the letter prefix),
or unlabeled with one recipient (max 3) that look like an application (keywords in
`unlabeled_keywords`), started within the lookback window.

Never, on that thread: `𝐚. 𝐈𝐧𝐭𝐞𝐫𝐯𝐢𝐞𝐰𝐬` (including Pending and Scheduled),
any `scheduled` label (`d. Leads/iii. Leads - ❌Scheduled`), `z. Others/ii. Rejections`,
outbound `<dead>` / `<Future>`, and `followup-stop`. An interview or scheduled label
wins even if the thread is also a warm lead.

## When it stops
- A **human** replies on a cold thread (any answer, including "no thanks"). That thread is
  removed from the queue, and other cold threads to the same person stop too.
  **Warm leads are the exception:** a reply does not stop them, so they still get a follow-up.
- Auto-replies, out-of-office, and "noreply" application receipts do NOT count as a reply.
- The email **bounces** (invalid address), including on a warm lead.
- You add `followup-stop`, or move the thread to interviews, scheduled, or rejections.
Otherwise it never stops: after follow-up 7 it continues with new messages (`max_cycles: 0`).
Set `max_cycles` to a number if you ever want a cap.

## Messages: never broken
- Greeting is `Hi Sarah,` only when the recipient's display name is a clean first name
  ("Khan, Sarah" and "Dr. Ahmed Raza" are handled). Anything uncertain (HR Team, Careers,
  email-only, several recipients) becomes `Hello,`. Company name is never used.
- Exact names: put them in `overrides.json`, e.g. `{"hr@acme.com": "Sarah"}`; use `""` to force `Hello,`.
- Every email is checked before it is drafted or sent (valid greeting, no `[ ] { }`, "Best regards,"
  on its own line). A failing email is skipped and printed as SKIPPED; it is never sent.
- Sent as plain text + HTML, so "Best regards," and the signature are on separate lines everywhere.
- 7 steps x 6 wordings x 6 closers = 252 different messages per thread before any repeat;
  a wording is never reused on the same thread until the pool for that step is used up.

## Schedule
3 or 4 days after the last message in the thread (varies per thread), weekdays only,
up to the configured per-run limit (75 by default), with a short random pause between sends.

## Trial mode
With `--mode auto`, the first `trial_drafts` (5) follow-ups are Gmail drafts. Review and send
them yourself; no second draft is created for a thread while one is waiting. Then it auto-sends.

## Files
`followup.py` Gmail + main loop | `logic.py` who/when rules | `messages.py` names + emails + safety check
`templates.json` wordings | `config.json` settings | `overrides.json` manual names | `state.json` created at runtime

See [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) for architecture, runtime flow, and contributor notes.
