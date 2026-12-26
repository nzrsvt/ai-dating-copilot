"""The whole thing: a real browser on the demo site, decisions made through the dashboard API."""

import asyncio
import socket

import httpx
import pytest

from copilot.app import running_copilot, serving
from copilot.config import Settings
from copilot.domain import Mode
from copilot.platforms import Overtaken
from meadow.app import create_site
from meadow.world import Quirks, World


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
async def stage(tmp_path):
    world = World(Quirks(latency=0), reply_delay=0.1)
    site_port, port = free_port(), free_port()
    settings = Settings(
        _env_file=None,
        headless=True,
        speed=0,
        port=port,
        site_url=f"http://127.0.0.1:{site_port}",
        database=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    async with (
        serving(create_site(world), "127.0.0.1", site_port),
        running_copilot(settings) as copilot,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as api,
    ):
        yield world, copilot, api


async def until(condition, timeout=30):
    async with asyncio.timeout(timeout):
        while not (result := await condition()):
            await asyncio.sleep(0.05)
        return result


async def test_autopilot_run_from_first_swipe_to_handoffs(stage):
    world, copilot, api = stage
    await copilot.store.set_mode(Mode.AUTOPILOT)
    await api.post("/api/start")

    async def four_handoffs():
        state = (await api.get("/api/state")).json()
        return state if len(state["handoffs"]) == 4 and "deck" in state["totals"] else None

    state = await until(four_handoffs)
    kinds = {h["name"]: h["kind"] for h in state["handoffs"]}
    assert kinds == {
        "Vera": "scam",
        "Olha": "missing_fact",
        "Nina": "meeting",
        "Tetiana": "bot_question",
    }
    assert world.deck == []
    assert "vera" in world.chats and not any(m.author == "me" for m in world.chats["vera"].messages)
    assert "dana" not in world.chats  # nothing in common, so never liked
    assert state["totals"]["session"] == 1  # the site logged us out once
    assert "error" not in state["totals"]
    mine = [m for chat in world.chats.values() for m in chat.messages if m.author == "me"]
    assert mine and all(m.ai for m in mine)

    # Teach it the missing fact and answer the bot question ourselves.
    await api.post("/api/handoffs/olha", json={"action": "answer", "text": "I have a cat, Pixel."})
    await api.post("/api/handoffs/tetiana", json={"action": "reply", "text": "I use a copilot."})

    async def both_answered():
        texts = [world.chats[c].messages for c in ("olha", "tetiana")]
        return any("Pixel" in m.text for m in texts[0]) and texts[1][-1].author == "me"

    await until(both_answered)
    assert world.chats["tetiana"].messages[-1].ai is False


async def like_emma(copilot):
    await copilot.page.get_by_test_id("like").click()
    await copilot.page.get_by_test_id("modal").wait_for()


async def test_message_read_by_the_open_page_is_still_found(stage):
    """If a chat is open, the site marks a new message as read at once: no badge, no dot."""
    world, copilot, _ = stage
    site = copilot.platform
    await like_emma(copilot)
    assert await site.waiting_chats() == ["emma"]
    await site.read_chat("emma")
    await site.send("emma", "Hi!", True, None)

    async def read_by_page():
        chat = world.chats["emma"]
        return len(chat.messages) == 2 and not chat.unread

    await until(read_by_page)
    await asyncio.sleep(1.2)  # let the page refresh, so that the badge is gone for sure
    assert await copilot.page.locator(".badge").count() == 0
    assert await site.waiting_chats() == ["emma"]
    await site.read_chat("emma")
    assert await site.waiting_chats() == []


async def test_nothing_is_sent_if_they_write_while_we_type(stage):
    world, copilot, _ = stage
    site = copilot.platform
    await like_emma(copilot)
    await site.waiting_chats()
    await site.send("emma", "Hi!", True, None)

    async def replied():
        return len(await site.read_chat("emma")) == 2

    await until(replied)
    with pytest.raises(Overtaken):
        await site.send("emma", "Too late", True, "m1")
    assert [m.text for m in world.chats["emma"].messages if m.author == "me"] == ["Hi!"]


async def test_drafts_wait_for_a_decision(stage):
    world, _, api = stage
    await api.post("/api/start")

    async def a_draft():
        return (await api.get("/api/state")).json()["drafts"]

    draft = (await until(a_draft))[0]
    assert not any(m.author == "me" for c in world.chats.values() for m in c.messages)
    edited = {"action": "approve", "text": "My own words"}
    assert (await api.post(f"/api/drafts/{draft['id']}", json=edited)).status_code == 204
    assert (await api.post(f"/api/drafts/{draft['id']}", json=edited)).status_code == 409

    async def sent():
        return [m for c in world.chats.values() for m in c.messages if m.author == "me"]

    assert [(m.text, m.ai) for m in await until(sent)] == [("My own words", False)]


async def test_an_open_dashboard_does_not_block_shutdown(tmp_path):
    site_port, port = free_port(), free_port()
    settings = Settings(
        _env_file=None,
        headless=True,
        speed=0,
        port=port,
        site_url=f"http://127.0.0.1:{site_port}",
        database=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    async with (
        serving(create_site(World()), "127.0.0.1", site_port),
        httpx.AsyncClient(timeout=None) as client,
        asyncio.timeout(20),
    ):
        async with running_copilot(settings):
            request = client.build_request("GET", f"http://127.0.0.1:{port}/api/changes")
            stream = await client.send(request, stream=True)
            closing = asyncio.get_running_loop().time()
        assert asyncio.get_running_loop().time() - closing < 5
        await stream.aclose()


async def test_handoff_actions_are_checked(stage):
    _, _, api = stage
    assert (await api.post("/api/handoffs/nobody", json={"action": "dismiss"})).status_code == 409
    assert (await api.post("/api/handoffs/x", json={"action": "hack"})).status_code == 422
