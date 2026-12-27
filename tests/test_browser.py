"""The whole thing: a real browser on the demo site, decisions made through the dashboard API."""

import asyncio
import socket
from dataclasses import asdict

import httpx
import pytest

from copilot.app import running_copilot, serving
from copilot.config import Settings
from copilot.domain import DEMO_ME, Mode
from copilot.platforms import Overtaken
from meadow.app import create_site
from meadow.world import PERSONAS, Quirks, World


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def settings_for(tmp_path, site_port, **more):
    return Settings(
        _env_file=None,
        speed=0,
        port=free_port(),
        site_url=f"http://127.0.0.1:{site_port}",
        data_dir=tmp_path,
        **more,
    )


@pytest.fixture
async def stage(tmp_path):
    world = World(Quirks(latency=0), reply_delay=0.1)
    site_port = free_port()
    settings = settings_for(tmp_path, site_port)
    async with (
        serving(create_site(lambda: world), "127.0.0.1", site_port),
        running_copilot(settings) as copilot,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{settings.port}") as api,
    ):
        user = await copilot.accounts.register("me@example.com", "long enough")
        mine = await copilot.workspaces.of(user.id)
        await mine.store.set_me(DEMO_ME)
        form = {"email": "me@example.com", "password": "long enough"}
        assert (await api.post("/api/login", json=form)).status_code == 204
        yield world, mine, api


async def until(condition, timeout=30):
    async with asyncio.timeout(timeout):
        while not (result := await condition()):
            await asyncio.sleep(0.05)
        return result


async def test_autopilot_run_from_first_swipe_to_handoffs(stage):
    world, mine, api = stage
    await mine.store.set_mode(Mode.AUTOPILOT)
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
    assert state["totals"]["session"] == 2  # at the start, and when the site logged us out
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


async def like_emma(site):
    await site.sign_in()
    await site.page.get_by_test_id("like").click()
    await site.page.get_by_test_id("modal").wait_for()


async def test_message_read_by_the_open_page_is_still_found(stage):
    """If a chat is open, the site marks a new message as read at once: no badge, no dot."""
    world, mine, _ = stage
    site = mine.site
    await like_emma(site)
    assert await site.waiting_chats() == ["emma"]
    await site.read_chat("emma")
    await site.send("emma", "Hi!", True, None)

    async def read_by_page():
        chat = world.chats["emma"]
        return len(chat.messages) == 2 and not chat.unread

    await until(read_by_page)
    await asyncio.sleep(1.2)  # let the page refresh, so that the badge is gone for sure
    assert await site.page.locator(".badge").count() == 0
    assert await site.waiting_chats() == ["emma"]
    await site.read_chat("emma")
    assert await site.waiting_chats() == []


async def test_nothing_is_sent_if_they_write_while_we_type(stage):
    world, mine, _ = stage
    site = mine.site
    await like_emma(site)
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
    settings = settings_for(tmp_path, free_port(), signup=True)
    base = f"http://127.0.0.1:{settings.port}"
    async with httpx.AsyncClient(base_url=base, timeout=None) as client, asyncio.timeout(20):
        async with running_copilot(settings):
            form = {"email": "me@example.com", "password": "long enough"}
            await client.post("/api/signup", json=form)
            stream = await client.send(client.build_request("GET", "/api/changes"), stream=True)
            assert stream.status_code == 200
            closing = asyncio.get_running_loop().time()
        assert asyncio.get_running_loop().time() - closing < 5
        await stream.aclose()


async def test_two_people_and_a_restart(tmp_path):
    """Everybody has their own chats, and work goes on by itself after a restart."""
    worlds = []

    def new_world():
        worlds.append(World(Quirks(latency=0), reply_delay=0.1))
        return worlds[-1]

    site_port = free_port()
    settings = settings_for(tmp_path, site_port, signup=True)
    base = f"http://127.0.0.1:{settings.port}"
    me = asdict(DEMO_ME)
    async with (
        serving(create_site(new_world), "127.0.0.1", site_port),
        httpx.AsyncClient(base_url=base) as ann,
        httpx.AsyncClient(base_url=base) as bob,
    ):

        async def swiped(api, least):
            totals = (await api.get("/api/state")).json()["totals"]
            return totals.get("like", 0) + totals.get("pass", 0) >= least

        async with running_copilot(settings):
            for api, email in ((ann, "ann@example.com"), (bob, "bob@example.com")):
                form = {"email": email, "password": "long enough"}
                assert (await api.post("/api/signup", json=form)).status_code == 204
                assert (await api.post("/api/start")).status_code == 422  # no profile yet
                assert (await api.put("/api/me", json=me)).status_code == 204
            await ann.post("/api/start")
            await until(lambda: swiped(ann, 1))
            assert (await bob.get("/api/state")).json()["chats"] == []
        async with running_copilot(settings):
            state = (await ann.get("/api/state")).json()  # still logged in, still working
            assert state["running"] and state["me"]["name"] == DEMO_ME.name
            await until(lambda: swiped(ann, len(PERSONAS)))
            state = (await bob.get("/api/state")).json()
            assert not state["running"] and state["chats"] == []


async def test_handoff_actions_are_checked(stage):
    _, _, api = stage
    assert (await api.post("/api/handoffs/nobody", json={"action": "dismiss"})).status_code == 409
    assert (await api.post("/api/handoffs/x", json={"action": "hack"})).status_code == 422


async def test_marked_as_ai_before_the_first_letter(stage):
    _, mine, _ = stage
    site = mine.site
    await like_emma(site)
    await site.waiting_chats()
    human, marks = site._site._human, []
    type_text = human.type

    async def watched(field, text):
        marks.append(await site.page.get_by_test_id("mark-ai").is_checked())
        await type_text(field, text)

    human.type = watched
    await site.send("emma", "Written by the copilot", True, None)
    await site.send("emma", "Written by its owner", False, None)
    assert marks == [True, False]
    assert await site.page.get_by_text("Written by AI", exact=True).count() == 2  # box and label


async def test_criteria_are_checked_and_saved(stage):
    _, _, api = stage
    me = asdict(DEMO_ME)
    me["looking_for"] |= {"age_from": 40, "age_to": 30}
    assert (await api.put("/api/me", json=me)).status_code == 422
    me["looking_for"] |= {"age_to": 50, "wants": [" sings "]}
    assert (await api.put("/api/me", json=me)).status_code == 204
    saved = (await api.get("/api/state")).json()["me"]["looking_for"]
    assert (saved["age_from"], saved["wants"]) == (40, ["sings"])
