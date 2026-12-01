import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from messages import build_message, choose, first_name, validate
import followup

root = os.path.join(os.path.dirname(__file__), "..")
cfg = json.load(open(os.path.join(root, "config.json")))
tpl = json.load(open(os.path.join(root, "templates.json")))

# ---- greeting names: only clean first names, otherwise a safe "Hello,"
cases = {
    "Sarah Khan <sarah@acme.com>": "Sarah",
    '"Khan, Sarah" <s@acme.com>': "Sarah",
    "Dr. Ahmed Raza <a@acme.com>": "Ahmed",
    "sarah khan <s@acme.com>": "Sarah",
    "SARAH KHAN <s@acme.com>": "Sarah",
    "Mary-Ann Lee <m@acme.com>": "Mary-Ann",
    "HR Team <hr@acme.com>": None,
    "Talent Acquisition <t@acme.com>": None,
    "Careers at Acme <c@acme.com>": None,
    "careers@acme.com": None,
    "<hr@acme.com>": None,
    "Recruiter123 <r@acme.com>": None,
    "J <j@acme.com>": None,
    "Sarah <s@acme.com>, Tom <t@acme.com>": None,
    "": None,
}
for header_value, expected in cases.items():
    assert first_name(header_value) == expected, (header_value, first_name(header_value), expected)
assert first_name("HR Team <hr@acme.com>", {"hr@acme.com": "Sarah"}) == "Sarah"   # manual override
assert first_name("Sarah <s@acme.com>", {"s@acme.com": ""}) is None               # force "Hello,"

# ---- every email passes validation, for every greeting case and every wording
closing = cfg.get("closing", "Best,")
for name in ["Sarah", None]:
    for st in range(7):
        for ln in tpl["steps"][st]["lines"]:
            for cl in tpl["closers"]:
                plain, html_ = build_message(cfg, name, ln + (" " + cl if cl else ""))
                ok, why = validate(plain, closing=closing)
                assert ok, (why, plain)
                assert f"{closing}\n{cfg.get('my_name', '')}" in plain
                assert f"<p>{closing}<br>" in html_

# ---- validator really blocks broken messages
for bad in ["Hi [Name],\n\nx\n\nBest regards,\nA", "Hi ,\n\nx\n\nBest regards,\nA",
            "Hi {first_name},\n\nx\n\nBest regards,\nA", "Hi None,\n\nx\n\nBest regards,\nA",
            "Hi Sarah,\n\nx\nBest regards,\nA"]:
    assert not validate(bad)[0], bad

# ---- custom closings from config/.env are accepted when passed through
custom_cfg = dict(cfg, closing="Warmly,")
custom_plain, _ = build_message(custom_cfg, "Sarah", "Just checking in on my application.")
assert validate(custom_plain, closing="Warmly,")[0]
assert not validate(custom_plain)[0], "custom closing must be rejected without being allowlisted"

# ---- no repeats: simulate 200 rounds of the same step on one thread
for st in range(7):
    used, seen = [], set()
    n = len(tpl["steps"][st]["lines"]) * len(tpl["closers"])
    for r in range(n):
        text, key, used = choose(st, "thread-abc", r * 7 + st, used, tpl["steps"], tpl["closers"])
        assert text not in seen, text
        seen.add(text)
    assert len(seen) == n
    # after exhausting the pool it restarts instead of crashing
    text, key, used = choose(st, "thread-abc", 999, used, tpl["steps"], tpl["closers"])

# ---- auto-replies are NOT a human; bounces are detected
def m(frm, subj="Re: x", **h):
    hs = [{"name": "From", "value": frm}, {"name": "Subject", "value": subj}]
    hs += [{"name": k.replace("_", "-"), "value": v} for k, v in h.items()]
    return {"payload": {"headers": hs}}
assert followup.classify(m("Sarah <s@acme.com>")) == "human"
assert followup.classify(m("noreply@acme.com")) == "auto"
assert followup.classify(m("Sarah <s@acme.com>", "Automatic reply: x")) == "auto"
assert followup.classify(m("Sarah <s@acme.com>", Auto_Submitted="auto-replied")) == "auto"
assert followup.classify(m("Mail Delivery Subsystem <mailer-daemon@googlemail.com>", "Delivery Status Notification (Failure)")) == "bounce"
print("All message tests passed.")
