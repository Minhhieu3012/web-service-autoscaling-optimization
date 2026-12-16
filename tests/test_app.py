import asyncio
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import main


class _GaugeSpy:
    def __init__(self, wrapped) -> None:
        self._wrapped = wrapped
        self.inc_count = 0
        self.peak = wrapped._value.get()
        self.min_seen = wrapped._value.get()

    @property
    def _value(self):
        return self._wrapped._value

    def inc(self, amount: float = 1.0) -> None:
        self.inc_count += 1
        self._wrapped.inc(amount)
        self._record()

    def dec(self, amount: float = 1.0) -> None:
        self._wrapped.dec(amount)
        self._record()

    def set(self, value: float) -> None:
        self._wrapped.set(value)
        self._record()

    def _record(self) -> None:
        current = self._wrapped._value.get()
        self.peak = max(self.peak, current)
        self.min_seen = min(self.min_seen, current)


@pytest.fixture(autouse=True)
def _reset_app_state(monkeypatch):
    monkeypatch.setattr(main, "MAX_CONCURRENT_WORKERS", 5)
    monkeypatch.setattr(main, "worker_semaphore", asyncio.Semaphore(5))
    monkeypatch.setattr(main, "_waiting_in_queue", 0)
    main.IN_FLIGHT_REQUESTS.set(0)
    main.QUEUE_LENGTH.set(0)


def _make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=main.app),
        base_url="http://test",
    )


def test_health_returns_200_and_does_not_count_in_flight(monkeypatch):
    in_flight_spy = _GaugeSpy(main.IN_FLIGHT_REQUESTS)
    monkeypatch.setattr(main, "IN_FLIGHT_REQUESTS", in_flight_spy)

    async def run():
        async with _make_client() as client:
            return await client.get("/health")

    resp = asyncio.run(run())

    assert resp.status_code == 200
    assert resp.json() == {"status": "healthy"}
    assert in_flight_spy.inc_count == 0
    assert in_flight_spy._value.get() == 0.0


def test_metrics_endpoint_exposed_and_does_not_count_in_flight(monkeypatch):
    in_flight_spy = _GaugeSpy(main.IN_FLIGHT_REQUESTS)
    monkeypatch.setattr(main, "IN_FLIGHT_REQUESTS", in_flight_spy)

    async def run():
        async with _make_client() as client:
            return await client.get("/metrics")

    resp = asyncio.run(run())

    assert resp.status_code == 200
    assert "app_in_flight_requests" in resp.text
    assert "app_queue_length" in resp.text
    assert in_flight_spy.inc_count == 0
    assert in_flight_spy._value.get() == 0.0


def test_cpu_endpoint_returns_200_and_restores_in_flight(monkeypatch):
    in_flight_spy = _GaugeSpy(main.IN_FLIGHT_REQUESTS)
    monkeypatch.setattr(main, "IN_FLIGHT_REQUESTS", in_flight_spy)

    async def run():
        async with _make_client() as client:
            return await client.get("/api/cpu", params={"iterations": 1000})

    resp = asyncio.run(run())

    assert resp.status_code == 200
    body = resp.json()
    assert body["endpoint"] == "cpu"
    assert body["iterations"] == 1000
    assert body["processing_time_seconds"] >= 0
    assert in_flight_spy.inc_count == 1
    assert in_flight_spy.peak == 1.0
    assert in_flight_spy._value.get() == 0.0


def test_queue_overload_returns_503_and_bounds_in_flight_to_workers(monkeypatch):
    monkeypatch.setattr(main, "MAX_CONCURRENT_WORKERS", 2)
    monkeypatch.setattr(main, "worker_semaphore", asyncio.Semaphore(2))
    in_flight_spy = _GaugeSpy(main.IN_FLIGHT_REQUESTS)
    queue_spy = _GaugeSpy(main.QUEUE_LENGTH)
    monkeypatch.setattr(main, "IN_FLIGHT_REQUESTS", in_flight_spy)
    monkeypatch.setattr(main, "QUEUE_LENGTH", queue_spy)

    async def run():
        async with _make_client() as client:
            tasks = [
                asyncio.create_task(
                    client.get(
                        "/api/queue",
                        params={"work_time": 0.2, "max_queue_limit": 3},
                    )
                )
                for _ in range(8)
            ]
            return await asyncio.gather(*tasks)

    responses = asyncio.run(run())
    statuses = [r.status_code for r in responses]

    assert statuses.count(200) == 5
    assert statuses.count(503) == 3
    assert in_flight_spy.peak <= 2.0
    assert in_flight_spy.peak == 2.0
    assert in_flight_spy._value.get() == 0.0
    assert main._waiting_in_queue == 0
    assert queue_spy._value.get() == 0.0
    assert queue_spy.min_seen >= 0.0


def test_queue_client_cancellation_restores_queue_counter_to_zero(monkeypatch):
    monkeypatch.setattr(main, "MAX_CONCURRENT_WORKERS", 1)
    monkeypatch.setattr(main, "worker_semaphore", asyncio.Semaphore(1))
    queue_spy = _GaugeSpy(main.QUEUE_LENGTH)
    monkeypatch.setattr(main, "QUEUE_LENGTH", queue_spy)

    async def run():
        async with _make_client() as client:
            blocker = asyncio.create_task(
                client.get("/api/queue", params={"work_time": 0.3, "max_queue_limit": 5})
            )
            for _ in range(100):
                if main.IN_FLIGHT_REQUESTS._value.get() >= 1.0:
                    break
                await asyncio.sleep(0.01)
            assert main.IN_FLIGHT_REQUESTS._value.get() == 1.0

            waiter = asyncio.create_task(
                client.get("/api/queue", params={"work_time": 0.1, "max_queue_limit": 5})
            )
            for _ in range(100):
                if main._waiting_in_queue >= 1:
                    break
                await asyncio.sleep(0.01)
            assert main._waiting_in_queue == 1

            assert queue_spy._value.get() == 1.0
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter

            # Immediately restored while blocker is still running
            assert main._waiting_in_queue == 0
            assert queue_spy._value.get() == 0.0

            blocker_resp = await blocker
            return blocker_resp

    blocker_resp = asyncio.run(run())

    assert blocker_resp.status_code == 200
    assert main._waiting_in_queue == 0
    assert queue_spy._value.get() == 0.0
    assert queue_spy.min_seen >= 0.0
    assert main.IN_FLIGHT_REQUESTS._value.get() == 0.0


def test_parse_max_concurrent_workers_accepts_positive_integer():
    assert main.parse_max_concurrent_workers("5") == 5


@pytest.mark.parametrize("raw", ["0", "-1"])
def test_parse_max_concurrent_workers_rejects_non_positive_values(raw):
    with pytest.raises(ValueError, match="MAX_CONCURRENT_WORKERS must be >= 1"):
        main.parse_max_concurrent_workers(raw)
