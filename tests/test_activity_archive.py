from __future__ import annotations

from activity_archive import ActivityArchive


def test_disabled_notification_status_is_recorded_without_outbox(tmp_path) -> None:
    archive = ActivityArchive(tmp_path / "events.sqlite3")
    event = {
        "event_id": "reaction-disabled",
        "event_type": "like",
        "discovered_at": "2026-07-12 00:00:00",
    }

    assert archive.append_event(event) is True
    archive.mark_event_notification_disabled("reaction_events", event["event_id"])

    with archive._connect() as conn:
        row = conn.execute(
            "SELECT notification_status FROM reaction_events WHERE event_id = ?",
            (event["event_id"],),
        ).fetchone()
        outbox_count = conn.execute("SELECT COUNT(*) AS total FROM notification_outbox").fetchone()["total"]

    assert row["notification_status"] == "disabled"
    assert outbox_count == 0
