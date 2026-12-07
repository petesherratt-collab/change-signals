"""Health check for the daily run: grade each part green, amber or red, and fail on red.

    python tools/health.py --data data --out data/health.md

Added 2026-12-06 after a fault went unseen for two weeks: every attempt to write
code for step A failed (51 of 52, replies cut off by a token limit), and nothing
looked. A red check exits non-zero, so the GitHub Actions run fails and GitHub
emails the owner. Amber is reported but does not fail the run.

Checks:
- polling: hours since the last successful poll; share of pages failing in the latest run
- model calls: share of racing-model calls that failed since the last check
- code writing: consecutive failed attempts to write code for a shape (the 2026-12 fault)
- labelling: changes not labelled more than a day after they were found
- credit: OpenRouter balance, and spending per day since the last check
- agreement: how often the racing models agreed in the last 7 days (a sudden drop can mean
  a model changed)

State (last balance, last log position) is kept in data/health_state.json.
"""

from __future__ import annotations

import argparse
from collections import Counter
import datetime as dt
import json
import os
from pathlib import Path
import sqlite3
import sys

import requests

GREEN, AMBER, RED = "green", "amber", "red"
ORDER = {GREEN: 0, AMBER: 1, RED: 2}
CREDITS_URL = "https://openrouter.ai/api/v1/credits"


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(text):
    """ISO time; one without a zone is taken as UTC."""
    value = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def check_polling(data, now):
    db = Path(data) / "archive" / "polls.db"
    if not db.exists():
        return RED, "no archive found"
    conn = sqlite3.connect(db)
    last_ok = conn.execute("SELECT max(polled_at) FROM poll WHERE ok = 1").fetchone()[0]
    latest = conn.execute("SELECT max(polled_at) FROM poll").fetchone()[0]
    run = conn.execute("SELECT count(*), sum(ok) FROM poll WHERE polled_at >= datetime(?, '-30 minutes')",
                       (latest,)).fetchone() if latest else (0, 0)
    conn.close()
    if not last_ok:
        return RED, "no successful poll recorded"
    hours = (now - parse_time(last_ok)).total_seconds() / 3600
    total, ok = run[0] or 0, run[1] or 0
    failing = (total - ok) / total if total else 0
    text = f"last successful poll {hours:.0f} h ago; latest run {ok}/{total} pages fetched"
    if hours > 30 or failing > 0.5:
        return RED, text
    if failing > 0.2:
        return AMBER, text
    return GREEN, text


def read_log(data, start):
    path = Path(data) / "router_store" / "router_runs.jsonl"
    if not path.exists():
        return [], 0
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(l) for l in lines[start:] if l.strip()], len(lines)


def check_model_calls(records):
    calls = [m for r in records if r.get("record_type") == "fast_path_observation" for m in r.get("models", [])]
    if not calls:
        return GREEN, "no racing calls since the last check"
    failed = [m for m in calls if not m.get("success")]
    share = len(failed) / len(calls)
    common = Counter(m.get("error") for m in failed).most_common(1)
    text = f"{len(failed)}/{len(calls)} racing calls failed" + (f" (mostly {common[0][0]})" if common else "")
    return (RED if share > 0.5 else AMBER if share > 0.2 else GREEN), text


def check_code_writing(data, patience=3):
    store = Path(data) / "router_store"
    worst, notes = GREEN, []
    for path in sorted(store.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        attempts = record.get("synthesis_attempts", [])
        streak = 0
        for attempt in reversed(attempts):
            if attempt.get("outcome") != "REMOTE_ERROR":
                break
            streak += 1
        name = path.stem[:8]
        if record.get("function"):
            notes.append(f"{name}: code adopted")
        elif streak >= patience:
            last = attempts[-1]
            worst = RED
            notes.append(f"{name}: last {streak} attempts to write code failed with {last.get('error')}"
                         + (f" ({last['error_detail']})" if last.get("error_detail") else ""))
        else:
            rejected = sum(a.get("outcome") == "REJECTED" for a in attempts)
            notes.append(f"{name}: no code yet; {len(record.get('examples', []))} agreed examples, "
                         f"{len(attempts)} attempts ({rejected} rejected by the check)")
    return worst, "; ".join(notes) or "no shapes yet"


def check_labelling(data, now):
    changes_path, labels_path = Path(data) / "changes.jsonl", Path(data) / "labels.jsonl"
    if not changes_path.exists():
        return GREEN, "no changes yet"
    changes = [json.loads(l) for l in changes_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    labels = [json.loads(l) for l in labels_path.read_text(encoding="utf-8").splitlines() if l.strip()] \
        if labels_path.exists() else []
    done = {r["key"] for r in labels}
    late = [c for c in changes if f"{c['check']}#{c['poll_id']}" not in done
            and (now - parse_time(c["polled_at"])).total_seconds() > 86400]
    unusable = sum(r.get("label") is None for r in labels)
    text = f"{len(labels)} labelled, {len(late)} unlabelled after a day, {unusable} without a usable label"
    if late:
        return RED, text
    return (AMBER if unusable else GREEN), text


def check_credit(api_key, state, now, session=requests):
    if not api_key:
        return AMBER, "no API key in this run, so credit was not checked", None
    try:
        response = session.get(CREDITS_URL, headers={"Authorization": f"Bearer {api_key}"}, timeout=20)
        response.raise_for_status()
        body = response.json()["data"]
        balance = float(body["total_credits"]) - float(body["total_usage"])
    except Exception as exc:  # the check must never break the run
        return AMBER, f"could not read the balance ({type(exc).__name__})", None
    text = f"balance ${balance:.2f}"
    grade = RED if balance < 2 else AMBER if balance < 5 else GREEN
    previous = state.get("balance")
    if previous is not None and state.get("balance_at"):
        days = max((now - parse_time(state["balance_at"])).total_seconds() / 86400, 1 / 24)
        spent = previous - balance
        if spent > 0:
            per_day = spent / days
            text += f"; spent ${spent:.2f} in {days:.1f} days (${per_day:.2f}/day)"
            if per_day > 3 and grade == GREEN:
                grade = AMBER
    return grade, text, balance


def check_agreement(data, now):
    path = Path(data) / "labels.jsonl"
    if not path.exists():
        return GREEN, "no labels yet"
    recent = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    recent = [r for r in recent if (now - parse_time(r["polled_at"])).days < 7 and r.get("a_agreed") is not None]
    if len(recent) < 10:
        return GREEN, f"{len(recent)} step-A answers in the last 7 days (too few to judge)"
    share = sum(r["a_agreed"] for r in recent) / len(recent)
    return (AMBER if share < 0.4 else GREEN), f"step-A models agreed on {share:.0%} of {len(recent)} changes in 7 days"


def run(data, api_key, now=None, session=requests):
    now = now or now_utc()
    state_path = Path(data) / "health_state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    records, log_end = read_log(data, state.get("log_lines", 0))
    credit_grade, credit_text, balance = check_credit(api_key, state, now, session)
    checks = [
        ("polling", *check_polling(data, now)),
        ("model calls", *check_model_calls(records)),
        ("code writing", *check_code_writing(data)),
        ("labelling", *check_labelling(data, now)),
        ("credit", credit_grade, credit_text),
        ("agreement", *check_agreement(data, now)),
    ]
    state["log_lines"] = log_end
    if balance is not None:
        state.update({"balance": balance, "balance_at": now.isoformat()})
    state_path.write_text(json.dumps(state, indent=1))
    overall = max((c[1] for c in checks), key=ORDER.get)
    return overall, checks


def report(overall, checks, now):
    icon = {GREEN: "🟢", AMBER: "🟠", RED: "🔴"}
    lines = [f"# Health: {icon[overall]} {overall.upper()}", "", f"Checked {now:%Y-%m-%d %H:%M} UTC.", "",
             "| check | state | detail |", "|---|---|---|"]
    lines += [f"| {name} | {icon[grade]} {grade} | {text} |" for name, grade, text in checks]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    now = now_utc()
    overall, checks = run(args.data, os.getenv("OPENROUTER_API_KEY"), now)
    text = report(overall, checks, now)
    Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    output = os.getenv("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"status={overall}\n")


if __name__ == "__main__":
    main()
