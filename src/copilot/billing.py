"""Subscriptions through Stripe, in test mode.

Webhooks can arrive late, twice or in the wrong order. So an event is only a hint to look: the
plan is always set from the subscription as Stripe has it right now.
"""

import asyncio
from typing import Any, cast

import stripe

from .accounts import Accounts, User
from .billing_plans import Plan

PAID = {"active", "trialing", "past_due"}  # past_due: Stripe is still retrying the card


class BadWebhook(Exception):
    pass


class Billing:
    def __init__(
        self,
        accounts: Accounts,
        secret_key: str,
        webhook_secret: str,
        price: str,
        public_url: str,
        base_url: str | None = None,
    ) -> None:
        if not secret_key.startswith(("sk_test_", "rk_test_")):
            raise SystemExit("This is a demo: only Stripe test keys (sk_test_...) are accepted.")
        if not webhook_secret or not price:
            raise SystemExit("Stripe also needs a webhook secret and a price id.")
        self._accounts, self._price = accounts, price
        self._webhook_secret, self._home = webhook_secret, public_url.rstrip("/") + "/"
        self._lock = asyncio.Lock()
        addresses: Any = {"api": base_url} if base_url else {}
        self._stripe = stripe.StripeClient(
            secret_key, base_addresses=addresses, max_network_retries=2
        )

    async def checkout(self, user: User) -> str:
        owner = {"user_id": str(user.id)}
        params: dict[str, Any] = {
            "mode": "subscription",
            "line_items": [{"price": self._price, "quantity": 1}],
            "success_url": self._home,
            "cancel_url": self._home,
            "client_reference_id": str(user.id),
            "subscription_data": {"metadata": owner},
        }
        params |= {"customer": user.customer} if user.customer else {"customer_email": user.email}
        session = await asyncio.to_thread(
            self._stripe.v1.checkout.sessions.create, cast(Any, params)
        )
        return str(session.url)

    async def portal(self, customer: str) -> str:
        session = await asyncio.to_thread(
            self._stripe.v1.billing_portal.sessions.create,
            {"customer": customer, "return_url": self._home},
        )
        return session.url

    async def handle_webhook(self, payload: bytes, signature: str) -> int | None:
        """Returns the user whose plan may have changed."""
        try:
            event = stripe.Webhook.construct_event(payload, signature, self._webhook_secret)
        except (ValueError, stripe.SignatureVerificationError) as error:
            raise BadWebhook from error
        data = event["data"]["object"]
        if event["type"] == "checkout.session.completed" and data["subscription"]:
            return await self._sync(data["subscription"])
        if event["type"].startswith("customer.subscription."):
            return await self._sync(data["id"])
        return None

    async def _sync(self, subscription_id: str) -> int | None:
        async with self._lock:  # so that an older answer never overwrites a newer one
            return await self._apply(subscription_id)

    async def _apply(self, subscription_id: str) -> int | None:
        found = await asyncio.to_thread(self._stripe.v1.subscriptions.retrieve, subscription_id)
        owner = found.metadata["user_id"] if "user_id" in found.metadata else ""  # noqa: SIM401
        user = await self._accounts.get(int(owner)) if owner.isdigit() else None
        if user is None:
            return None  # not one of ours
        customer = str(found.customer)
        if found.status in PAID:
            await self._accounts.set_plan(user.id, Plan.PRO, customer, found.id)
        elif user.subscription in (None, found.id):  # an old one ending must not end a new one
            await self._accounts.set_plan(user.id, Plan.FREE, customer, None)
        return user.id
