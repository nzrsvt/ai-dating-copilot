"""Accounts and billing, against a stand-in for Stripe's API."""

import hashlib
import hmac
import json
import socket
import time
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI, Request

from copilot.accounts import Accounts, TooManyAttempts
from copilot.app import running_copilot, serving
from copilot.billing import Billing
from copilot.billing_plans import Plan
from copilot.config import Settings

LOGIN = {"email": "me@example.com", "password": "long enough"}


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@asynccontextmanager
async def server(tmp_path, billing_url=None, **more):
    settings = Settings(_env_file=None, port=free_port(), data_dir=tmp_path, **more)
    async with (
        running_copilot(settings, billing_url=billing_url) as copilot,
        httpx.AsyncClient(base_url=f"http://127.0.0.1:{settings.port}") as api,
    ):
        yield copilot, api


async def test_nothing_is_visible_without_logging_in(tmp_path):
    async with server(tmp_path) as (copilot, api):
        assert (await api.get("/")).status_code == 200
        for method, path in (
            ("GET", "state"),
            ("GET", "changes"),
            ("POST", "start"),
            ("POST", "pause"),
            ("PUT", "mode"),
            ("PUT", "me"),
            ("POST", "drafts/1"),
            ("POST", "handoffs/x"),
            ("POST", "billing"),
        ):
            assert (await api.request(method, f"/api/{path}")).status_code == 401, path
        assert (await api.post("/api/signup", json=LOGIN)).status_code == 403  # closed by default

        await copilot.accounts.register(**LOGIN)
        wrong = {**LOGIN, "password": "something else"}
        assert (await api.post("/api/login", json=wrong)).status_code == 403
        response = await api.post("/api/login", json={**LOGIN, "email": " Me@Example.com"})
        assert response.status_code == 204
        assert "HttpOnly" in response.headers["set-cookie"]
        assert (await api.get("/api/state")).status_code == 200

        token = api.cookies["copilot_session"]
        await api.post("/api/logout")
        api.cookies.set("copilot_session", token)
        assert (await api.get("/api/state")).status_code == 401  # ended on the server as well


async def test_other_sites_cannot_press_buttons(tmp_path):
    async with server(tmp_path, signup=True) as (_, api):
        await api.post("/api/signup", json=LOGIN)
        assert (await api.post("/api/signup", json=LOGIN)).status_code == 409
        headers = {"Sec-Fetch-Site": "cross-site"}
        assert (await api.post("/api/start", headers=headers)).status_code == 403


async def test_secure_cookie_with_https(tmp_path):
    async with server(tmp_path, signup=True, public_url="https://example.com") as (_, api):
        response = await api.post("/api/signup", json=LOGIN)
        assert "Secure" in response.headers["set-cookie"]


async def test_guessing_passwords_is_slowed_down(tmp_path):
    accounts = Accounts(f"sqlite+aiosqlite:///{tmp_path / 'a.db'}")
    await accounts.open()
    await accounts.register(**LOGIN)
    for _ in range(Accounts.ATTEMPTS):
        assert await accounts.log_in(LOGIN["email"], "wrong guess", "1.1.1.1") is None
    with pytest.raises(TooManyAttempts):
        await accounts.log_in(**LOGIN, address="1.1.1.1")
    assert await accounts.log_in(**LOGIN, address="2.2.2.2")  # the owner is not locked out
    assert LOGIN["password"].encode() not in (tmp_path / "a.db").read_bytes()
    await accounts.close()


class FakeStripe:
    def __init__(self):
        self.app, self.subscriptions, self.requests = FastAPI(), {}, []

        @self.app.api_route("/{path:path}", methods=["GET", "POST"])
        async def answer(path: str, request: Request):
            self.requests.append((path, (await request.body()).decode()))
            if path.startswith("v1/subscriptions/"):
                return self.subscriptions[path.rsplit("/", 1)[1]]
            return {"id": "x", "object": path, "url": f"https://stripe.test/{path}"}

    def subscription(self, name, status, user="1"):
        self.subscriptions[name] = {
            "id": name,
            "object": "subscription",
            "status": status,
            "customer": "cus_1",
            "metadata": {"user_id": user} if user else {},
        }


def event(kind, data, secret="whsec_test"):
    body = json.dumps({"id": "evt", "object": "event", "type": kind, "data": {"object": data}})
    at = int(time.time())
    signature = hmac.new(secret.encode(), f"{at}.{body}".encode(), hashlib.sha256).hexdigest()
    return {"content": body, "headers": {"Stripe-Signature": f"t={at},v1={signature}"}}


@pytest.fixture
async def paid(tmp_path):
    stripe, port = FakeStripe(), free_port()
    keys = {
        "stripe_secret_key": "sk_test_x",
        "stripe_webhook_secret": "whsec_test",
        "stripe_price": "price_1",
    }
    async with (
        serving(stripe.app, "127.0.0.1", port),
        server(tmp_path, f"http://127.0.0.1:{port}", signup=True, **keys) as (_, api),
    ):
        await api.post("/api/signup", json=LOGIN)

        async def hear(kind, data, **more):
            return (await api.post("/webhooks/stripe", **event(kind, data, **more))).status_code

        async def account():
            return (await api.get("/api/state")).json()["account"]

        yield stripe, api, hear, account


async def test_upgrade_and_cancel(paid):
    stripe, api, hear, account = paid
    assert (await account())["plan"] == Plan.FREE
    assert "checkout" in (await api.post("/api/billing")).json()["url"]
    assert "price_1" in stripe.requests[-1][1]
    assert "user_id" in stripe.requests[-1][1]

    stripe.subscription("sub_1", "active")
    done = {"object": "checkout.session", "id": "cs", "subscription": "sub_1"}
    assert await hear("checkout.session.completed", done, secret="whsec_other") == 400
    assert (await account())["plan"] == Plan.FREE
    assert await hear("checkout.session.completed", done) == 204
    assert (await account())["limit"] == 100
    assert "portal" in (await api.post("/api/billing")).json()["url"]

    stripe.subscription("sub_1", "canceled")
    ended = {"object": "subscription", "id": "sub_1"}
    assert await hear("customer.subscription.deleted", ended) == 204
    assert (await account())["plan"] == Plan.FREE


async def test_late_and_foreign_events_change_nothing(paid):
    stripe, _, hear, account = paid
    stripe.subscription("sub_new", "active")
    await hear("customer.subscription.created", {"object": "subscription", "id": "sub_new"})
    stripe.subscription("sub_old", "canceled")
    await hear("customer.subscription.deleted", {"object": "subscription", "id": "sub_old"})
    # An old "ended" event for a subscription that is fine now.
    await hear("customer.subscription.deleted", {"object": "subscription", "id": "sub_new"})
    stripe.subscription("sub_else", "active", user=None)
    assert await hear("customer.subscription.created", {"object": "s", "id": "sub_else"}) == 204
    assert (await account())["plan"] == Plan.PRO


async def test_live_keys_are_refused(tmp_path):
    with pytest.raises(SystemExit):
        Billing(None, "sk_live_x", "whsec", "price", "http://localhost")
