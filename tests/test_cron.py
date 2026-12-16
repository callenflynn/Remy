from __future__ import annotations

from datetime import UTC, timedelta

from src.api.models import CronJob, new_id, utc_now
from src.worker import cron_service
from src.worker.cron_service import next_run_at, run_due_jobs
from tests.support import audit_events, auth


async def test_owner_cron_api_crud_and_validation(client, seeded) -> None:
    created = await client.post(
        "/v1/cron/jobs",
        json={
            "name": "Morning check",
            "prompt": "Summarize the latest updates.",
            "schedule": "0 9 * * *",
        },
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201, created.text
    job = created.json()
    assert job["name"] == "Morning check"
    assert job["enabled"] is True
    job_id = job["id"]

    denied = await client.post(
        "/v1/cron/jobs",
        json={"name": "Nope", "prompt": "Nope", "schedule": "0 9 * * *"},
        headers=auth("friend-secret"),
    )
    assert denied.status_code == 403
    assert (await client.get("/v1/cron/jobs", headers=auth("friend-secret"))).status_code == 403

    invalid = await client.post(
        "/v1/cron/jobs",
        json={"name": "Bad", "prompt": "Bad", "schedule": "not a cron"},
        headers=auth("owner-secret"),
    )
    assert invalid.status_code == 400

    listing = await client.get("/v1/cron/jobs", headers=auth("owner-secret"))
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [job_id]

    updated = await client.patch(
        f"/v1/cron/jobs/{job_id}",
        json={"name": "Evening check", "schedule": "30 18 * * *", "enabled": False},
        headers=auth("owner-secret"),
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Evening check"
    assert updated.json()["enabled"] is False

    deleted = await client.delete(
        f"/v1/cron/jobs/{job_id}", headers=auth("owner-secret")
    )
    assert deleted.status_code == 204
    assert (await client.get("/v1/cron/jobs", headers=auth("owner-secret"))).json() == []


async def test_cron_manual_run_uses_hermes_gateway(client, seeded, monkeypatch) -> None:
    calls: list[tuple[str, str]] = []

    class FakeGateway:
        def __init__(self, settings) -> None:
            self.settings = settings

        async def run_once(self, prompt, *, principal, conversation_id=None):
            calls.append((prompt, principal.subject_id))
            return "Scheduled answer"

    monkeypatch.setattr(cron_service, "HermesGateway", FakeGateway)
    created = await client.post(
        "/v1/cron/jobs",
        json={"name": "Check", "prompt": "Run the scheduled check.", "schedule": "*/5 * * * *"},
        headers=auth("owner-secret"),
    )
    assert created.status_code == 201
    job_id = created.json()["id"]
    original_next = created.json()["next_run_at"]

    run = await client.post(
        f"/v1/cron/jobs/{job_id}/run", headers=auth("owner-secret")
    )
    assert run.status_code == 200, run.text
    assert run.json()["status"] == "completed"
    assert run.json()["output"] == "Scheduled answer"
    assert calls == [("Run the scheduled check.", "owner")]

    listing = await client.get("/v1/cron/jobs", headers=auth("owner-secret"))
    stored = listing.json()[0]
    assert stored["last_status"] == "completed"
    assert stored["last_run_at"] is not None
    assert stored["next_run_at"] >= original_next
    events = await audit_events(seeded.database, action="cron.run")
    assert len(events) == 1
    assert events[0].decision == "allowed"


async def test_run_due_jobs_honors_enabled_due_and_records_failures(seeded) -> None:
    now = utc_now()
    due_id = new_id()
    future_id = new_id()
    disabled_id = new_id()
    async with seeded.database.Session() as session:
        session.add_all(
            [
                CronJob(
                    id=due_id,
                    owner_person_id=seeded.owner_id,
                    name="Due",
                    prompt="due prompt",
                    schedule="*/5 * * * *",
                    enabled=True,
                    next_run_at=now - timedelta(minutes=1),
                    created_at=now,
                    updated_at=now,
                ),
                CronJob(
                    id=future_id,
                    owner_person_id=seeded.owner_id,
                    name="Future",
                    prompt="future prompt",
                    schedule="*/5 * * * *",
                    enabled=True,
                    next_run_at=now + timedelta(hours=1),
                    created_at=now,
                    updated_at=now,
                ),
                CronJob(
                    id=disabled_id,
                    owner_person_id=seeded.owner_id,
                    name="Disabled",
                    prompt="disabled prompt",
                    schedule="*/5 * * * *",
                    enabled=False,
                    next_run_at=now - timedelta(minutes=1),
                    created_at=now,
                    updated_at=now,
                ),
            ]
        )
        await session.commit()

    seen: list[str] = []

    async def good_runner(prompt: str, principal, job_id: str) -> str:
        assert principal.subject_id == "owner"
        seen.append(prompt)
        return "ok"

    results = await run_due_jobs(
        seeded.database.Session, seeded.settings, runner=good_runner, now=now
    )
    assert [result.job_id for result in results] == [due_id]
    assert seen == ["due prompt"]
    async with seeded.database.Session() as session:
        due = await session.get(CronJob, due_id)
        future = await session.get(CronJob, future_id)
        assert due is not None and future is not None
        assert due.last_status == "completed"
        due_next = due.next_run_at
        if due_next.tzinfo is None:
            due_next = due_next.replace(tzinfo=UTC)
        assert due_next > now
        assert future.last_status is None

    async def leaking_failure(prompt: str, principal, job_id: str) -> str:
        raise RuntimeError("provider failed with sk-secret-value123")

    failing_id = new_id()
    async with seeded.database.Session() as session:
        session.add(
            CronJob(
                id=failing_id,
                owner_person_id=seeded.owner_id,
                name="Failing",
                prompt="fail prompt",
                schedule="*/5 * * * *",
                enabled=True,
                next_run_at=now - timedelta(minutes=1),
                created_at=now,
                updated_at=now,
            )
        )
        await session.commit()

    failed = await run_due_jobs(
        seeded.database.Session, seeded.settings, runner=leaking_failure, now=now
    )
    assert failed[0].status == "failed"
    assert failed[0].output is None
    async with seeded.database.Session() as session:
        job = await session.get(CronJob, failing_id)
        assert job is not None
        assert job.last_status == "failed"
        assert job.last_error == "Scheduled run failed."
        assert "sk-secret-value123" not in (job.last_error or "")


def test_next_run_is_timezone_aware_utc() -> None:
    base = utc_now()
    candidate = next_run_at("*/10 * * * *", base)
    assert candidate.tzinfo is not None
    assert candidate > base
    assert candidate.utcoffset() == timedelta(0)
