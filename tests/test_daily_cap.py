import json, os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import followup
from tests.fake_gmail import FakeGmail

t0 = 1700000000.0
day = 86400.0

class MockClock:
    def __init__(self, ts):
        self.ts = ts
    def now(self):
        from datetime import datetime, timezone
        return datetime.fromtimestamp(self.ts, timezone.utc)
    def time(self):
        return self.ts
    def sleep(self, s):
        pass

clock = MockClock(t0)
fg = FakeGmail(my_email="user@example.com", clock=clock)
# Create 5 candidate threads with different timestamps
# Add 5 outbound threads
for i in range(5):
    tid = f"t_cap_{i}"
    fg.add_thread(tid, [{
        "id": f"m_{i}", "threadId": tid, "internalDate": str(int((t0 - (10 - i) * day) * 1000)),
        "labelIds": ["SENT", "lbl_outbound"],
        "snippet": "resume application",
        "payload": {"headers": [
            {"name": "From", "value": "user@example.com"},
            {"name": "To", "value": f"Recip {i} <recip{i}@test.com>"},
            {"name": "Subject", "value": f"Application {i}"},
            {"name": "Message-ID", "value": f"<m{i}@test.com>"},
            {"name": "References", "value": ""}
        ]}
    }])

cfg = {
    "my_name": "Your Name",
    "my_title": "Software Engineer",
    "my_link": "https://github.com/example",
    "my_phone": "",
    "closing": "Best,",
    "include_labels": ["outbound"],
    "include_unlabeled_threads": False,
    "unlabeled_keywords": ["application"],
    "max_recipients": 3,
    "excluded_labels": ["interviews", "scheduled"],
    "stop_label": "followup-stop",
    "active_label": "followup-active",
    "gap_days_min": 3,
    "gap_days_max": 4,
    "start_lookback_days": 90,
    "search_window_days": 90,
    "max_cycles": 0,
    "trial_drafts": 0,
    "max_emails_per_day": 2,
    "max_emails_per_run": 2,
    "skip_weekends": False,
    "jitter_seconds": [0, 0]
}

with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as f:
    state_file = f.name

# Run 1: Should send exactly 2 (max_emails_per_day = 2)
followup.main(["--mode", "send"], svc=fg, clock=clock, state_file=state_file, config=cfg)
assert len(fg.sent_actions) == 2, f"Expected 2 sent actions, got {len(fg.sent_actions)}"
# The two oldest (t_cap_0 and t_cap_1) should have been processed first
assert fg.sent_actions[0]["threadId"] == "t_cap_0"
assert fg.sent_actions[1]["threadId"] == "t_cap_1"

# Run 2 on same day: Should send 0 because daily cap of 2 is already reached
followup.main(["--mode", "send"], svc=fg, clock=clock, state_file=state_file, config=cfg)
assert len(fg.sent_actions) == 2, f"Expected 2 sent actions after run 2, got {len(fg.sent_actions)}"

# Next day: advance the shared clock so FakeGmail timestamps stay consistent
clock.ts = t0 + 86400

# Run 3 on next day: Should pick up next in queue (t_cap_2, t_cap_3)
followup.main(["--mode", "send"], svc=fg, clock=clock, state_file=state_file, config=cfg)
assert len(fg.sent_actions) == 4, f"Expected 4 sent actions, got {len(fg.sent_actions)}"
assert fg.sent_actions[2]["threadId"] == "t_cap_2"
assert fg.sent_actions[3]["threadId"] == "t_cap_3"

os.remove(state_file)
print("All daily cap and queue prioritization tests passed successfully!")
