"""In-memory fake Gmail API service for offline simulation and unit testing."""
import base64
import email
from email.message import EmailMessage


class FakeGmail:
    def __init__(self, my_email="user@example.com", clock=None):
        self.my_email = my_email.lower()
        self.clock = clock
        self._labels = [
            {"id": "INBOX", "name": "INBOX", "type": "system"},
            {"id": "SENT", "name": "SENT", "type": "system"},
            {"id": "DRAFT", "name": "DRAFT", "type": "system"},
            {"id": "UNREAD", "name": "UNREAD", "type": "system"},
            {"id": "lbl_outbound", "name": "outbound", "type": "user"},
            {"id": "lbl_interviews", "name": "interviews", "type": "user"},
            {"id": "lbl_scheduled", "name": "scheduled", "type": "user"},
            {"id": "lbl_warm_leads", "name": "warm leads", "type": "user"},
            {"id": "lbl_stop", "name": "followup-stop", "type": "user"},
            {"id": "lbl_active", "name": "followup-active", "type": "user"},
        ]
        self._next_label_id = 100
        self._next_msg_id = 1000
        self._next_draft_id = 5000
        self._threads_data = {}  # tid -> {"id": tid, "messages": [...]}
        self._drafts_data = {}   # draft_id -> {"id": draft_id, "message": msg_dict}
        self.sent_actions = []  # list of all sent/drafted events for assertion

    def _now_ts(self):
        if self.clock is not None:
            return self.clock.time()
        import time
        return time.time()

    def add_thread(self, tid, messages):
        self._threads_data[tid] = {"id": tid, "messages": list(messages)}

    def users(self):
        return self

    def getProfile(self, userId="me"):
        class Req:
            def __init__(req_self, email_addr):
                req_self.email_addr = email_addr
            def execute(req_self):
                return {"emailAddress": req_self.email_addr}
        return Req(self.my_email)

    def labels_resource(self):
        return FakeLabelsResource(self)

    def labels(self):
        return self.labels_resource()

    def threads_resource(self):
        return FakeThreadsResource(self)

    def threads(self):
        return self.threads_resource()

    def messages_resource(self):
        return FakeMessagesResource(self)

    def messages(self):
        return self.messages_resource()

    def drafts_resource(self):
        return FakeDraftsResource(self)

    def drafts(self):
        return self.drafts_resource()

    # Simulation helper to simulate user reviewing and sending drafts in Gmail
    def send_draft(self, draft_id, send_ts=None):
        if draft_id not in self._drafts_data:
            return None
        draft = self._drafts_data.pop(draft_id)
        msg = draft["message"]
        tid = msg["threadId"]
        if send_ts is None:
            send_ts = self._now_ts()
        # update draft message to sent message in thread
        msg["internalDate"] = str(int(send_ts * 1000))
        msg["labelIds"] = [l for l in msg.get("labelIds", []) if l != "DRAFT"]
        if "SENT" not in msg["labelIds"]:
            msg["labelIds"].append("SENT")
        return msg

    def send_all_drafts(self, send_ts=None):
        draft_ids = list(self._drafts_data.keys())
        sent = []
        for did in draft_ids:
            sent.append(self.send_draft(did, send_ts))
        return sent


class FakeLabelsResource:
    def __init__(self, fake_gmail):
        self.fg = fake_gmail

    def list(self, userId="me"):
        class Req:
            def __init__(req_self, labels):
                req_self.labels = labels
            def execute(req_self):
                return {"labels": [dict(l) for l in req_self.labels]}
        return Req(self.fg._labels)

    def create(self, userId="me", body=None):
        class Req:
            def __init__(req_self, fg, name):
                req_self.fg = fg
                req_self.name = name
            def execute(req_self):
                lid = f"lbl_{req_self.fg._next_label_id}"
                req_self.fg._next_label_id += 1
                entry = {"id": lid, "name": req_self.name, "type": "user"}
                req_self.fg._labels.append(entry)
                return entry
        return Req(self.fg, body.get("name"))


class FakeThreadsResource:
    def __init__(self, fake_gmail):
        self.fg = fake_gmail

    def list(self, userId="me", pageToken=None, q=None, labelIds=None):
        class Req:
            def __init__(req_self, fg, q, labelIds):
                req_self.fg = fg
                req_self.q = q
                req_self.labelIds = labelIds or []
            def execute(req_self):
                matched = []
                for tid, thread in req_self.fg._threads_data.items():
                    msgs = thread.get("messages", [])
                    if not msgs:
                        continue
                    # Match labelIds
                    if req_self.labelIds:
                        thread_labels = {lbl for m in msgs for lbl in m.get("labelIds", [])}
                        if not any(req_lbl in thread_labels for req_lbl in req_self.labelIds):
                            continue
                    # If query contains in:sent
                    if req_self.q and "in:sent" in req_self.q:
                        has_sent = any(
                            "SENT" in m.get("labelIds", []) or
                            req_self.fg.my_email in [h["value"].lower() for h in m.get("payload", {}).get("headers", []) if h["name"].lower() == "from"]
                            for m in msgs
                        )
                        if not has_sent:
                            continue
                    matched.append({"id": tid})
                return {"threads": matched, "nextPageToken": None}
        return Req(self.fg, q, labelIds)

    def get(self, userId="me", id=None, format=None, metadataHeaders=None):
        class Req:
            def __init__(req_self, fg, tid):
                req_self.fg = fg
                req_self.tid = tid
            def execute(req_self):
                if req_self.tid not in req_self.fg._threads_data:
                    return {"id": req_self.tid, "messages": []}
                # Return deep copy of thread dict
                import copy
                return copy.deepcopy(req_self.fg._threads_data[req_self.tid])
        return Req(self.fg, id)

    def modify(self, userId="me", id=None, body=None):
        class Req:
            def __init__(req_self, fg, tid, body):
                req_self.fg = fg
                req_self.tid = tid
                req_self.body = body or {}
            def execute(req_self):
                add = set(req_self.body.get("addLabelIds", []))
                remove = set(req_self.body.get("removeLabelIds", []))
                if req_self.tid in req_self.fg._threads_data:
                    for m in req_self.fg._threads_data[req_self.tid]["messages"]:
                        cur = set(m.get("labelIds", []))
                        cur = (cur | add) - remove
                        m["labelIds"] = list(cur)
                return {"id": req_self.tid}
        return Req(self.fg, id, body)


def _decode_email_raw(raw_b64):
    raw_bytes = base64.urlsafe_b64decode(raw_b64.encode("ascii"))
    msg = email.message_from_bytes(raw_bytes)
    headers = []
    for k, v in msg.items():
        headers.append({"name": k, "value": v})
    plain = ""
    body_html = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if ctype == "text/plain":
                plain = part.get_payload(decode=True).decode("utf-8", errors="replace")
            elif ctype == "text/html":
                body_html = part.get_payload(decode=True).decode("utf-8", errors="replace")
    else:
        plain = msg.get_payload(decode=True).decode("utf-8", errors="replace")
    return headers, plain, body_html


class FakeMessagesResource:
    def __init__(self, fake_gmail):
        self.fg = fake_gmail

    def send(self, userId="me", body=None):
        class Req:
            def __init__(req_self, fg, body):
                req_self.fg = fg
                req_self.body = body or {}
            def execute(req_self):
                tid = req_self.body.get("threadId")
                raw = req_self.body.get("raw", "")
                headers, plain, body_html = _decode_email_raw(raw)
                mid = f"m_{req_self.fg._next_msg_id}"
                req_self.fg._next_msg_id += 1
                now_ts = req_self.fg._now_ts()
                msg_entry = {
                    "id": mid,
                    "threadId": tid,
                    "internalDate": str(int(now_ts * 1000)),
                    "labelIds": ["SENT"],
                    "snippet": plain[:100],
                    "payload": {"headers": headers},
                    "_plain": plain,
                    "_html": body_html,
                }
                if tid in req_self.fg._threads_data:
                    req_self.fg._threads_data[tid]["messages"].append(msg_entry)
                req_self.fg.sent_actions.append({
                    "action": "send",
                    "threadId": tid,
                    "msgId": mid,
                    "timestamp": now_ts,
                    "plain": plain,
                    "html": body_html,
                    "headers": {h["name"]: h["value"] for h in headers},
                })
                return {"id": mid, "threadId": tid}
        return Req(self.fg, body)


class FakeDraftsResource:
    def __init__(self, fake_gmail):
        self.fg = fake_gmail

    def create(self, userId="me", body=None):
        class Req:
            def __init__(req_self, fg, body):
                req_self.fg = fg
                req_self.body = body or {}
            def execute(req_self):
                msg_obj = req_self.body.get("message", {})
                tid = msg_obj.get("threadId")
                raw = msg_obj.get("raw", "")
                headers, plain, body_html = _decode_email_raw(raw)
                did = f"d_{req_self.fg._next_draft_id}"
                req_self.fg._next_draft_id += 1
                mid = f"m_{req_self.fg._next_msg_id}"
                req_self.fg._next_msg_id += 1
                now_ts = req_self.fg._now_ts()
                msg_entry = {
                    "id": mid,
                    "threadId": tid,
                    "internalDate": str(int(now_ts * 1000)),
                    "labelIds": ["DRAFT"],
                    "snippet": plain[:100],
                    "payload": {"headers": headers},
                    "_plain": plain,
                    "_html": body_html,
                    "_draft_id": did,
                }
                if tid in req_self.fg._threads_data:
                    req_self.fg._threads_data[tid]["messages"].append(msg_entry)
                draft_obj = {"id": did, "message": msg_entry}
                req_self.fg._drafts_data[did] = draft_obj
                req_self.fg.sent_actions.append({
                    "action": "draft",
                    "draftId": did,
                    "threadId": tid,
                    "msgId": mid,
                    "timestamp": now_ts,
                    "plain": plain,
                    "html": body_html,
                    "headers": {h["name"]: h["value"] for h in headers},
                })
                return draft_obj
        return Req(self.fg, body)
