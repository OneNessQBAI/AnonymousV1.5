"""Tests for the event bus."""

from __future__ import annotations

import asyncio

from app.bus import EventBus


class TestEventBus:
    def test_publish_assigns_sequential_cursors(self):
        bus = EventBus()
        first = bus.publish("one", {})
        second = bus.publish("two", {})
        assert second.seq == first.seq + 1
        assert bus.cursor == second.seq

    def test_subscriber_receives_events(self):
        bus = EventBus()
        queue = bus.subscribe()
        bus.publish("command.output", {"line": "hello"})
        assert queue.qsize() == 1
        event = queue.get_nowait()
        assert event.type == "command.output"
        assert event.data["line"] == "hello"

    def test_unsubscribe_stops_delivery(self):
        bus = EventBus()
        queue = bus.subscribe()
        bus.unsubscribe(queue)
        bus.publish("one", {})
        assert queue.qsize() == 0

    def test_replay_returns_only_newer_events(self):
        bus = EventBus()
        bus.publish("one", {})
        marker = bus.cursor
        bus.publish("two", {})
        bus.publish("three", {})
        replayed = bus.replay(marker)
        assert [event.type for event in replayed] == ["two", "three"]

    def test_replay_from_zero_returns_history(self):
        bus = EventBus()
        bus.publish("one", {})
        bus.publish("two", {})
        assert len(bus.replay(0)) == 2

    def test_filter_by_task(self):
        bus = EventBus()
        bus.publish("one", {}, task_id="alpha")
        bus.publish("two", {}, task_id="beta")
        filtered = bus.filter(task_id="alpha")
        assert len(filtered) == 1
        assert filtered[0].task_id == "alpha"

    def test_filter_by_type(self):
        bus = EventBus()
        bus.publish("command.start", {})
        bus.publish("command.end", {})
        filtered = bus.filter(types=["command.end"])
        assert len(filtered) == 1

    def test_history_is_bounded(self):
        bus = EventBus(history=10)
        for index in range(50):
            bus.publish("tick", {"index": index})
        assert len(bus.history(limit=1000)) == 10

    def test_stream_replays_then_continues(self):
        async def scenario():
            bus = EventBus()
            bus.publish("old", {})
            cursor = bus.cursor
            bus.publish("new", {})

            seen = []
            async for event in bus.stream(cursor):
                seen.append(event.type)
                if len(seen) == 1:
                    break
            return seen

        assert asyncio.run(scenario()) == ["new"]
