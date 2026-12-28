#!/usr/bin/env python3
"""Gmail job-application follow-up bot. See README.md.

  python followup.py --preview        print every email wording and sample emails
  python followup.py                  dry run (default): shows what it would do
  python followup.py --mode draft     always create drafts
  python followup.py --mode send      always send
  python followup.py --mode auto      first N follow-ups as drafts (trial), then auto-send
"""
import argparse, base64, json, os, random, re, sys, time
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr

from logic import STEPS, decide, deduplicate_threads, reopen_warm_reply, _company_domain, continues_after_reply
from messages import build_message, choose, first_name, validate

HERE = os.path.dirname(os.path.abspath(__file__))
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
STATE_PATH = os.path.join(HERE, "state.json")
HEADERS = ["From", "To", "Cc", "Subject", "Message-ID", "References",
           "Auto-Submitted", "Precedence", "X-Autoreply", "X-Autorespond", "Return-Path"]


def load_dotenv(path=None):
    """Load simple KEY=VALUE pairs from .env without requiring external dependencies."""
    target = path or os.path.join(HERE, ".env")
    if not os.path.exists(target):
        return
    with open(target, encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'"):
                v = v[1:-1]
            os.environ.setdefault(k, v)


def apply_env_config(cfg):
    """Allow personal/secret settings in .env to override config.json safely."""
    out = dict(cfg)
    str_map = {
        "MY_NAME": "my_name",
        "MY_TITLE": "my_title",
        "MY_LINK": "my_link",
        "MY_PHONE": "my_phone",
        "CLOSING": "closing",
    }
    for env_key, cfg_key in str_map.items():
        if env_key in os.environ and os.environ[env_key] != "":
            out[cfg_key] = os.environ[env_key]
    for env_key, cfg_key in [("MAX_EMAILS_PER_DAY", "max_emails_per_day"),
                             ("MAX_EMAILS_PER_RUN", "max_emails_per_run")]:
        if os.environ.get(env_key, "").isdigit():
            out[cfg_key] = int(os.environ[env_key])
    # Reject any display name that contains a newline or carriage return.
    # Python's EmailMessage raises on CRLF in header values, but catching it
    # here produces a clearer error before any Gmail API call is made.
    my_name = out.get("my_name", "")
    if my_name and ("\n" in my_name or "\r" in my_name):
        raise ValueError(
            "my_name contains a newline character, which is not allowed in email headers. "
            "Check MY_NAME in .env or my_name in config.json."
        )
    return out


class RunLock:
    """Exclusive non-blocking lockfile so two instances cannot run simultaneously."""
    def __init__(self, path=None):
        self.path = path or os.path.join(HERE, ".followup.lock")
        self.fp = None

    def acquire(self):
        try:
            import fcntl
        except ImportError:
            return True
        self.fp = open(self.path, "w", encoding="utf-8")
        try:
            fcntl.flock(self.fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.fp.write(f"{os.getpid()}\n")
            self.fp.flush()
            return True
        except BlockingIOError:
            self.fp.close()
            self.fp = None
            return False

    def release(self):
        if self.fp is not None:
            try:
                import fcntl
                fcntl.flock(self.fp.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            finally:
                self.fp.close()
                self.fp = None
                try:
                    os.unlink(self.path)
                except OSError:
                    pass


def load_json(name, default=None):
    # Anchor to HERE: reject any name that contains a path separator or navigates
    # above the project root (e.g. "../../../etc/passwd").
    if os.path.basename(name) != name:
        raise ValueError(f"load_json: filename must not contain path components, got {name!r}")
    path = os.path.join(HERE, name)
    if not os.path.exists(path) and default is not None:
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_state(path=None):
    target = path or STATE_PATH
    if os.path.exists(target) and os.path.getsize(target) > 0:
        with open(target, encoding="utf-8") as f:
            st = json.load(f)
            st.setdefault("meta", {})
            st["meta"].setdefault("drafts_created", 0)
            st["meta"].setdefault("daily_sends", {})
            st.setdefault("threads", {})
            return st
    return {"meta": {"drafts_created": 0, "daily_sends": {}}, "threads": {}}


def _write_private_file(path, content):
    """Write text to path with owner-only permissions (0600) where supported."""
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


def save_state(state, path=None):
    target = path or STATE_PATH
    tmp = target + ".tmp"
    try:
        _write_private_file(tmp, json.dumps(state, indent=2))
        os.replace(tmp, target)
    except OSError as e:
        print(f"[warning] Could not save state: {e} — progress this run is not persisted.")


def _stop_entry(entry, info, ts, stopped_reason=None):
    """Build a stopped state entry preserving recipients/repliers for cross-thread dedup."""
    reason = stopped_reason
    if reason is None:
        if info.get("has_reply"):
            reason = "reply"
        elif info.get("bounced"):
            reason = "bounce"
    out = {**entry, "stopped": True, "stopped_ts": ts}
    if reason:
        out["stopped_reason"] = reason
    if info.get("recipients"):
        out["recipients"] = info["recipients"]
    if info.get("repliers"):
        out["repliers"] = info["repliers"]
    return out


def _enrich_stopped_entry(entry, info, ts):
    """Backfill incomplete historical stop records so cross-thread dedup/pruning work."""
    if not entry.get("stopped"):
        return entry, False
    out = dict(entry)
    changed = False
    if not out.get("stopped_ts"):
        out["stopped_ts"] = ts
        changed = True
    if not out.get("stopped_reason"):
        if info.get("has_reply"):
            out["stopped_reason"] = "reply"
            changed = True
        elif info.get("bounced"):
            out["stopped_reason"] = "bounce"
            changed = True
    if info.get("recipients") and not out.get("recipients"):
        out["recipients"] = info["recipients"]
        changed = True
    if info.get("repliers") and not out.get("repliers"):
        out["repliers"] = info["repliers"]
        changed = True
    return out, changed


def prune_state(state, cutoff_days=90, now_ts=None):
    """Remove threads that have been stopped for longer than cutoff_days to keep state.json lean."""
    now_ts = now_ts if now_ts is not None else time.time()
    cutoff = cutoff_days * 86400
    before = len(state["threads"])
    state["threads"] = {
        tid: entry for tid, entry in state["threads"].items()
        if not (entry.get("stopped") and (now_ts - entry.get("stopped_ts", entry.get("last_ts", now_ts))) > cutoff)
    }
    pruned = before - len(state["threads"])
    if pruned:
        print(f"[info] Pruned {pruned} old stopped thread(s) from state.")


def preview(cfg, tpl, overrides):
    print("=== SAMPLE EMAILS (greeting handling) ===\n")
    for to in ['Sarah Khan <sarah@acme.com>', '"Khan, Sarah" <sarah@acme.com>',
               'Dr. Ahmed Raza <ahmed@acme.com>', 'HR Team <hr@acme.com>', 'careers@acme.com']:
        text, _, _ = choose(0, "demo", 0, [], tpl["steps"], tpl["closers"])
        plain, _ = build_message(cfg, first_name(to, overrides), text)
        print(f"To: {to}\n{plain}\n{'-' * 50}")
    print("\n=== ALL WORDINGS ===")
    print("Closers (optional, appended to the line):", tpl["closers"])
    for i, st in enumerate(tpl["steps"]):
        print(f"\nStep {i + 1}: {st['theme']}")
        for l in st["lines"]:
            print(f"  - {l}")
    n = sum(len(s["lines"]) * len(tpl["closers"]) for s in tpl["steps"])
    print(f"\nUnique messages per thread before any repeats: {n}")


# ---------- Gmail helpers ----------
def _resolve_path(env_val, default_name):
    if not env_val:
        return os.path.join(HERE, default_name)
    return env_val if os.path.isabs(env_val) else os.path.join(HERE, env_val)


def get_service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    token_path = _resolve_path(os.environ.get("GOOGLE_TOKEN_FILE"), "token.json")
    creds = None
    if os.path.exists(token_path):
        creds = Credentials.from_authorized_user_file(token_path, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            cred_file = _resolve_path(os.environ.get("GOOGLE_CREDENTIALS_FILE"), "credentials.json")
            if not os.path.exists(cred_file):
                import glob
                matches = glob.glob(os.path.join(HERE, "client_secret*.json"))
                if matches:
                    cred_file = matches[0]
                    print(f"[info] No credentials.json found; using {os.path.basename(cred_file)} as the OAuth credential file. "
                          "Set GOOGLE_CREDENTIALS_FILE in .env to suppress this warning.")
            if os.path.exists(cred_file):
                flow = InstalledAppFlow.from_client_secrets_file(cred_file, SCOPES)
            elif os.environ.get("OAUTH_CLIENT_ID") and os.environ.get("OAUTH_CLIENT_SECRET"):
                client_cfg = {
                    "installed": {
                        "client_id": os.environ["OAUTH_CLIENT_ID"],
                        "client_secret": os.environ["OAUTH_CLIENT_SECRET"],
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": ["http://localhost"],
                    }
                }
                flow = InstalledAppFlow.from_client_config(client_cfg, SCOPES)
            else:
                raise FileNotFoundError(
                    "Missing Gmail OAuth credentials. Provide credentials.json "
                    "(or set GOOGLE_CREDENTIALS_FILE / OAUTH_CLIENT_ID + OAUTH_CLIENT_SECRET in .env)."
                )
            creds = flow.run_local_server(port=0)
        _write_private_file(token_path, creds.to_json())
    return build("gmail", "v1", credentials=creds)


class Labels:
    def __init__(self, svc):
        self.svc = svc
        items = svc.users().labels().list(userId="me").execute().get("labels", [])
        self.by_name = {l["name"]: l["id"] for l in items}
        self.by_id = {l["id"]: (l["name"], l.get("type", "user")) for l in items}

    def get_or_create(self, name):
        if name not in self.by_name:
            made = self.svc.users().labels().create(
                userId="me", body={"name": name}).execute()
            self.by_name[name] = made["id"]
            self.by_id[made["id"]] = (name, "user")
        return self.by_name[name]

    def find(self, wanted):
        import unicodedata
        wanted_clean = wanted.lower().strip()
        # 1. Exact name or last component
        for name, lid in self.by_name.items():
            n = name.lower().strip()
            last = n.split("/")[-1].strip()
            if n == wanted_clean or last == wanted_clean:
                return lid

        w_norm = unicodedata.normalize("NFKD", wanted_clean)
        w_clean = re.sub(r"[^\w\s/]", " ", w_norm)
        w_clean = re.sub(r"\s+", " ", w_clean).strip().lower()
        w_comp = re.sub(r"[^\w]", "", w_norm).lower()

        # 2. Check last component first (parent labels match before sublabels)
        for name, lid in self.by_name.items():
            last = name.split("/")[-1].strip()
            last_norm = unicodedata.normalize("NFKD", last)
            last_clean = re.sub(r"[^\w\s/]", " ", last_norm)
            last_clean = re.sub(r"\s+", " ", last_clean).strip().lower()
            last_comp = re.sub(r"[^\w]", "", last_norm).lower()
            if w_clean == last_clean or w_clean in last_clean or w_comp in last_comp:
                return lid

        # 3. Check full path
        for name, lid in self.by_name.items():
            n_norm = unicodedata.normalize("NFKD", name)
            n_clean = re.sub(r"[^\w\s/]", " ", n_norm)
            n_clean = re.sub(r"\s+", " ", n_clean).strip().lower()
            n_comp = re.sub(r"[^\w]", "", n_norm).lower()
            if w_clean in n_clean or w_comp in n_comp:
                return lid
        return None


def header(msg, name):
    for h in msg["payload"]["headers"]:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


NOREPLY = re.compile(r"^(no[-_.]?reply|do[-_.]?not[-_.]?reply|donotreply|mailer-daemon|postmaster)", re.I)


def classify(msg):
    """'bounce', 'auto' (auto-reply / out-of-office / ATS receipt) or 'human'."""
    sender = parseaddr(header(msg, "From"))[1].lower()
    local = sender.split("@")[0]
    subject = header(msg, "Subject").lower()
    if local in ("mailer-daemon", "postmaster") or subject.startswith(
            ("undeliverable", "delivery status notification", "mail delivery failed", "returned mail")):
        return "bounce"
    auto = header(msg, "Auto-Submitted").lower()
    if (auto and auto != "no") or header(msg, "X-Autoreply") or header(msg, "X-Autorespond") \
            or header(msg, "Precedence").lower() in ("bulk", "auto_reply", "junk") \
            or NOREPLY.match(local) \
            or subject.startswith((
                "automatic reply", "auto reply", "autoreply", "out of office",
                # ATS / applicant tracking system receipts — classify as "auto" so they
                # do NOT trigger the human-reply stop.
                "we received your application", "thank you for applying",
                "thank you for your application", "thanks for applying",
                "thanks for your application", "application received",
                "application confirmation", "your application has been",
                "we have received your", "confirmation of your application",
            )):
        return "auto"
    return "human"


def summarize(thread, labels, me, cfg):
    """Turn a Gmail thread into the plain dict that logic.decide() uses."""
    msgs = [m for m in thread["messages"] if "DRAFT" not in m.get("labelIds", [])]
    # A draft that also has TRASH label was deleted by the user — treat it as gone.
    has_draft = any(
        "DRAFT" in m.get("labelIds", []) and "TRASH" not in m.get("labelIds", [])
        for m in thread["messages"]
    )
    if not msgs:
        return None, has_draft
    first = msgs[0]
    sender = lambda m: parseaddr(header(m, "From"))[1].lower()
    if sender(first) != me:                      # thread started by someone else
        return None, has_draft
    theirs = []
    repliers = []
    for m in msgs:
        m_sender = sender(m)
        if m_sender != me:
            kind = classify(m)
            theirs.append(kind)
            if kind == "human" and m_sender:
                repliers.append(m_sender)
    ids = {i for m in msgs for i in m.get("labelIds", [])}
    names = [labels.by_id[i][0] for i in ids
             if i in labels.by_id and labels.by_id[i][1] == "user"]
    to = header(first, "To")
    recips = getaddresses([to, header(first, "Cc")])
    recip_emails = list(dict.fromkeys(
        a.lower().strip() for _, a in recips if a and a.lower().strip() != me
    ))
    replier_emails = list(dict.fromkeys(repliers))
    return {
        "thread_id": thread["id"],
        "subject": header(first, "Subject"),
        "snippet": first.get("snippet", ""),
        "user_labels": names,
        "has_reply": "human" in theirs,
        "bounced": "bounce" in theirs,
        "first_ts": int(first["internalDate"]) / 1000,
        "last_ts": int(msgs[-1]["internalDate"]) / 1000,
        "to_is_me": any(a.lower() == me for _, a in getaddresses([to])),
        "recipient_count": len([a for _, a in recips if a]),
        "recipients": recip_emails,
        "repliers": replier_emails,
        "_to": to,
        "_last_id": header(msgs[-1], "Message-ID"),
        "_refs": header(msgs[-1], "References"),
    }, has_draft


def build_raw(cfg, me, info, plain, body_html):
    subject = info["subject"]
    if not subject.lower().startswith("re:"):
        subject = "Re: " + subject
    em = EmailMessage()
    em["To"] = info["_to"]
    em["From"] = f'{cfg["my_name"]} <{me}>'
    em["Subject"] = subject
    if info["_last_id"]:
        em["In-Reply-To"] = info["_last_id"]
        em["References"] = (info["_refs"] + " " + info["_last_id"]).strip()
    em.set_content(plain)
    em.add_alternative(body_html, subtype="html")
    return base64.urlsafe_b64encode(em.as_bytes()).decode()


def fetch_thread(svc, tid, max_retries=5):
    for attempt in range(max_retries):
        try:
            return svc.users().threads().get(
                userId="me", id=tid, format="metadata", metadataHeaders=HEADERS).execute()
        except Exception as e:
            err_str = str(e).lower()
            if ("ratelimit" in err_str or "quota" in err_str or "429" in err_str) and attempt < max_retries - 1:
                time.sleep((2 ** attempt) * 2 + random.uniform(0.5, 2.0))
            else:
                raise


def candidate_ids(svc, labels, cfg, state, only=None):
    ids = set()
    queries = []
    if only:
        # Validate that --only looks like an email address before interpolating it
        # into the Gmail query string.  Spaces, quotes, parentheses, and other
        # Gmail search operators would let a crafted value change the query scope.
        only_clean = only.strip()
        if not re.fullmatch(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", only_clean):
            raise ValueError(
                f"--only value {only_clean!r} does not look like an email address. "
                "Provide a plain address such as recruiter@example.com."
            )
        # Restrict to sent mail to avoid picking up emails we *received* from that address.
        queries.append({"q": f"in:sent to:{only_clean}"})
    else:
        # Always keep tracking known in-progress threads from state.
        ids = {tid for tid, e in state["threads"].items() if not e.get("stopped")}
        window = cfg.get("search_window_days", 90)
        if cfg.get("include_unlabeled_threads", False):
            kws = cfg.get("unlabeled_keywords", [])
            if kws:
                # Strip each keyword to plain alphanumeric+hyphen so a rogue value in
                # config.json cannot inject Gmail search operators (parentheses, quotes,
                # label:, etc.).
                safe_kws = [re.sub(r"[^\w\-]", "", k) for k in kws if k]
                safe_kws = [k for k in safe_kws if k]
                if not safe_kws:
                    safe_kws = []
                # Search subject lines only — body/keyword matches across all sent mail
                # are far too broad (e.g. "engineer", "role") and make runs crawl.
                if safe_kws:
                    kw_expr = " OR ".join(safe_kws)
                    queries.append({"q": f"in:sent newer_than:{window}d subject:({kw_expr})"})
                else:
                    queries.append({"q": f"in:sent newer_than:{window}d"})
            else:
                queries.append({"q": f"in:sent newer_than:{window}d"})
        for name in cfg.get("include_labels", []):
            lid = labels.find(name)
            if lid:
                # Bound discovery by search window; active threads remain via state above.
                queries.append({"labelIds": [lid], "q": f"newer_than:{window}d"})
            else:
                print(f"[warning] Label '{name}' specified in include_labels was not found in Gmail.")
    for kw in queries:
        page = None
        while True:
            res = svc.users().threads().list(userId="me", pageToken=page, **kw).execute()
            ids.update(t["id"] for t in res.get("threads", []))
            page = res.get("nextPageToken")
            if not page:
                break
    return ids


def send_with_verify(svc, tid, msg, me, labels, cfg, pre_last_ts, pre_msg_count, sleep_fn, wait_sec=5):
    """Send message; if an exception occurs, wait briefly and verify with Gmail
    whether the message was already delivered before retrying."""
    def _delivered():
        try:
            check_thread = fetch_thread(svc, tid)
            msgs = [m for m in check_thread["messages"] if "DRAFT" not in m.get("labelIds", [])]
            if not msgs:
                return False
            last_from = parseaddr(header(msgs[-1], "From"))[1].lower()
            last_ts = int(msgs[-1]["internalDate"]) / 1000
            return last_from == me and (last_ts > pre_last_ts or len(msgs) > pre_msg_count)
        except Exception:
            return False

    try:
        svc.users().messages().send(userId="me", body=msg).execute()
        return True
    except Exception as first_err:
        print(f"[warning] Send error ({first_err}); waiting {wait_sec}s to check Gmail sync...")
        sleep_fn(wait_sec)
        if _delivered():
            print("[info] Verified in Gmail: message was already delivered; skipping retry.")
            return True
        err_str = str(first_err).lower()
        transient = any(k in err_str for k in (
            "timeout", "timed out", "reset", "broken pipe", "500", "502", "503", "504", "429", "ratelimit"
        ))
        if not transient:
            raise first_err
        print(f"[info] Not found in Gmail yet; waiting {wait_sec}s and retrying once...")
        sleep_fn(wait_sec)
        try:
            svc.users().messages().send(userId="me", body=msg).execute()
            return True
        except Exception as second_err:
            sleep_fn(wait_sec)
            if _delivered():
                print("[info] Verified in Gmail after retry error: message delivered.")
                return True
            raise second_err


def build_draft_map(svc):
    """Return a dict mapping threadId -> draft_id for all drafts in the mailbox.

    Fetches all pages of drafts().list(), then retrieves each draft's threadId
    using format='minimal' (which reliably populates message.threadId).
    """
    draft_ids = []
    page_token = None
    while True:
        kwargs = {"userId": "me", "maxResults": 500}
        if page_token:
            kwargs["pageToken"] = page_token
        result = svc.users().drafts().list(**kwargs).execute()
        for d in result.get("drafts", []):
            draft_ids.append(d["id"])
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    thread_to_draft = {}
    for draft_id in draft_ids:
        try:
            detail = svc.users().drafts().get(
                userId="me", id=draft_id, format="minimal").execute()
            tid = detail.get("message", {}).get("threadId")
            if tid and tid not in thread_to_draft:
                thread_to_draft[tid] = draft_id
        except Exception:
            continue
    return thread_to_draft


def send_drafts_mode(svc, state, cfg, state_file, trial, sleep_fn, time_fn, now_ts, labels=None):
    """Send existing Gmail drafts for pending threads.

    If state has threads with pending_ts, those are used (oldest first).
    If state has no pending entries (e.g. cleared by a failed run), falls back
    to sending every draft currently in the Gmail drafts folder directly.

    trial > 0  — send only the first *trial* drafts then stop (for testing).
    trial == 0 — send all.

    Between each send, waits a random interval drawn from scheduled_gap_seconds.
    State is updated after every send.
    """
    gap_range = cfg.get("scheduled_gap_seconds", cfg.get("jitter_seconds", [20, 30]))

    # Collect threads that the bot believes have an outstanding draft.
    pending_from_state = [
        (tid, entry)
        for tid, entry in state["threads"].items()
        if entry.get("pending_ts") and not entry.get("stopped")
    ]
    pending_from_state.sort(key=lambda x: x[1]["pending_ts"])

    print("[send-drafts] Building draft map from Gmail...")
    draft_map = build_draft_map(svc)
    print(f"[send-drafts] Found {len(draft_map)} draft(s) in Gmail.")

    if pending_from_state:
        # Normal path: state knows about these drafts.
        work = [(tid, entry, draft_map.get(tid)) for tid, entry in pending_from_state]
        total = len(work)
        source = "state"
    else:
        # Fallback: state was cleared but Gmail still has drafts — send them all.
        print("[send-drafts] No pending entries in state; sending all drafts found in Gmail.")
        work = [(tid, state["threads"].get(tid, {}), draft_id)
                for tid, draft_id in draft_map.items()]
        total = len(work)
        source = "gmail"

    limit = trial if trial > 0 else total
    print(f"[send-drafts] {total} draft(s) to send (source: {source}); "
          f"{'sending first ' + str(limit) if trial > 0 else 'sending all'}.")

    sent = 0
    for tid, entry, draft_id in work:
        if sent >= limit:
            print(f"[send-drafts] Trial limit of {limit} reached. "
                  f"Run again without --trial (or with a higher value) to send the rest.")
            break

        if draft_id is None:
            print(f"[send-drafts] No draft found in Gmail for thread {tid} — clearing pending_ts.")
            entry.pop("pending_ts", None)
            state["threads"][tid] = entry
            save_state(state, state_file)
            continue

        try:
            svc.users().drafts().send(userId="me", body={"id": draft_id}).execute()
        except Exception as e:
            print(f"[send-drafts] ERROR sending draft {draft_id} (thread {tid}): {e} — skipping.")
            continue

        entry["count"] = entry.get("count", 0) + 1
        entry["last_sent_ts"] = time_fn()
        entry.pop("pending_ts", None)
        state["threads"][tid] = entry
        save_state(state, state_file)
        sent += 1
        print(f"[send-drafts] Sent {sent}/{limit} — thread {tid}")

        if sent < limit:
            gap = random.uniform(*gap_range)
            print(f"[send-drafts] Waiting {gap:.0f}s before next send...")
            sleep_fn(gap)

    print(f"[send-drafts] Done. {sent} draft(s) sent.")


def main(cli_args=None, svc=None, clock=None, state_file=None, config=None):
    # Make progress visible immediately when stdout is piped (cron, `| head`, etc.).
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:
        pass

    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["dry", "draft", "send", "auto", "send-drafts"], default="dry")
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--force-weekend", action="store_true")
    ap.add_argument("--only", help="Filter by recipient email address for testing (e.g. --only recruiter@example.com)")
    ap.add_argument("--force-gap", action="store_true", help="Bypass the 3-day gap for immediate testing")
    ap.add_argument("--limit", type=int, default=0, help="Max follow-ups to send this run (overrides config). 0 = use config value.")
    ap.add_argument("--trial", type=int, default=0, help="With --mode send-drafts: send only the first N drafts as a test. 0 = send all.")
    ap.add_argument("--reset-daily-cap", action="store_true", help="Clear today's send count in state.json (use after deleting drafts/sent emails so the cap does not block the next run).")
    args = ap.parse_args(cli_args) if cli_args is not None else ap.parse_args()

    if config is None:
        load_dotenv()
        cfg = apply_env_config(load_json("config.json"))
    else:
        cfg = config
    if state_file is None and os.environ.get("STATE_FILE"):
        state_file = _resolve_path(os.environ.get("STATE_FILE"), "state.json")

    tpl = load_json("templates.json")
    overrides = {k.lower(): v for k, v in load_json("overrides.json", {}).items()}
    assert len(tpl["steps"]) == STEPS, f"templates.json must contain exactly {STEPS} steps"
    if args.preview:
        return preview(cfg, tpl, overrides)

    if svc is None and args.mode not in ("dry",):
        if not cfg.get("my_name", "").strip() or cfg.get("my_name", "").strip() == "Your Name":
            return print("[ERROR] Set MY_NAME in .env (or my_name in config.json) before drafting or sending.")

    if clock is not None:
        now = clock.now() if hasattr(clock, "now") else datetime.fromtimestamp(clock.time(), timezone.utc)
        time_fn = clock.time if hasattr(clock, "time") else now.timestamp
        sleep_fn = clock.sleep if hasattr(clock, "sleep") else (lambda s: None)
    else:
        # Local timezone so weekend skips and daily caps match the user's calendar day.
        now = datetime.now().astimezone()
        time_fn = time.time
        sleep_fn = time.sleep

    if cfg["skip_weekends"] and now.weekday() >= 5 and not args.force_weekend:
        return print("Weekend: skipping (use --force-weekend to override).")

    lock = None
    if svc is None and args.mode not in ("dry",):
        lock = RunLock()
        if not lock.acquire():
            return print("[ERROR] Another instance of followup.py is already running. Exiting to avoid duplicate emails.")

    try:
        if svc is None:
            try:
                svc = get_service()
            except Exception as e:
                return print(f"[ERROR] Could not connect to Gmail: {e}")
        labels = Labels(svc)
        me = svc.users().getProfile(userId="me").execute()["emailAddress"].lower()
        state = load_state(state_file)
        prune_state(state, now_ts=now.timestamp())   # keep state.json lean: drop stopped threads older than 90 days

        # --- send-drafts mode: send existing Gmail drafts for all pending threads ---
        if args.mode == "send-drafts":
            send_drafts_mode(
                svc=svc,
                state=state,
                cfg=cfg,
                state_file=state_file,
                trial=args.trial,
                sleep_fn=sleep_fn,
                time_fn=time_fn,
                now_ts=now.timestamp(),
                labels=labels,
            )
            return

        done_this_run = 0

        today_str = now.strftime("%Y-%m-%d")
        daily_sends = state["meta"].setdefault("daily_sends", {})
        sent_today = daily_sends.get(today_str, 0)
        daily_cap = cfg.get("max_emails_per_day", cfg.get("max_emails_per_run", 15))
        per_run_cap = args.limit if args.limit > 0 else cfg.get("max_emails_per_run", daily_cap)

        if getattr(args, "reset_daily_cap", False):
            if today_str in daily_sends:
                old = daily_sends.pop(today_str)
                save_state(state, state_file)
                print(f"[info] Daily cap for {today_str} reset (was {old}). You can now run --mode draft/send normally.")
            else:
                print(f"[info] No send count found for {today_str} — nothing to reset.")
            return

        if args.mode != "dry" and sent_today >= daily_cap:
            return print(f"Daily limit of {daily_cap} follow-ups already reached for today ({today_str}). Remaining backlog threads will wait for tomorrow.")

        tids = candidate_ids(svc, labels, cfg, state, only=args.only)
        decide_cfg = dict(cfg, gap_days_min=0, gap_days_max=0) if args.force_gap else cfg

        # In mutating modes, build a real Gmail draft map first so we can clear
        # pending_ts flags for threads whose drafts were deleted manually.  Without
        # this the scan loop sees has_draft=False but entry["pending_ts"] still set,
        # and in send mode the pre-send re-fetch sees has_draft=False too — but the
        # original scan already marked the thread as "waiting for review" and skipped
        # it.  Clearing stale pending_ts before the scan ensures those threads are
        # treated as fresh candidates.
        draft_map: dict = {}
        if args.mode != "dry":
            print("[info] Building draft map from Gmail...")
            draft_map = build_draft_map(svc)
            print(f"[info] Found {len(draft_map)} draft(s) in Gmail.")
            stale = 0
            for _tid, _entry in list(state["threads"].items()):
                if _entry.get("pending_ts") and not _entry.get("stopped") and _tid not in draft_map:
                    _entry.pop("pending_ts", None)
                    state["threads"][_tid] = _entry
                    stale += 1
            if stale:
                print(f"[info] Cleared stale pending_ts for {stale} thread(s) whose drafts no longer exist in Gmail.")
                save_state(state, state_file)

        scanned = []
        tid_list = list(tids)
        total_tids = len(tid_list)
        print(f"[info] Scanning {total_tids} candidate thread(s)...")

        for idx, tid in enumerate(tid_list, 1):
            if total_tids >= 20 and (idx == 1 or idx % 25 == 0 or idx == total_tids):
                print(f"[info] Scanned {idx}/{total_tids} threads...")
            try:
                thread = fetch_thread(svc, tid)
            except Exception as e:
                print(f"[warning] Failed to fetch thread {tid}: {e} — skipping.")
                continue
            info, has_draft = summarize(thread, labels, me, cfg)
            if info is None:
                # Thread has no sent messages (draft-only or all messages trashed).
                # If we have a pending_ts for it, the draft was deleted without sending — clear the flag.
                entry = state["threads"].get(tid, {})
                if entry.get("pending_ts"):
                    entry.pop("pending_ts", None)
                    state["threads"][tid] = entry
                    save_state(state, state_file)
                continue
            if args.only:
                target_norm = args.only.lower().replace(".", "").strip()
                to_norm = info["_to"].lower().replace(".", "")
                if target_norm not in to_norm:
                    continue
            entry = state["threads"].get(tid, {})
            if entry.get("stopped"):
                entry, enriched = _enrich_stopped_entry(entry, info, now.timestamp())
                if enriched:
                    state["threads"][tid] = entry
            entry, reopened = reopen_warm_reply(entry, info, cfg)
            if reopened:
                state["threads"][tid] = entry
                print(f"[resume warm lead] {info['subject'][:60]}")
            if not has_draft and entry.get("pending_ts"):  # earlier draft is gone: sent or deleted
                if info["last_ts"] > entry["pending_ts"]:
                    entry["count"] = entry.get("count", 0) + 1
                    entry["last_sent_ts"] = info["last_ts"]
                entry.pop("pending_ts", None)
                state["threads"][tid] = entry

            d = decide(info, entry, decide_cfg, now.timestamp())
            scanned.append({
                "tid": tid,
                "thread": thread,
                "info": info,
                "entry": entry,
                "has_draft": has_draft,
                "decision": d,
            })

        dedup_overrides = deduplicate_threads(scanned, cfg, state=state)
        candidates = []

        for rec in scanned:
            tid = rec["tid"]
            thread = rec["thread"]
            info = rec["info"]
            entry = rec["entry"]
            has_draft = rec["has_draft"]
            d = dedup_overrides.get(tid, rec["decision"])
            label = info["subject"][:60]

            if d["action"] == "stop":
                state["threads"][tid] = _stop_entry(
                    entry, info, now.timestamp(), stopped_reason=d.get("stopped_reason")
                )
                print(f"[stop: {d['reason']}] {label}")
                continue
            if tid in dedup_overrides:
                print(f"[{d['action']}: {d['reason']}] {label}")
                continue
            # Use draft_map (pre-fetched from Gmail) as the authoritative source when
            # available.  summarize() reads from cached thread metadata which may lag
            # behind actual Gmail state; draft_map was fetched right before the scan.
            actual_has_draft = (draft_map[tid] is not None) if (draft_map and tid in draft_map) else has_draft
            if actual_has_draft:                       # a draft is waiting for your review
                print(f"[waiting for you to review draft] {label}")
                continue
            if d["action"] != "followup":
                print(f"[{d['action']}: {d['reason']}] {label}")
                continue

            msg_count = len([m for m in thread["messages"] if "DRAFT" not in m.get("labelIds", [])])
            candidates.append((info["last_ts"], msg_count, tid, thread, info, entry, d))

        # Prioritize backlog: oldest pending (longest waiting since last message) first
        candidates.sort(key=lambda x: x[0])

        verify_wait = cfg.get("send_verify_wait_seconds", 5)
        sent_recipients_this_run = set()
        # Seed replied_domains_this_run from threads that already have a human reply
        # (deduplicate_threads handles cross-thread suppression in overrides, but we
        # also carry this forward through the candidates loop for threads that weren't
        # caught by dedup — e.g. a thread that was just barely eligible).
        replied_domains_this_run = set()
        for rec in scanned:
            if rec["info"].get("has_reply"):
                for addr in rec["info"].get("recipients", []):
                    d = _company_domain(addr.lower())
                    if d:
                        replied_domains_this_run.add(d)
                for addr in rec["info"].get("repliers", []):
                    d = _company_domain(addr.lower())
                    if d:
                        replied_domains_this_run.add(d)

        for scan_last_ts, scan_msg_count, tid, thread, info, entry, d in candidates:
            # Dry runs preview the full backlog; caps only apply when drafting/sending.
            if args.mode != "dry":
                if (sent_today + done_this_run) >= daily_cap:
                    print(f"Daily cap reached ({daily_cap} follow-ups for {today_str}); remaining backlog threads wait for tomorrow.")
                    break
                if done_this_run >= per_run_cap:
                    print(f"Per-run cap ({per_run_cap}) reached; remaining threads wait for the next run.")
                    break
            elif args.limit > 0 and done_this_run >= args.limit:
                print(f"Preview limit (--limit {args.limit}) reached.")
                break

            label = info["subject"][:60]
            recips = [r.lower() for r in info.get("recipients", []) if r]
            if any(r in sent_recipients_this_run for r in recips):
                print(f"[skip: duplicate recipient already processed this run] {label}")
                continue
            # Same-company suppression within this run: if a recruiter at this domain
            # already replied (detected during this run's scan), skip other threads to that company.
            recip_domains_now = [_company_domain(r) for r in recips]
            recip_domains_now = [d for d in recip_domains_now if d]
            if recip_domains_now and any(d in replied_domains_this_run for d in recip_domains_now) \
                    and not continues_after_reply(info, cfg):
                print(f"[skip: someone at this company already replied this run] {label}")
                continue

            # For mutating modes, re-fetch this thread right before acting so we never
            # double-send if a message/reply/draft appeared while scanning or sleeping.
            if args.mode != "dry":
                try:
                    fresh_thread = fetch_thread(svc, tid)
                    fresh_info, fresh_has_draft = summarize(fresh_thread, labels, me, cfg)
                except Exception as e:
                    print(f"[warning] Pre-send verification failed for '{label}': {e} — skipping.")
                    continue
                if fresh_info is None:
                    print(f"[skip: thread no longer eligible] {label}")
                    continue
                if fresh_has_draft:
                    print(f"[waiting for you to review draft] {label}")
                    continue
                if fresh_info["last_ts"] > scan_last_ts:
                    print(f"[skip: thread updated since scan started] {label}")
                    continue
                fresh_msg_count = len([m for m in fresh_thread["messages"] if "DRAFT" not in m.get("labelIds", [])])
                if fresh_msg_count > scan_msg_count:
                    print(f"[skip: new message arrived since scan started] {label}")
                    continue
                fresh_d = decide(fresh_info, entry, decide_cfg, time_fn())
                if fresh_d["action"] == "stop":
                    state["threads"][tid] = _stop_entry(entry, fresh_info, time_fn())
                    save_state(state, state_file)
                    print(f"[stop: {fresh_d['reason']}] {label}")
                    continue
                if fresh_d["action"] != "followup":
                    print(f"[{fresh_d['action']}: {fresh_d['reason']}] {label}")
                    continue
                info, d = fresh_info, fresh_d

            step, cycle = d["step"], d["cycle"]
            total = entry.get("count", 0)
            line, key, used = choose(step, tid, total, entry.get("used", []),
                                     tpl["steps"], tpl["closers"])
            plain, body_html = build_message(cfg, first_name(info["_to"], overrides), line)
            ok, why = validate(plain, closing=cfg.get("closing", "Best,"))
            if not ok:
                print(f"[SKIPPED, message failed safety check: {why}] {label}")
                continue

            action = args.mode
            if action == "auto":
                action = "draft" if state["meta"]["drafts_created"] < cfg["trial_drafts"] else "send"
            print(f"[follow-up {step + 1}/7, round {cycle + 1} -> {action}] {label}")
            if action == "dry":
                print("    " + plain.split("\n")[0] + " | " + line)
                sent_recipients_this_run.update(recips)
                done_this_run += 1
                continue

            msg = {"raw": build_raw(cfg, me, info, plain, body_html), "threadId": tid}
            entry["used"] = used
            try:
                if action == "send":
                    send_with_verify(
                        svc, tid, msg, me, labels, cfg,
                        scan_last_ts, scan_msg_count, sleep_fn, wait_sec=verify_wait,
                    )
                    entry["count"] = total + 1
                    entry["last_sent_ts"] = time_fn()
                else:
                    svc.users().drafts().create(userId="me", body={"message": msg}).execute()
                    entry["pending_ts"] = time_fn()
                    state["meta"]["drafts_created"] += 1
            except Exception as e:
                print(f"[ERROR] Gmail API call failed for '{label}': {e} — skipping this thread.")
                continue
            sent_recipients_this_run.update(recips)
            state["threads"][tid] = entry
            daily_sends[today_str] = daily_sends.get(today_str, 0) + 1
            save_state(state, state_file)
            done_this_run += 1
            if action == "send":
                # scheduled_gap_seconds: deliberate inter-send pause (default 2–3 min).
                # Falls back to jitter_seconds for configs that have not been updated yet.
                gap_range = cfg.get("scheduled_gap_seconds", cfg.get("jitter_seconds", [120, 180]))
                gap = random.uniform(*gap_range)
                print(f"    [scheduler] waiting {gap:.0f}s before next send...")
                sleep_fn(gap)

        save_state(state, state_file)
        print(f"Done. {done_this_run} follow-up(s) processed.")
    finally:
        if lock is not None:
            lock.release()


if __name__ == "__main__":
    main()
