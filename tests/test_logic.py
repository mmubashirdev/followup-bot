import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from logic import decide, gap_days, label_match, reopen_warm_reply, STEPS

raw_cfg = json.load(open(os.path.join(os.path.dirname(__file__), "..", "config.json")))
# Use standard defaults for unit tests so user edits to config.json for live testing don't break unit assertions
cfg = dict(raw_cfg, gap_days_min=3, gap_days_max=4, start_lookback_days=30, include_unlabeled_threads=True)
NOW = time.time()
DAY = 86400


def info(**kw):
    base = dict(thread_id="t1", subject="Application for Python role", snippet="please find my resume",
                user_labels=["outbound"], has_reply=False, first_ts=NOW - 5 * DAY,
                last_ts=NOW - 5 * DAY, to_is_me=False, recipient_count=1)
    base.update(kw)
    return base


# gap is always 3 or 4 days and is stable
assert all(gap_days(f"t{i}", n, cfg) in (3, 4) for i in range(50) for n in range(30))
assert gap_days("a", 2, cfg) == gap_days("a", 2, cfg)

# outbound, no reply, old enough -> follow-up 1
assert decide(info(), None, cfg, NOW) == {"action": "followup", "step": 0, "cycle": 0}
# too soon -> wait
assert decide(info(last_ts=NOW - 1 * DAY), None, cfg, NOW)["action"] == "wait"
# reply -> stop (with stopped_reason for cross-thread dedup)
reply_d = decide(info(has_reply=True), None, cfg, NOW)
assert reply_d["action"] == "stop" and reply_d.get("stopped_reason") == "reply"
# interviews / scheduled / rejections never get follow-ups (even if also outbound or warm)
for lab in ["interviews", "Scheduled", "Jobs/Interviews", "rejections", "z. Others/ii. Rejections"]:
    assert decide(info(user_labels=["outbound", lab]), None, cfg, NOW)["action"] == "skip", lab
    assert decide(info(user_labels=["Warm Leads", lab], has_reply=True), None, cfg, NOW)["action"] == "skip", lab
# warm leads are followed up, including after a human reply
assert decide(info(user_labels=["Warm Leads"]), None, cfg, NOW)["action"] == "followup"
assert decide(info(user_labels=["outbound", "Warm Leads"], has_reply=True), None, cfg, NOW)["action"] == "followup"
# a reply on a cold outbound thread still stops it
assert decide(info(has_reply=True), None, cfg, NOW)["action"] == "stop"
# real mailbox label spellings (bold unicode, prefixes, emoji)
assert decide(info(user_labels=["d. 𝐎𝐮𝐭𝐛𝐨𝐮𝐧𝐝 ✉"]), None, cfg, NOW)["action"] == "followup"
assert decide(info(user_labels=["c. 𝐖𝐚𝐫𝐦 𝐋𝐞𝐚𝐝𝐬"], has_reply=True), None, cfg, NOW)["action"] == "followup"
for lab in [
    "𝐚. 𝐈𝐧𝐭𝐞𝐫𝐯𝐢𝐞𝐰𝐬",
    "𝐚. 𝐈𝐧𝐭𝐞𝐫𝐯𝐢𝐞𝐰𝐬/i. Scheduled ✅️",
    "𝐚. 𝐈𝐧𝐭𝐞𝐫𝐯𝐢𝐞𝐰𝐬/ii. Pending ‼️",
    "d. Leads/iii. Leads - ❌Scheduled",
    "d. 𝐎𝐮𝐭𝐛𝐨𝐮𝐧𝐝 ✉/<dead>",
    "d. 𝐎𝐮𝐭𝐛𝐨𝐮𝐧𝐝 ✉/<Future>",
]:
    assert decide(info(user_labels=["d. 𝐎𝐮𝐭𝐛𝐨𝐮𝐧𝐝 ✉", lab]), None, cfg, NOW)["action"] == "skip", lab
# a warm lead previously stopped for a reply is reopened
reopened, changed = reopen_warm_reply(
    {"stopped": True, "stopped_reason": "reply", "count": 2},
    info(user_labels=["c. 𝐖𝐚𝐫𝐦 𝐋𝐞𝐚𝐝𝐬"], has_reply=True),
    cfg,
)
assert changed and not reopened.get("stopped") and reopened["count"] == 2
kept, changed = reopen_warm_reply(
    {"stopped": True, "stopped_reason": "bounce"},
    info(user_labels=["c. 𝐖𝐚𝐫𝐦 𝐋𝐞𝐚𝐝𝐬"]),
    cfg,
)
assert not changed and kept.get("stopped")
# stop label
assert decide(info(user_labels=["outbound", "followup-stop"]), None, cfg, NOW)["action"] == "skip"
# unlabeled application-like thread -> follow-up
assert decide(info(user_labels=[]), None, cfg, NOW)["action"] == "followup"
# unlabeled threads disabled -> skip
assert decide(info(user_labels=[]), None, dict(cfg, include_unlabeled_threads=False), NOW)["action"] == "skip"
# flexible label matching (spaces, hyphens, case)
assert label_match("out bound", ["outbound"])
assert label_match("outbound", ["out bound"])
assert label_match("Jobs/Out Bound", ["outbound"])
assert decide(info(user_labels=["out bound"]), None, dict(cfg, include_unlabeled_threads=False), NOW)["action"] == "followup"
# unlabeled personal thread -> skipped
assert decide(info(user_labels=[], subject="dinner?", snippet="are you free"), None, cfg, NOW)["action"] == "skip"
# unlabeled mail to self / mass mail -> skipped
assert decide(info(user_labels=[], to_is_me=True), None, cfg, NOW)["action"] == "skip"
assert decide(info(user_labels=[], recipient_count=9), None, cfg, NOW)["action"] == "skip"
# other label -> skipped
assert decide(info(user_labels=["family"]), None, cfg, NOW)["action"] == "skip"
# step progression and restart after 7
for total, step, cycle in [(1, 1, 0), (6, 6, 0), (7, 0, 1), (8, 1, 1), (14, 0, 2)]:
    assert decide(info(), {"count": total}, cfg, NOW) == {"action": "followup", "step": step, "cycle": cycle}
# too old to START, but a thread already in the loop keeps going
assert decide(info(first_ts=NOW - 90 * DAY, last_ts=NOW - 90 * DAY), None, cfg, NOW)["action"] == "skip"
assert decide(info(first_ts=NOW - 90 * DAY, last_ts=NOW - 5 * DAY), {"count": 3}, cfg, NOW)["action"] == "followup"
# max_cycles respected when set
c2 = dict(cfg, max_cycles=2)
assert decide(info(), {"count": 14}, c2, NOW)["action"] == "skip"
# stopped thread stays stopped
assert decide(info(), {"stopped": True}, cfg, NOW)["action"] == "skip"
print("All logic tests passed.")

# bounced address stops the loop; a human reply stops it
bounce_d = decide(info(bounced=True), None, cfg, NOW)
assert bounce_d["action"] == "stop" and bounce_d.get("stopped_reason") == "bounce"
print("Extra logic tests passed.")
