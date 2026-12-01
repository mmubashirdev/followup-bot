import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from followup import candidate_ids, Labels, _enrich_stopped_entry
from tests.fake_gmail import FakeGmail

fg = FakeGmail()
# Add custom label "out bound" with space
fg._labels.append({"id": "lbl_space", "name": "out bound", "type": "user"})

labels = Labels(fg)

# Test finding with spaces / normalization
assert labels.find("outbound") == "lbl_outbound"
assert labels.find("out bound") == "lbl_space"
# If searching for "outbound" when only space exists or vice-versa
fg2 = FakeGmail()
fg2._labels = [l for l in fg2._labels if l["name"] != "outbound"]
fg2._labels.append({"id": "lbl_space_only", "name": "out bound", "type": "user"})
labels2 = Labels(fg2)
assert labels2.find("outbound") == "lbl_space_only"

# Add dummy threads: 1 outbound, 1 unlabeled sent, 1 stopped in state
fg.add_thread("t_outbound", [{
    "id": "m1", "threadId": "t_outbound", "internalDate": "1000",
    "labelIds": ["SENT", "lbl_outbound"], "payload": {"headers": [{"name": "From", "value": "me"}]}
}])
fg.add_thread("t_unlabeled", [{
    "id": "m2", "threadId": "t_unlabeled", "internalDate": "1000",
    "labelIds": ["SENT"], "payload": {"headers": [{"name": "From", "value": "me"}]}
}])

# When include_unlabeled_threads is False:
cfg_no_unlabeled = {
    "include_labels": ["outbound"],
    "include_unlabeled_threads": False,
    "search_window_days": 60
}
state = {"threads": {}}
cands = candidate_ids(fg, labels, cfg_no_unlabeled, state)
assert "t_outbound" in cands
assert "t_unlabeled" not in cands, "Unlabeled thread must NOT be returned when include_unlabeled_threads is False"

# When include_unlabeled_threads is True:
cfg_with_unlabeled = {
    "include_labels": ["outbound"],
    "include_unlabeled_threads": True,
    "search_window_days": 60
}
cands_all = candidate_ids(fg, labels, cfg_with_unlabeled, state)
assert "t_outbound" in cands_all
assert "t_unlabeled" in cands_all

# Incomplete historical stop records get backfilled for dedup/pruning
enriched, changed = _enrich_stopped_entry(
    {"stopped": True},
    {"has_reply": True, "recipients": ["a@x.com"], "repliers": ["a@x.com"]},
    ts=12345,
)
assert changed
assert enriched["stopped_reason"] == "reply"
assert enriched["recipients"] == ["a@x.com"]
assert enriched["stopped_ts"] == 12345

print("All candidate_ids tests passed.")
