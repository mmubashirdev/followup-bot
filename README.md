# Gmail Job-Application Follow-up Bot

A local Python tool that helps you keep track of job-application follow-ups in
Gmail. It finds eligible conversations, waits for a configurable interval, and
creates a personalized reply draft or sends it for you. Replies, bounces,
labels, and per-recipient limits help keep follow-ups relevant and under your
control.

The project is also a practical example of building a small Gmail automation
with explicit eligibility rules, offline tests, message validation, and
conservative defaults.

> **Important:** This tool can send email from your Gmail account. Start with
> the default dry run, review the output, and use draft mode before enabling
> automatic sending. Only use it with an account you control and in accordance
> with Gmail policies and applicable laws.

## What it does

- Finds threads you started that match configured Gmail labels, or optionally
  unlabeled messages that look like job applications.
- Waits a stable, configurable number of days between follow-ups and skips
  weekends by default.
- Stops cold-thread follow-ups after a human reply, a bounce, or an excluded
  label. Warm-lead labels can be configured to continue after a reply.
- Avoids following up on multiple active threads to the same recipient.
- Builds plain-text and HTML replies in the original Gmail conversation.
- Chooses a cautious greeting, validates the completed message, and supports
  drafts, direct sends, or a draft-first trial mode.
- Stores progress locally so it can avoid repeating wording and respect daily
  limits across runs.

It is a local command-line app, not a hosted service. Gmail API access uses the
`gmail.modify` OAuth scope so the app can read conversations, create drafts,
send messages, and apply labels.

## Requirements

- Python 3
- A Gmail account
- A Google Cloud project with the Gmail API enabled
- A Desktop OAuth client for that project

## Set up

### 1. Get the project

```sh
git clone https://github.com/mmubashirdev/followup-bot.git
cd followup-bot
```

You can also download the source archive from GitHub.

### 2. Create a Python environment and install dependencies

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

On Windows PowerShell, activate the environment with:

```powershell
.\.venv\Scripts\Activate.ps1
```

### 3. Set up Gmail OAuth

1. In Google Cloud Console, create or select a project and enable the **Gmail
   API**.
2. Configure the OAuth consent screen. If the app is in testing mode, add your
   Google account as a test user.
3. Create an OAuth client ID for a **Desktop app** and download its JSON file.
4. Put the downloaded file in the project root and name it
   `credentials.json`.

If there is no valid token yet, the first non-dry run opens a browser so you can
authorize access. The resulting `token.json` is saved locally and reused on
later runs. **Do not commit, upload, or share `credentials.json`, `token.json`,
or `.env`.** They are ignored by Git but are not encrypted; `.gitignore` does
not protect files in manual uploads or files that were already tracked.

### 4. Personalize the bot

Review [`config.json`](config.json) and [`templates.json`](templates.json).
Set your name and other signature fields in `config.json`, or copy
[`.env.example`](.env.example) to `.env` and set values there. Environment
values override matching identity/signature values in `config.json`.

```sh
cp .env.example .env
```

You can optionally create `overrides.json` from
[`overrides.example.json`](overrides.example.json) to set a recipient's greeting
name by email address. Use an empty string to force the generic `Hello,`
greeting.

## Run safely

Run commands from the project directory.

```sh
python followup.py
```

The default `dry` mode does not send email or create drafts. It still connects
to Gmail, may create the configured active label, and can update local state.
Use it to inspect which threads would be selected.

| Command | Behavior |
|---|---|
| `python followup.py` | Dry run; no email is sent or drafted. |
| `python followup.py --mode draft` | Create Gmail drafts for eligible follow-ups. |
| `python followup.py --mode auto` | Draft the first `trial_drafts` follow-ups (5 by default), then send later ones automatically. |
| `python followup.py --mode send` | Send eligible follow-ups immediately. |
| `python followup.py --mode send-drafts --trial 5` | Send the 5 oldest existing Gmail drafts as a test, with a 2–3 minute gap between each. |
| `python followup.py --mode send-drafts` | Send all existing Gmail drafts for pending threads, with a 2–3 minute gap between each. |
| `python followup.py --preview` | Print example messages and all configured wording variants. |

**Recommended first use:** run the dry mode, then `--mode draft`; inspect and
send drafts yourself. Use `--mode auto` or `--mode send` only after verifying
your labels, templates, signature, and limits. In auto mode, the trial count is
persisted in `state.json`, so it is not reset each time the command runs.

Optional controls:

```sh
python followup.py --mode draft --only recruiter@example.com
python followup.py --mode dry --limit 10
```

- `--only EMAIL` narrows the run to a recipient address and is useful for
  checking one conversation.
- `--limit N` caps the number of items processed in this run.
- `--force-gap` bypasses the normal follow-up delay; use only for testing.
- `--force-weekend` overrides the weekend skip.

## How recipient selection works

By default, the bot considers threads that:

1. Were started by your account.
2. Have one of the configured include labels (`outbound`, `warm leads`, and
   `warm lead` by default), **or** are unlabeled and match an application
   keyword in the subject.
3. Are within the configured search/lookback windows and are due for a
   follow-up.

For unlabeled threads, the default keywords are `application`, `apply`,
`applying`, `resume`, and `cv`, and the default maximum recipient count is 3.
The recipient limit applies to this unlabeled discovery path.

The bot skips excluded labels such as interviews, scheduled, rejections, dead,
and future, as well as the manual `followup-stop` label. Exclusions win even
when a thread also has an included label. Label matching tolerates nested Gmail
labels and common differences in capitalization, prefixes, and formatting.

### Stop and continue behavior

- A human reply stops a cold thread and prevents other cold threads to the same
  person from receiving follow-ups.
- Threads with a configured warm-lead label may continue after a human reply.
- Auto-replies and recognized application receipts are not treated as human
  replies.
- A bounce stops the thread, including warm leads.
- Adding `followup-stop` or an excluded label prevents further follow-ups.

## Timing and message behavior

The default delay is 3–4 days after the last message. It is stable for a given
thread and follow-up step. Weekends are skipped by default, and sending uses a
short random pause between messages.

There are seven message steps, each with six wording options and six optional
closers. A wording/closer combination is not reused within its step until that
step's options are exhausted. The default `max_cycles: 0` means the sequence
can continue indefinitely; set a positive value in `config.json` to cap the
number of cycles.

The greeting uses a clean first name when one can be identified with
confidence; otherwise, it uses `Hello,`. Before a draft or send, the bot checks
the message for malformed greetings, placeholders, and closing/signature
formatting. A message that fails validation is skipped.

## Configuration reference

Edit [`config.json`](config.json) to change the defaults.

| Setting | Default | Purpose |
|---|---:|---|
| `include_labels` | `outbound`, `warm leads`, `warm lead` | Labels that can qualify a thread. |
| `include_unlabeled_threads` | `true` | Allow keyword-matching unlabeled sent threads. |
| `unlabeled_keywords` | application/resume terms | Subject terms used to discover unlabeled threads. |
| `max_recipients` | `3` | Maximum recipients for the unlabeled discovery path. |
| `excluded_labels` | interview/scheduled/rejection/dead/future terms | Labels that always exclude a thread. |
| `continue_after_reply_labels` | warm-lead labels | Labels that allow follow-ups after a human reply. |
| `stop_label` | `followup-stop` | Add this Gmail label to stop a thread manually. |
| `gap_days_min`, `gap_days_max` | `3`, `4` | Follow-up delay range. |
| `start_lookback_days` | `90` | Age limit for starting to follow up on a new thread. |
| `search_window_days` | `90` | Gmail search window for discovering new threads. |
| `max_cycles` | `0` | Follow-up cycle cap; `0` means no cap. |
| `trial_drafts` | `5` | Number of initial auto-mode follow-ups to create as drafts. |
| `max_emails_per_day` | `75` | Daily processing cap for mutating modes. |
| `max_emails_per_run` | `75` | Per-run processing cap; `--limit` can override it. |
| `skip_weekends` | `true` | Skip runs on weekends unless overridden. |
| `scheduled_gap_seconds` | `[20, 30]` | Random pause range (seconds) between consecutive sends; keeps Gmail from seeing a burst of outgoing messages. Defaults to 20–30 seconds (~25–37 min for 75 emails). |

`.env` supports `MY_NAME`, `MY_TITLE`, `MY_LINK`, `MY_PHONE`, and `CLOSING`
overrides, optional daily-limit overrides, and optional paths for the OAuth
credentials, token, and state files. It can also supply OAuth client values via
`OAUTH_CLIENT_ID` and `OAUTH_CLIENT_SECRET`. These values are still plaintext
when stored in `.env`; keep the file local and private.

## Local data and privacy

The app stores OAuth credentials/tokens, thread progress, recipient addresses,
and optional greeting overrides on your machine. Runtime files such as
`credentials.json`, `token.json`, `.env`, `state.json`, and `overrides.json`
are excluded by [`.gitignore`](.gitignore). Keep backups private too. If a
credential or token is ever published, revoke the token and rotate exposed
OAuth client credentials.

The bot does not upload project data to a separate service; Gmail API requests
go directly to Google using your local OAuth authorization. The Google scope
allows modifying Gmail, so authorize only an account you intend to use with the
tool.

## Tests

The test suite uses a fake, in-memory Gmail service and does not send real
messages:

```sh
python tests/test_logic.py
python tests/test_messages.py
python tests/test_candidate_ids.py
python tests/test_daily_cap.py
python tests/test_simulation.py
```

`test_simulation.py` writes a generated `SIMULATION_REPORT.md`, which is
ignored by Git. It uses simulated conversations and is not required to run the
bot.

## Project layout

| File | Role |
|---|---|
| [`followup.py`](followup.py) | Gmail integration, CLI, orchestration, state and send/draft flow. |
| [`logic.py`](logic.py) | Pure eligibility, timing, label, reply, and de-duplication rules. |
| [`messages.py`](messages.py) | Greeting selection, message building, and final validation. |
| [`config.json`](config.json) | Runtime behavior and signature defaults. |
| [`templates.json`](templates.json) | Follow-up wording and closers. |
| [`tests/`](tests/) | Offline tests and fake Gmail service. |
| [`PROJECT_CONTEXT.md`](PROJECT_CONTEXT.md) | Architecture and contributor-oriented context. |

## Contributing and inspiration

Ideas for extending the project include improved reply classification,
additional mailbox providers, configurable message templates, and better
observability—while preserving conservative recipient selection and testable
decision logic. Keep real credentials, mailbox exports, and personal recipient
data out of issues, pull requests, fixtures, and commits.

See [`PROJECT_CONTEXT.md`](PROJECT_CONTEXT.md) before making architectural
changes. Changes to message selection or sending should have focused offline
tests.
