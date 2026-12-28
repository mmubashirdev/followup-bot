"""Builds the follow-up emails. Nothing here can leave a placeholder in a message:
the greeting is either 'Hi <FirstName>,' or 'Hello,' and every email is validated
before it is drafted or sent."""
import hashlib, html, re
from email.utils import getaddresses

TITLES = {"mr", "mrs", "ms", "miss", "dr", "prof", "sir", "madam", "mx"}
GENERIC = {
    "hr", "careers", "career", "jobs", "job", "recruitment", "recruiting", "recruiter",
    "recruiters", "talent", "hiring", "team", "info", "contact", "admin", "support",
    "hello", "apply", "applications", "application", "people", "staffing", "office",
    "mail", "noreply", "humanresources", "human", "resources", "careersteam", "sales",
    "service", "services", "help", "enquiries", "inquiries", "general", "recruit",
    "vacancies", "vacancy", "employment", "work", "workforce", "acquisition", "global",
    # additional role/inbox terms that could slip through as names
    "ops", "operations", "notifications", "no-reply", "donotreply",
    "postmaster", "mailer", "daemon", "alerts", "updates", "news",
    "newsletter", "marketing", "partnerships", "partner", "business", "enterprise",
    "growth", "outreach", "connect", "hi", "hey", "dear", "greetings",
}


def first_name(to_header, overrides=None):
    """Returns a clean first name, or None when we are not 100% sure (-> 'Hello,')."""
    people = [(d, a) for d, a in getaddresses([to_header or ""]) if a]
    if len(people) != 1:
        return None
    display, addr = people[0]
    if overrides and addr.lower() in overrides:
        v = overrides[addr.lower()].strip()
        return v or None
    name = display.replace('"', " ").strip()
    if not name or "@" in name or any(ch.isdigit() for ch in name):
        return None
    if "," in name:                                   # "Khan, Sarah" -> "Sarah"
        name = name.split(",", 1)[1].strip()
    parts = [p for p in re.split(r"[\s.]+", name) if p and p.lower() not in TITLES]
    if not parts:
        return None
    if any(p.lower() in GENERIC for p in parts):      # "HR Team", "Careers", "Talent Acquisition"
        return None
    w = parts[0]
    if len(w) < 2 or not all(ch.isalpha() or ch in "'-" for ch in w):
        return None
    return w.capitalize() if (w.islower() or w.isupper()) else w


def choose(step, thread_id, total, used, steps, closers):
    """Pick an unused (line, closer) combination for this thread. Returns (text, key, used)."""
    lines = steps[step]["lines"]
    keys = [f"{step}:{v}:{c}" for v in range(len(lines)) for c in range(len(closers))]
    free = [k for k in keys if k not in set(used)]
    if not free:                                      # everything used: start this step over
        used = [k for k in used if not k.startswith(f"{step}:")]
        free = keys
    h = int(hashlib.sha256(f"{thread_id}:{total}".encode()).hexdigest(), 16)
    key = free[h % len(free)]
    _, v, c = key.split(":")
    text = lines[int(v)]
    if closers[int(c)]:
        text += " " + closers[int(c)]
    return text, key, used + [key]


def signature_lines(cfg):
    out = [cfg.get("my_name", "")]
    if cfg.get("include_signature_details", False):
        out.extend([cfg.get("my_title", ""), cfg.get("my_link", ""), cfg.get("my_phone", "")])
    return [l for l in out if l]


def build_message(cfg, greeting_name, line):
    greeting = f"Hi {greeting_name}," if greeting_name else "Hello,"
    closing = cfg.get("closing", "Best,")
    sig = signature_lines(cfg)
    sig_str = "\n".join(sig)
    plain = f"{greeting}\n\n{line}\n\n{closing}\n{sig_str}"
    sig_html = "<br>".join(
        f'<a href="{html.escape(l)}">{html.escape(l)}</a>' if l.startswith(("https://", "http://")) else html.escape(l)
        for l in sig)
    body_html = (
        '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;line-height:1.5">'
        f"<p>{html.escape(greeting)}</p><p>{html.escape(line)}</p>"
        f"<p>{html.escape(closing)}<br>{sig_html}</p></div>")
    return plain, body_html


def validate(plain, closing=None):
    """Last line of defence. If this fails the email is NOT sent."""
    if re.search(r"[\[\]{}<>]|\bNone\b|\bnan\b|\bnull\b|undefined", plain):
        return False, "contains a placeholder-like token"
    lines = plain.split("\n")
    if not re.fullmatch(r"(Hi [A-Z][A-Za-z'\-]+|Hello),", lines[0]):
        return False, f"bad greeting: {lines[0]!r}"
    # Extra guard: reject if the name in "Hi <Name>," is a generic mailbox word.
    hi_match = re.match(r"Hi ([A-Za-z'\-]+),", lines[0])
    if hi_match and hi_match.group(1).lower() in GENERIC:
        return False, f"greeting contains a generic mailbox name: {lines[0]!r}"
    if lines[1] != "" or not lines[2].strip():
        return False, "missing body line"
    allowed_closings = {"Best,", "Best regards,", "Best regards", "Regards,"}
    if closing and str(closing).strip():
        allowed_closings.add(str(closing).strip())
    closing_idx = None
    for idx, l in enumerate(lines):
        if l in allowed_closings:
            closing_idx = idx
            break
    if closing_idx is None or lines[closing_idx - 1] != "":
        return False, "closing is not on its own line"
    return True, "ok"
