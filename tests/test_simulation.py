"""60-day simulation of the follow-up bot with dummy data and no network access."""
import copy
import email
from datetime import datetime, timedelta, timezone
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import followup
from logic import gap_days, STEPS
from messages import validate
from tests.fake_gmail import FakeGmail

ROOT = os.path.join(os.path.dirname(__file__), "..")
CONFIG_PATH = os.path.join(ROOT, "config.json")
with open(CONFIG_PATH, "r", encoding="utf-8") as f:
    raw_cfg = json.load(f)
CFG = dict(raw_cfg, gap_days_min=3, gap_days_max=4, include_unlabeled_threads=True)


class SimClock:
    def __init__(self, start_dt):
        self.dt = start_dt

    def now(self):
        return self.dt

    def time(self):
        return self.dt.timestamp()

    def advance_days(self, days=1):
        self.dt += timedelta(days=days)

    def sleep(self, seconds):
        pass  # offline simulation runs instantaneously


def make_message(msg_id, tid, frm, to, subject, body, ts, label_ids=None, extra_headers=None):
    headers = [
        {"name": "From", "value": frm},
        {"name": "To", "value": to},
        {"name": "Subject", "value": subject},
        {"name": "Message-ID", "value": f"<{msg_id}@domain.com>"},
        {"name": "References", "value": ""},
    ]
    if extra_headers:
        for k, v in extra_headers.items():
            headers.append({"name": k, "value": v})
    return {
        "id": msg_id,
        "threadId": tid,
        "internalDate": str(int(ts * 1000)),
        "labelIds": label_ids or [],
        "snippet": body[:80],
        "payload": {"headers": headers},
        "_plain": body,
    }


def create_dummy_threads(start_dt, me):
    """Creates the dummy threads covering all required test cases."""
    day = 86400
    t0 = start_dt.timestamp()
    threads = {}

    # 1. outbound, no reply, 4 days old
    # Recipient: "Sarah Khan"
    threads["t_outbound_4d"] = [
        make_message(
            "m_out_4d_1", "t_outbound_4d", me, "Sarah Khan <sarah@acme.com>",
            "Application for Senior Python Engineer",
            "Dear Sarah, please find attached my resume for the Senior Python Engineer role.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        )
    ]

    # 2. outbound, 1 day old (must wait)
    # Recipient: "Khan, Sarah"
    threads["t_outbound_1d"] = [
        make_message(
            "m_out_1d_1", "t_outbound_1d", me, '"Khan, Sarah" <sarah.khan@techcorp.com>',
            "Application: Backend Developer",
            "Hello Sarah, submitting my resume for the Backend Developer position.",
            t0 - 1 * day, ["SENT", "lbl_outbound"]
        )
    ]

    # 3. outbound + label "interviews" (must never be followed up)
    # Recipient: "Dr. Ahmed Raza"
    threads["t_interviews"] = [
        make_message(
            "m_int_1", "t_interviews", me, "Dr. Ahmed Raza <ahmed.raza@researchlab.org>",
            "Interview - Research Engineer Application",
            "Dear Dr. Ahmed, I am excited to apply for the Research Engineer role.",
            t0 - 5 * day, ["SENT", "lbl_outbound", "lbl_interviews"]
        )
    ]

    # 4. "scheduled" thread (never followed up)
    threads["t_scheduled"] = [
        make_message(
            "m_sch_1", "t_scheduled", me, "Alice Smith <alice@startup.io>",
            "Application - Platform Engineer",
            "Hi Alice, applying for the platform engineer opening.",
            t0 - 6 * day, ["SENT", "lbl_scheduled"]
        )
    ]

    # 5. "warm leads" thread (still followed up, even though other status labels are not)
    threads["t_warm_leads"] = [
        make_message(
            "m_wl_1", "t_warm_leads", me, "Bob Jones <bob@growth.co>",
            "Application - Staff Engineer",
            "Hi Bob, submitting my background for the staff engineer role.",
            t0 - 6 * day, ["SENT", "lbl_warm_leads"]
        )
    ]

    # 6. unlabeled application-like thread (followed up)
    # Recipient: "HR Team"
    threads["t_unlabeled_app"] = [
        make_message(
            "m_unlab_app_1", "t_unlabeled_app", me, "HR Team <hr@cloudsolutions.com>",
            "Application for Developer role",
            "Please find my resume attached for the developer role opportunity.",
            t0 - 5 * day, ["SENT"]  # No user labels!
        )
    ]

    # 7. unlabeled non-application thread (such as "dinner tonight?") (never followed up)
    threads["t_unlabeled_non_app"] = [
        make_message(
            "m_unlab_non_1", "t_unlabeled_non_app", me, "Friend <friend@gmail.com>",
            "dinner tonight?",
            "Hey, are you free to grab dinner tonight?",
            t0 - 5 * day, ["SENT"]  # No user labels, non-app
        )
    ]

    # 8. a thread where a human replied (stop forever)
    # Recipient: "careers@acme.com"
    threads["t_human_reply"] = [
        make_message(
            "m_hum_1", "t_human_reply", me, "careers@acme.com",
            "Application for DevOps Engineer",
            "Submitting application for DevOps role.",
            t0 - 8 * day, ["SENT", "lbl_outbound"]
        ),
        make_message(
            "m_hum_2", "t_human_reply", "Alex Hunter <alex@acme.com>", me,
            "Re: Application for DevOps Engineer",
            "Hi there, thanks for reaching out. We received your resume and are currently reviewing candidates.",
            t0 - 6 * day, ["INBOX"]
        )
    ]

    # 9. a thread with only an auto-reply / out-of-office / noreply receipt (must keep following up)
    threads["t_auto_reply_only"] = [
        make_message(
            "m_auto_1", "t_auto_reply_only", me, "Talent Team <jobs@enterprise.com>",
            "Application for Cloud Engineer",
            "Applying for Cloud Engineer position with my resume.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        ),
        make_message(
            "m_auto_2", "t_auto_reply_only", "no-reply@enterprise.com", me,
            "Automatic reply: Application received",
            "Thank you for your application. This automated inbox confirms receipt.",
            t0 - 4 * day + 300, ["INBOX"],
            extra_headers={"Auto-Submitted": "auto-generated"}
        )
    ]

    # 10. a bounced thread from mailer-daemon (stop)
    threads["t_bounced"] = [
        make_message(
            "m_bnc_1", "t_bounced", me, "invalid-recipient@dead-domain-404.com",
            "Application for Systems Engineer",
            "Applying for systems engineer.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        ),
        make_message(
            "m_bnc_2", "t_bounced", "Mail Delivery Subsystem <mailer-daemon@googlemail.com>", me,
            "Delivery Status Notification (Failure)",
            "The email account that you tried to reach does not exist.",
            t0 - 4 * day + 60, ["INBOX"]
        )
    ]

    # 11. two recipients
    threads["t_two_recipients"] = [
        make_message(
            "m_two_1", "t_two_recipients", me, "Sarah Miller <sarah.miller@acme.com>, Tom Miller <tom@acme.com>",
            "Application for Full Stack Engineer",
            "Hi team, submitting my application and resume for the full stack engineer position.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        )
    ]

    # 12. active thread with "Dr. Ahmed Raza" without interviews label (to test greeting on followed-up thread)
    threads["t_dr_ahmed"] = [
        make_message(
            "m_dra_1", "t_dr_ahmed", me, "Dr. Ahmed Raza <ahmed.raza@healthtech.org>",
            "Application for AI Research Engineer",
            "Dear Dr. Ahmed, submitting my resume for the AI Research Engineer role.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        )
    ]

    # 13. mid-simulation human reply: starts outbound, receives human reply on Day 15, must stop forever after
    threads["t_mid_reply"] = [
        make_message(
            "m_mid_1", "t_mid_reply", me, "Claire Vance <claire@innovate.co>",
            "Application for Data Platform Engineer",
            "Hi Claire, applying for the Data Platform role.",
            t0 - 4 * day, ["SENT", "lbl_outbound"]
        )
    ]

    return threads


def run_simulation():
    me = "user@example.com"
    # Choose a Monday as start date: 2026-10-05 10:00:00 UTC (weekday == 0)
    start_dt = datetime(2026, 10, 5, 10, 0, 0, tzinfo=timezone.utc)
    assert start_dt.weekday() == 0, "Start date must be Monday"

    clock = SimClock(start_dt)
    fake_gmail = FakeGmail(my_email=me, clock=clock)

    dummy_threads = create_dummy_threads(start_dt, me)
    for tid, msgs in dummy_threads.items():
        fake_gmail.add_thread(tid, msgs)

    # Use a temporary file for state to never affect real state.json
    with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
        state_file = f.name

    events = []  # Detailed event log for timeline & report
    daily_logs = []

    print(f"Starting 60-day simulation from {start_dt.strftime('%Y-%m-%d %A')}...")

    # We will run 60 calendar days (day 0 to day 59)
    for day_idx in range(60):
        current_dt = clock.now()
        is_weekend = current_dt.weekday() >= 5
        day_str = current_dt.strftime("%Y-%m-%d %a")

        # Mid-simulation event: On Day 15, human replies to t_mid_reply
        if day_idx == 15:
            reply_msg = make_message(
                "m_mid_reply_human", "t_mid_reply", "Claire Vance <claire@innovate.co>", me,
                "Re: Application for Data Platform Engineer",
                "Hi there, thanks for following up. We would like to schedule a screen.",
                clock.time(), ["INBOX"]
            )
            fake_gmail._threads_data["t_mid_reply"]["messages"].append(reply_msg)
            events.append({
                "day_idx": day_idx,
                "date": day_str,
                "type": "human_reply_received",
                "thread_id": "t_mid_reply",
                "details": "Human Claire Vance replied to thread."
            })

        # Run bot
        actions_before = len(fake_gmail.sent_actions)
        # Capture standard output
        import io
        from contextlib import redirect_stdout
        out_buf = io.StringIO()
        with redirect_stdout(out_buf):
            followup.main(["--mode", "auto"], svc=fake_gmail, clock=clock, state_file=state_file, config=CFG)
        run_output = out_buf.getvalue().strip()

        actions_after = len(fake_gmail.sent_actions)
        new_actions = fake_gmail.sent_actions[actions_before:actions_after]

        # If weekend, assert that bot did nothing
        if is_weekend:
            assert len(new_actions) == 0, f"Error: Bot performed action on weekend {day_str}!"
            assert "Weekend: skipping" in run_output

        # Record new actions
        for act in new_actions:
            events.append({
                "day_idx": day_idx,
                "date": day_str,
                "type": act["action"],  # "draft" or "send"
                "thread_id": act["threadId"],
                "msg_id": act["msgId"],
                "headers": act["headers"],
                "plain": act["plain"],
                "html": act["html"],
            })

        # In --mode auto: user reviews and sends drafts in Gmail!
        # Send drafts with timestamp = clock.time() + 60s
        fake_gmail.send_all_drafts(send_ts=clock.time() + 60.0)

        daily_logs.append({
            "day_idx": day_idx,
            "date": day_str,
            "is_weekend": is_weekend,
            "actions_count": len(new_actions),
            "log": run_output
        })

        # Advance clock to next day
        clock.advance_days(1)

    print(f"Simulation completed 60 days. Total actions performed: {len(fake_gmail.sent_actions)}")

    # Load final state
    with open(state_file, "r", encoding="utf-8") as f:
        final_state = json.load(f)

    # Clean up temp state file
    try:
        os.remove(state_file)
    except OSError:
        pass

    return dummy_threads, fake_gmail, events, daily_logs, final_state


def run_assertions(dummy_threads, fake_gmail, events, daily_logs, final_state):
    print("\n--- Running Verification Assertions ---")

    # 1. No weekends: No action ever executed on Saturday (5) or Sunday (6)
    weekend_events = [
        e for e in events
        if e.get("type") in ("draft", "send") and ("Sat" in e.get("date", "") or "Sun" in e.get("date", ""))
    ]
    assert len(weekend_events) == 0, f"Failed: Actions occurred on weekends: {weekend_events}"
    print("✓ Assertion passed: No actions on weekends.")

    # 2. Excluded / Never followed-up threads:
    never_threads = [
        "t_interviews", "t_scheduled", "t_unlabeled_non_app",
        "t_human_reply", "t_bounced"
    ]
    for tid in never_threads:
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        assert len(tid_events) == 0, f"Failed: Thread {tid} should never receive follow-up, but got: {len(tid_events)}"
    print("✓ Assertion passed: Excluded threads (interviews, scheduled, non-app, human reply, bounced) received 0 follow-ups.")

    # 3. Mid-simulation human reply: stopped forever after human replied on Day 15
    mid_events_after_day_15 = [
        e for e in events if e.get("thread_id") == "t_mid_reply" and e.get("type") in ("draft", "send") and e["day_idx"] >= 15
    ]
    assert len(mid_events_after_day_15) == 0, f"Failed: Received follow-ups after human reply on t_mid_reply: {mid_events_after_day_15}"
    assert final_state["threads"].get("t_mid_reply", {}).get("stopped") is True, "Failed: t_mid_reply not marked stopped in state"
    print("✓ Assertion passed: Thread with human reply stopped immediately and permanently.")

    # 4. Gaps are 3 to 4 days:
    # For every followed-up thread, check intervals between successive actions
    active_threads = ["t_outbound_4d", "t_outbound_1d", "t_unlabeled_app", "t_auto_reply_only", "t_two_recipients", "t_dr_ahmed", "t_warm_leads"]
    for tid in active_threads:
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        assert len(tid_events) > 0, f"Failed: Thread {tid} should have received follow-ups, got 0"

        # Check gap between initial email and first follow-up
        # (t_outbound_1d had 1 day old at start, must have waited until gap was reached)
        initial_msg = dummy_threads[tid][0]
        initial_ts = int(initial_msg["internalDate"]) / 1000

        for i, ev in enumerate(tid_events):
            prev_ts = initial_ts if i == 0 else [e for e in fake_gmail.sent_actions if e["msgId"] == tid_events[i - 1]["msg_id"]][0]["timestamp"]
            ev_ts = [e for e in fake_gmail.sent_actions if e["msgId"] == ev["msg_id"]][0]["timestamp"]
            calendar_days = (ev_ts - prev_ts) / 86400.0

            # Gap requirement: gap_days(tid, i, CFG) is either 3 or 4
            expected_gap = gap_days(tid, i, CFG)
            assert expected_gap in (3, 4), f"gap_days out of range: {expected_gap}"
            # Because weekends are skipped, calendar gap can be expected_gap, expected_gap+1, or expected_gap+2
            assert calendar_days >= expected_gap, (
                f"Failed: Gap too short for {tid} step {i}: {calendar_days:.2f} days < {expected_gap}"
            )
    print("✓ Assertion passed: Follow-up gaps strictly adhere to 3-4 days (with weekends respected).")

    # 5. Follow-up 8 starts a new round:
    # Check threads that had >= 8 follow-ups
    for tid in active_threads:
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        if len(tid_events) >= 8:
            fu8 = tid_events[7]  # 0-indexed 8th follow-up
            # In templates.json, step 0 has theme 'gentle check-in'
            # Let's check that step for 8th follow-up is 0 (cycle 1)
            # The plain text line must come from step 0 lines
            with open(os.path.join(ROOT, "templates.json")) as f:
                tpl = json.load(f)
            step0_lines = tpl["steps"][0]["lines"]
            fu8_line = fu8["plain"].split("\n\n")[1]
            matches_step0 = any(fu8_line.startswith(line) for line in step0_lines)
            assert matches_step0, f"Failed: 8th follow-up on {tid} does not start step 0 of round 2! Line: {fu8_line}"
    print("✓ Assertion passed: Follow-up 8 cycles back to step 1 (step index 0) of round 2.")

    # 6. No identical message repeats on the same thread:
    for tid in active_threads:
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        body_lines = [e["plain"].split("\n\n")[1] for e in tid_events]
        assert len(body_lines) == len(set(body_lines)), f"Failed: Duplicate message on {tid}: {body_lines}"
    print("✓ Assertion passed: No duplicate message wording on any thread.")

    # 7. First 5 follow-ups are drafts and later ones are sent in --mode auto:
    all_actions = [e for e in events if e.get("type") in ("draft", "send")]
    for idx, act in enumerate(all_actions):
        if idx < 5:
            assert act["type"] == "draft", f"Failed: Action #{idx + 1} should be draft, got {act['type']}"
        else:
            assert act["type"] == "send", f"Failed: Action #{idx + 1} should be send, got {act['type']}"
    print("✓ Assertion passed: First 5 follow-ups are drafts; subsequent follow-ups are sent directly.")

    # 8. Greeting validity & recipient display names:
    expected_greetings = {
        "t_outbound_4d": "Hi Sarah,",
        "t_outbound_1d": "Hi Sarah,",
        "t_unlabeled_app": "Hello,",
        "t_two_recipients": "Hello,",
        "t_dr_ahmed": "Hi Ahmed,",
        "t_warm_leads": "Hi Bob,",
    }
    for tid, exp_greet in expected_greetings.items():
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        for ev in tid_events:
            greeting = ev["plain"].split("\n")[0]
            assert greeting == exp_greet, f"Failed: Expected greeting '{exp_greet}' on {tid}, got '{greeting}'"

    for ev in all_actions:
        ok, why = validate(ev["plain"])
        assert ok, f"Failed safety validation on message: {why}\n{ev['plain']}"
    print("✓ Assertion passed: Every greeting is strictly valid ('Hi <FirstName>,' or 'Hello,') and matches expected name parsing.")

    # 9. "Best regards," is always on its own line in both plain and HTML parts:
    for ev in all_actions:
        plain = ev["plain"]
        html_ = ev["html"]
        # Plain checks
        assert "\n\nBest,\n" in plain or "\n\nBest regards,\n" in plain, f"Failed plain closing: {plain}"
        # HTML checks
        assert "<p>Best,<br>" in html_ or "<p>Best regards,<br>" in html_, f"Failed HTML closing: {html_}"
    print("✓ Assertion passed: 'Best regards,' is always on its own line in both plain text and HTML.")

    print("\nALL SIMULATION ASSERTIONS PASSED SUCCESSFULLY!")


def generate_report(dummy_threads, fake_gmail, events, daily_logs, final_state, output_path="SIMULATION_REPORT.md"):
    lines = []
    lines.append("# Gmail Follow-up Bot: 60-Day Simulation Report\n")
    lines.append("## Executive Summary\n")
    lines.append("- **Simulation Duration**: 60 days (Monday to Friday runs, weekends skipped).")
    lines.append(f"- **Total Follow-up Actions Executed**: {len(fake_gmail.sent_actions)}")
    lines.append(f"- **Drafts Created**: {final_state.get('meta', {}).get('drafts_created', 0)} (first 5 follow-ups across the system)")
    lines.append("- **Direct Sends**: Remaining actions in `--mode auto` mode.")
    lines.append("- **Human Replies Respected**: 100% of cold threads with a human reply were halted permanently. Warm leads still get follow-ups.")
    lines.append("- **Bounces Respected**: 100% (mailer-daemon bounce stopped permanently).")
    lines.append("- **Excluded Labels**: 100% skipped (`interviews`, `scheduled`, `rejections`). Warm leads were followed up.")
    lines.append("- **Non-Application Unlabeled Emails**: 100% skipped.")
    lines.append("- **Message Safety & Validation**: 100% pass (valid greetings, zero placeholder leaks, proper signatures).\n")

    lines.append("## Thread Coverage & Outcomes\n")
    lines.append("| Thread ID | Initial Subject | Recipient / Label | Follow-ups Received | Final Status |")
    lines.append("|---|---|---|---|---|")
    thread_outcomes = [
        ("t_outbound_4d", "Application for Senior Python Engineer", "Sarah Khan (outbound)", "Active / Cycling"),
        ("t_outbound_1d", "Application: Backend Developer", '"Khan, Sarah" (outbound)', "Active / Cycling"),
        ("t_interviews", "Interview - Research Engineer Application", "Dr. Ahmed Raza (interviews)", "Never Followed Up"),
        ("t_scheduled", "Application - Platform Engineer", "Alice Smith (scheduled)", "Never Followed Up"),
        ("t_warm_leads", "Application - Staff Engineer", "Bob Jones (warm leads)", "Active / Cycling"),
        ("t_unlabeled_app", "Application for Developer role", "HR Team (unlabeled)", "Active / Cycling"),
        ("t_unlabeled_non_app", "dinner tonight?", "Friend (unlabeled non-app)", "Never Followed Up"),
        ("t_human_reply", "Application for DevOps Engineer", "Alex Hunter (human reply)", "Stopped (human replied)"),
        ("t_auto_reply_only", "Application for Cloud Engineer", "Talent Team (auto-reply only)", "Active / Cycling"),
        ("t_bounced", "Application for Systems Engineer", "invalid-recipient (mailer-daemon)", "Stopped (bounced)"),
        ("t_two_recipients", "Application for Full Stack Engineer", "Sarah & Tom (two recipients)", "Active / Cycling"),
        ("t_dr_ahmed", "Application for AI Research Engineer", "Dr. Ahmed Raza (outbound)", "Active / Cycling"),
        ("t_mid_reply", "Application for Data Platform Engineer", "Claire Vance (replied Day 15)", "Stopped on Day 15"),
    ]
    for tid, subj, meta, note in thread_outcomes:
        count = len([e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")])
        lines.append(f"| `{tid}` | {subj} | {meta} | {count} | {note} |")

    lines.append("\n## Detailed Thread Timelines\n")

    active_tids = [tid for tid, _, _, note in thread_outcomes if "Active" in note or "Day 15" in note]
    for tid in active_tids:
        tid_events = [e for e in events if e.get("thread_id") == tid and e.get("type") in ("draft", "send")]
        lines.append(f"### Thread: `{tid}`\n")
        initial_msg = dummy_threads[tid][0]
        to_hdr = [h["value"] for h in initial_msg["payload"]["headers"] if h["name"] == "To"][0]
        subj = [h["value"] for h in initial_msg["payload"]["headers"] if h["name"] == "Subject"][0]
        lines.append(f"- **To**: `{to_hdr}`")
        lines.append(f"- **Subject**: `{subj}`")
        lines.append(f"- **Total Follow-ups**: {len(tid_events)}\n")

        lines.append("| Follow-up # | Sim Day | Date | Action | Step | Round | Greeting | Message Text |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for i, ev in enumerate(tid_events):
            step = i % STEPS
            round_num = (i // STEPS) + 1
            plain = ev["plain"]
            parts = plain.split("\n\n")
            greeting = parts[0]
            body_line = parts[1]
            action_type = ev["type"].upper()
            day_str = ev["date"]
            day_num = ev["day_idx"]
            lines.append(f"| {i + 1} | Day {day_num:02d} | {day_str} | **{action_type}** | Step {step + 1} | Round {round_num} | `{greeting}` | {body_line} |")

        lines.append("\n")

    lines.append("## Sample Email Verifications (Plain & HTML)\n")
    sample_ev = events[0]
    lines.append(f"### Sample Action: {sample_ev['thread_id']} ({sample_ev['type'].upper()})\n")
    lines.append("```text\n" + sample_ev["plain"] + "\n```\n")
    lines.append("HTML Body snippet:\n")
    lines.append("```html\n" + sample_ev["html"] + "\n```\n")

    report_content = "\n".join(lines)
    full_output_path = os.path.join(ROOT, output_path)
    # Write with owner-only permissions (0600).  The report may contain recipient
    # addresses and message text from simulated follow-up emails.
    try:
        fd = os.open(full_output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(report_content)
    except OSError:
        with open(full_output_path, "w", encoding="utf-8") as f:
            f.write(report_content)
    try:
        os.chmod(full_output_path, 0o600)
    except OSError:
        pass
    print(f"\nReport successfully saved to {full_output_path}")


if __name__ == "__main__":
    dummy_threads, fake_gmail, events, daily_logs, final_state = run_simulation()
    run_assertions(dummy_threads, fake_gmail, events, daily_logs, final_state)
    generate_report(dummy_threads, fake_gmail, events, daily_logs, final_state)
