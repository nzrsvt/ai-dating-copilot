import argparse
import asyncio
import contextlib
import getpass
import signal
import tempfile
from pathlib import Path

from meadow.app import create_site

from .accounts import EmailTaken
from .app import opened_accounts, running_copilot, serving
from .brain import Brain, OfflineBrain
from .config import Settings
from .domain import DEMO_ME
from .openai_brain import OpenAIBrain

DEMO_LOGIN = "demo@example.com", "demo-copilot"


async def until_stopped() -> None:
    """Until Ctrl+C, or until Docker or systemd asks us to stop."""
    stopped = asyncio.Event()
    with contextlib.suppress(NotImplementedError):  # on Windows
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopped.set)
    await stopped.wait()


async def demo(settings: Settings, brain: Brain) -> None:
    """The dating site and the copilot in one process, with a ready account and fresh data."""
    email, password = DEMO_LOGIN
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        settings.data_dir = Path(folder)
        async with (
            serving(create_site(), "127.0.0.1", 8001),
            running_copilot(settings, brain) as copilot,
        ):
            user = await copilot.accounts.register(email, password)
            await (await copilot.workspaces.of(user.id)).store.set_me(DEMO_ME)
            print(f"Dashboard: http://{settings.host}:{settings.port}  (Ctrl+C to stop)")
            print(f"Log in as {email} with the password {password}")
            await until_stopped()


async def serve(settings: Settings, brain: Brain) -> None:
    async with running_copilot(settings, brain):
        print(f"Dashboard: {settings.public_url}", flush=True)
        await until_stopped()


async def site(host: str, port: int) -> None:
    async with serving(create_site(), host, port):
        print(f"Demo dating site: http://{host}:{port}", flush=True)
        await until_stopped()


async def add_user(settings: Settings, email: str) -> None:
    password = getpass.getpass("Password (at least 8 characters): ")
    if "@" not in email or len(password) < 8:
        raise SystemExit("That needs an email address and at least 8 characters.")
    async with opened_accounts(settings) as accounts:
        try:
            await accounts.register(email, password)
        except EmailTaken:
            raise SystemExit("There is already an account with this email.") from None
    print(f"Added {email}")


def main() -> None:
    parser = argparse.ArgumentParser(prog="copilot")
    commands = parser.add_subparsers(dest="command", required=True)
    show = commands.add_parser("demo", help="try everything on this computer, nothing is kept")
    show.add_argument("--headless", action="store_true", help="do not show the browser window")
    show.add_argument("--speed", type=float, default=1.0, help="1 is human pace, 0 is instant")
    show.add_argument("--openai", action="store_true", help="real model, needs OPENAI_API_KEY")
    commands.add_parser("serve", help="run the copilot on a server, configured in .env")
    meadow = commands.add_parser("site", help="run only the demo dating site")
    meadow.add_argument("--host", default="127.0.0.1")
    meadow.add_argument("--port", type=int, default=8001)
    commands.add_parser("add-user", help="create an account").add_argument("email")
    arguments = parser.parse_args()

    settings = Settings()
    brain: Brain = OfflineBrain()
    wants_model = arguments.command == "serve" or getattr(arguments, "openai", False)
    if wants_model and settings.openai_api_key:
        brain = OpenAIBrain(settings.openai_api_key, settings.model)
    elif getattr(arguments, "openai", False):
        raise SystemExit("Set OPENAI_API_KEY in .env or in the environment first.")
    try:
        match arguments.command:
            case "demo":
                settings.headless, settings.speed = arguments.headless, arguments.speed
                settings.site_url = "http://127.0.0.1:8001"
                asyncio.run(demo(settings, brain))
            case "serve":
                asyncio.run(serve(settings, brain))
            case "site":
                asyncio.run(site(arguments.host, arguments.port))
            case "add-user":
                asyncio.run(add_user(settings, arguments.email))
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
