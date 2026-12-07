import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import health  # noqa: E402

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)


class Resp:
    def __init__(self, credits, usage):
        self.body = {"data": {"total_credits": credits, "total_usage": usage}}

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class Session:
    def __init__(self, credits=100, usage=10):
        self.credits, self.usage = credits, usage

    def get(self, url, headers, timeout):
        return Resp(self.credits, self.usage)


def make_data(tmp, hours_since_poll=2, attempts=(), function=None, unlabelled_hours=None, model_failures=0):
    data = Path(tmp)
    (data / "archive").mkdir(parents=True)
    conn = sqlite3.connect(data / "archive" / "polls.db")
    conn.execute("CREATE TABLE poll (polled_at TEXT, ok INTEGER)")
    when = (NOW - dt.timedelta(hours=hours_since_poll)).strftime("%Y-%m-%d %H:%M:%S")
    conn.executemany("INSERT INTO poll VALUES (?, ?)", [(when, 1)] * 10)
    conn.commit(); conn.close()
    (data / "router_store").mkdir()
    (data / "router_store" / "abc12345.json").write_text(json.dumps(
        {"examples": [{}] * 20, "function": function, "synthesis_attempts": list(attempts)}))
    models = [{"model": "m", "success": i >= model_failures, "error": "X" if i < model_failures else None}
              for i in range(10)]
    (data / "router_store" / "router_runs.jsonl").write_text(
        json.dumps({"record_type": "fast_path_observation", "models": models}) + "\n")
    changes = [{"check": "A | news", "poll_id": 1, "polled_at": (NOW - dt.timedelta(hours=5)).isoformat()}]
    labels = [{"key": "A | news#1", "label": "irrelevant", "polled_at": changes[0]["polled_at"], "a_agreed": True}]
    if unlabelled_hours is not None:
        changes.append({"check": "B | news", "poll_id": 2,
                        "polled_at": (NOW - dt.timedelta(hours=unlabelled_hours)).isoformat()})
    (data / "changes.jsonl").write_text("".join(json.dumps(c) + "\n" for c in changes))
    (data / "labels.jsonl").write_text("".join(json.dumps(l) + "\n" for l in labels))
    return data


def grades(checks):
    return {name: grade for name, grade, _ in checks}


def test_all_green(tmp_path):
    overall, checks = health.run(make_data(tmp_path), "k", NOW, Session())
    assert overall == health.GREEN, checks


def test_the_december_fault_is_red(tmp_path):
    failed = [{"outcome": "REMOTE_ERROR", "error": "OPENROUTER_EMPTY_CONTENT", "error_detail": "1024 of 1024 were reasoning"}] * 5
    overall, checks = health.run(make_data(tmp_path, attempts=failed), "k", NOW, Session())
    assert overall == health.RED and grades(checks)["code writing"] == health.RED
    text = dict((n, t) for n, _, t in checks)["code writing"]
    assert "5 attempts" in text and "1024 of 1024" in text


def test_rejected_code_is_not_a_fault(tmp_path):
    rejected = [{"outcome": "REJECTED"}] * 5
    _, checks = health.run(make_data(tmp_path, attempts=rejected), "k", NOW, Session())
    assert grades(checks)["code writing"] == health.GREEN


def test_stale_polling_low_credit_and_late_labels(tmp_path):
    data = make_data(tmp_path, hours_since_poll=40, unlabelled_hours=30, model_failures=6)
    overall, checks = health.run(data, "k", NOW, Session(credits=10, usage=8.5))
    g = grades(checks)
    assert (g["polling"], g["labelling"], g["credit"], g["model calls"]) == (health.RED,) * 4


def test_spend_rate_is_tracked_between_runs(tmp_path):
    data = make_data(tmp_path)
    health.run(data, "k", NOW, Session(credits=100, usage=10))            # balance 90
    later = NOW + dt.timedelta(days=1)
    _, checks = health.run(data, "k", later, Session(credits=100, usage=15))  # spent 5 in a day
    credit = [c for c in checks if c[0] == "credit"][0]
    assert credit[1] == health.AMBER and "$5.00/day" in credit[2]


def test_no_key_is_amber_not_red(tmp_path):
    _, checks = health.run(make_data(tmp_path), None, NOW, Session())
    assert grades(checks)["credit"] == health.AMBER
