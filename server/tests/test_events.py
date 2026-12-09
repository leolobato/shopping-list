import asyncio

from shopping_server.events import EventsHub


async def test_publish_reaches_only_household_subscribers():
    hub = EventsHub()
    with hub.subscribe("h1") as a, hub.subscribe("h1") as b, hub.subscribe("h2") as c:
        hub.publish("h1", 5)
        assert a.get_nowait() == 5
        assert b.get_nowait() == 5
        assert c.empty()


async def test_unsubscribe_on_exit():
    hub = EventsHub()
    with hub.subscribe("h1"):
        assert hub.subscriber_count("h1") == 1
    assert hub.subscriber_count("h1") == 0
    hub.publish("h1", 1)  # no subscribers: no error


async def test_slow_subscriber_keeps_latest():
    hub = EventsHub()
    with hub.subscribe("h1") as q:
        for seq in range(1, 40):
            hub.publish("h1", seq)
        drained = []
        while not q.empty():
            drained.append(q.get_nowait())
        assert drained[-1] == 39


async def test_waiting_subscriber_wakes():
    hub = EventsHub()
    with hub.subscribe("h1") as q:
        waiter = asyncio.create_task(q.get())
        await asyncio.sleep(0)
        hub.publish("h1", 3)
        assert await asyncio.wait_for(waiter, 1) == 3
