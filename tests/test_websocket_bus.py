import asyncio
import json
from uuid import uuid4

import pytest

from app.ws_bus import WebSocketBus, enabled


def test_pubsub_is_opt_in(monkeypatch):
    monkeypatch.delenv("XACIONA_WS_PUBSUB", raising=False)
    assert not enabled()
    monkeypatch.setenv("XACIONA_WS_PUBSUB", "1")
    assert enabled()
    monkeypatch.setenv("XACIONA_WS_PUBSUB", "invalid")
    with pytest.raises(RuntimeError):
        enabled()


def test_receive_deduplicates_and_rejects_invalid_envelopes():
    async def exercise():
        bus = WebSocketBus()
        received = []

        async def deliver(event):
            received.append(event)

        bus.deliver = deliver
        event = {"v": 1, "id": uuid4().hex, "origin": "other", "kind": "message",
                 "message": 1, "group": 2, "users": [3]}
        await bus.receive(json.dumps(dict(event, origin=bus.worker)))
        await bus.receive(json.dumps(dict(event, message=-1)))
        await bus.receive(json.dumps(dict(event, users=[True])))
        await bus.receive("{broken")
        await bus.receive(json.dumps(event))
        await bus.receive(json.dumps(event))
        assert received == [event]

    asyncio.run(exercise())


def test_notifications_contain_only_identifiers_and_chunk_recipients():
    async def exercise():
        bus = WebSocketBus()
        local, published = [], []

        async def deliver(event):
            local.append(event)

        async def publish(event):
            published.append(event)

        bus.deliver, bus.publish = deliver, publish
        await bus.notify(range(1, 1002), {"type": "message", "message": {
            "id": 8, "group_id": 9, "body": "private content"}})
        assert local == published
        assert [len(e["users"]) for e in published] == [500, 500, 1]
        assert all(set(e) == {"kind", "users", "message", "group"} for e in published)
        assert "private content" not in json.dumps(published)

    asyncio.run(exercise())


def test_publication_does_not_wait_for_local_resolution():
    async def exercise():
        bus = WebSocketBus()
        published = asyncio.Event()

        async def deliver(event):
            await published.wait()

        async def publish(event):
            published.set()

        bus.deliver, bus.publish = deliver, publish
        await asyncio.wait_for(bus.notify([1], {"type": "groups_changed"}), timeout=2)
        assert published.is_set()

    asyncio.run(exercise())
