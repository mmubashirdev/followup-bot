"""Pure decision logic (no Gmail calls) so it can be unit-tested offline."""
import hashlib, re, unicodedata

STEPS = 7


def _clean_str(s):
    norm = unicodedata.normalize("NFKD", s)
    clean = re.sub(r"[^\w\s/]", " ", norm)
    return re.sub(r"\s+", " ", clean).strip().lower()


def _norm_compact(s):
    return re.sub(r"[^\w]", "", unicodedata.normalize("NFKD", s)).lower()


def label_match(name, targets):
    """Case-insensitive match; matches nested labels, prefix letters (d. Outbound), unicode bold, and emojis."""
    n = name.lower().strip()
    last = n.split("/")[-1].strip()
    targets_clean = [t.lower().strip() for t in targets]
    if any(n == t or last == t for t in targets_clean):
        return True

    n_clean = _clean_str(name)
    last_clean = _clean_str(last)
    last_comp = _norm_compact(last)
    n_comp = _norm_compact(name)

    for t in targets_clean:
        t_clean = _clean_str(t)
        t_comp = _norm_compact(t)
        if t_clean == last_clean or t_clean in last_clean or t_comp in last_comp:
            return True
        if t_clean == n_clean or t_clean in n_clean or t_comp in n_comp:
            return True
    return False


def gap_days(thread_id, total_sent, cfg):
    """Stable pseudo-random wait of gap_days_min..gap_days_max days for this thread/step."""
    lo, hi = cfg["gap_days_min"], cfg["gap_days_max"]
    h = int(hashlib.sha256(f"{thread_id}:{total_sent}".encode()).hexdigest(), 16)
    return lo + h % (hi - lo + 1)


def looks_like_application(info, cfg):
    text = f'{info["subject"]} {info["snippet"]}'.lower()
    return any(k.lower() in text for k in cfg["unlabeled_keywords"])


def _matches_any(labels, targets):
    targets = [t for t in (targets or []) if t]
    if not targets:
        return False
    return any(label_match(l, targets) for l in labels)


def continues_after_reply(info, cfg):
    """Warm-lead threads keep getting follow-ups after a human reply.

    Interview, scheduled, rejection, and other excluded labels still win.
    """
    labels = info.get("user_labels", [])
    if not _matches_any(labels, cfg.get("continue_after_reply_labels", [])):
        return False
    blocked = list(cfg.get("excluded_labels", [])) + [cfg.get("stop_label", "")]
    return not _matches_any(labels, blocked)


def reopen_warm_reply(entry, info, cfg):
    """Clear a previous reply-stop when the thread is now a warm lead we should keep nudging."""
    if not entry or not entry.get("stopped"):
        return entry or {}, False
    if entry.get("stopped_reason") not in (None, "reply"):
        return entry, False
    if not continues_after_reply(info, cfg):
        return entry, False
    out = dict(entry)
    out.pop("stopped", None)
    out.pop("stopped_reason", None)
    out.pop("stopped_ts", None)
    return out, True


def _is_relevant_thread(info, entry, cfg):
    """True when thread is tracked, matches include/excluded/stop labels, or looks like an unlabeled app."""
    if entry:
        return True
    labels = info.get("user_labels", [])
    relevant_labels = (
        list(cfg.get("excluded_labels", []))
        + [cfg.get("stop_label", "")]
        + list(cfg.get("include_labels", []))
        + list(cfg.get("continue_after_reply_labels", []))
    )
    if _matches_any(labels, relevant_labels):
        return True
    if not labels and cfg.get("include_unlabeled_threads", False):
        if not info.get("to_is_me") and info.get("recipient_count", 0) <= cfg.get("max_recipients", 3):
            return looks_like_application(info, cfg)
    return False


_SHARED_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk", "ymail.com",
    "outlook.com", "hotmail.com", "hotmail.co.uk", "live.com", "msn.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "protonmail.com",
    "proton.me", "pm.me", "zoho.com", "tutanota.com", "fastmail.com",
    "gmx.com", "gmx.net", "gmx.de", "web.de", "mail.com",
})


def _email_domain(addr):
    """Return the domain portion of an email address (lowercase), or '' if malformed."""
    if "@" not in addr:
        return ""
    domain = addr.rsplit("@", 1)[1].strip().lower()
    # Strip subdomains like mail.company.com -> company.com so that
    # careers@mail.acme.com and bob@acme.com are treated as the same company.
    parts = domain.split(".")
    if len(parts) >= 2:
        domain = ".".join(parts[-2:])
    return domain


def _company_domain(addr):
    """Return domain only when it identifies a specific company (not a shared provider)."""
    d = _email_domain(addr)
    if not d or d in _SHARED_DOMAINS:
        return None
    return d


def deduplicate_threads(records, cfg, state=None):
    """Keep at most one active thread per recipient email (the newest), and block recipients
    who already replied on another thread or have an excluded/bounced thread.

    Same-domain rule: if anyone at a company domain has replied (or bounced),
    all other threads to that same company domain are also blocked.  Shared
    email providers (gmail.com, outlook.com, etc.) are excluded from this rule
    because a reply from jobs@gmail.com should not block bob@gmail.com.

    records: list of dicts with keys: tid, info, entry, decision, has_draft
    Returns dict mapping tid -> override {"action": "stop"|"skip", "reason": ..., ...}
    for threads suppressed by deduplication.
    """
    state_threads = (state or {}).get("threads", {})
    replied_emails = set()
    blocked_emails = set()
    replied_domains = set()   # company domains where someone replied
    blocked_domains = set()   # company domains that bounced / are excluded

    for entry in state_threads.values():
        if entry.get("stopped"):
            reason = entry.get("stopped_reason")
            if reason == "reply":
                for a in entry.get("recipients", []):
                    if a:
                        replied_emails.add(a.lower())
                        d = _company_domain(a)
                        if d:
                            replied_domains.add(d)
                for a in entry.get("repliers", []):
                    if a:
                        replied_emails.add(a.lower())
                        d = _company_domain(a)
                        if d:
                            replied_domains.add(d)
            elif reason == "bounce":
                for a in entry.get("recipients", []):
                    if a:
                        blocked_emails.add(a.lower())
                        d = _company_domain(a)
                        if d:
                            blocked_domains.add(d)

    blocked_labels = list(cfg.get("excluded_labels", [])) + [cfg.get("stop_label", "")]
    active = []

    for rec in records:
        info = rec["info"]
        entry = rec["entry"] or {}
        if not _is_relevant_thread(info, entry, cfg):
            continue

        recips = [a.lower() for a in info.get("recipients", []) if a]
        warm = continues_after_reply(info, cfg)
        if info.get("has_reply"):
            # A reply still retires cold threads to this person. The warm-lead
            # thread itself stays eligible.
            for a in recips:
                replied_emails.add(a)
                d = _company_domain(a)
                if d:
                    replied_domains.add(d)
            for a in info.get("repliers", []):
                if a:
                    replied_emails.add(a.lower())
                    d = _company_domain(a)
                    if d:
                        replied_domains.add(d)
            if not warm:
                continue

        if info.get("bounced") or _matches_any(info.get("user_labels", []), blocked_labels):
            for a in recips:
                blocked_emails.add(a)
                d = _company_domain(a)
                if d:
                    blocked_domains.add(d)
            continue

        if entry.get("stopped"):
            continue

        if rec["has_draft"] or rec["decision"]["action"] in ("followup", "wait"):
            active.append(rec)

    # Newest thread per recipient wins
    active.sort(key=lambda r: (r["info"]["first_ts"], r["info"]["last_ts"], r["tid"]), reverse=True)
    claimed_emails = set()
    overrides = {}

    for rec in active:
        tid = rec["tid"]
        recips = [a.lower() for a in rec["info"].get("recipients", []) if a]
        if not recips:
            continue

        recip_domains = [_company_domain(a) for a in recips]
        recip_domains = [d for d in recip_domains if d]

        if any(a in replied_emails for a in recips) and not continues_after_reply(rec["info"], cfg):
            overrides[tid] = {
                "action": "stop",
                "reason": "recipient already replied on another thread",
                "stopped_reason": "reply",
            }
        elif any(d in replied_domains for d in recip_domains) and not continues_after_reply(rec["info"], cfg):
            overrides[tid] = {
                "action": "skip",
                "reason": "someone at this company already replied on another thread",
            }
        elif any(a in blocked_emails for a in recips):
            overrides[tid] = {
                "action": "skip",
                "reason": "recipient has an excluded or bounced thread",
            }
        elif any(d in blocked_domains for d in recip_domains):
            overrides[tid] = {
                "action": "skip",
                "reason": "this company domain has a bounced or excluded thread",
            }
        elif any(a in claimed_emails for a in recips):
            overrides[tid] = {
                "action": "skip",
                "reason": "duplicate recipient (newer thread exists)",
            }
        else:
            claimed_emails.update(recips)

    return overrides


def decide(info, entry, cfg, now_ts):
    """Returns {"action": skip|stop|wait|followup, ...}.

    info:  thread_id, subject, snippet, user_labels(list of names), has_reply(bool: a HUMAN replied), bounced(bool),
           first_ts, last_ts (unix seconds), to_is_me(bool), recipient_count(int)
    entry: saved state for this thread (or None): count, stopped
    """
    entry = entry or {}
    if entry.get("stopped"):
        return {"action": "skip", "reason": "already stopped"}
    if info.get("bounced"):
        return {"action": "stop", "reason": "email bounced (invalid address)",
                "stopped_reason": "bounce"}

    labels = info["user_labels"]
    blocked = list(cfg["excluded_labels"]) + [cfg["stop_label"]]
    # Interview, scheduled, and rejection always win, even on a warm lead.
    if _matches_any(labels, blocked):
        return {"action": "skip", "reason": "excluded label"}
    if info["has_reply"] and not continues_after_reply(info, cfg):
        return {"action": "stop", "reason": "a human replied", "stopped_reason": "reply"}

    included = _matches_any(labels, cfg["include_labels"])
    if not included:
        if labels:
            return {"action": "skip", "reason": "has a different label"}
        if not cfg["include_unlabeled_threads"]:
            return {"action": "skip", "reason": "unlabeled threads disabled"}
        if info["to_is_me"] or info["recipient_count"] > cfg["max_recipients"]:
            return {"action": "skip", "reason": "not a single-recipient application"}
        if not looks_like_application(info, cfg):
            return {"action": "skip", "reason": "unlabeled and not application-like"}

    total = entry.get("count", 0)
    age_days = (now_ts - info["first_ts"]) / 86400
    if total == 0 and cfg.get("start_lookback_days", 0) > 0 and age_days > cfg["start_lookback_days"]:
        return {"action": "skip", "reason": "too old to start"}
    if cfg["max_cycles"] and total >= cfg["max_cycles"] * STEPS:
        return {"action": "skip", "reason": "max cycles reached"}

    need = gap_days(info["thread_id"], total, cfg)
    effective_last_ts = max(info["last_ts"], entry.get("last_sent_ts", 0))
    since = (now_ts - effective_last_ts) / 86400
    if since < need:
        return {"action": "wait", "reason": f"{since:.1f}/{need} days"}
    return {"action": "followup", "step": total % STEPS, "cycle": total // STEPS}
