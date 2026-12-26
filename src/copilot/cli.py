import argparse
import asyncio
import tempfile
from pathlib import Path

from meadow.app import create_site
from meadow.world import World

from .app import running_copilot, serving
from .brain import Brain, OfflineBrain
from .config import Settings
from .openai_brain import OpenAIBrain


async def demo(settings: Settings, brain: Brain) -> None:
    """The dating site and the copilot in one process, with a fresh database."""
    with tempfile.TemporaryDirectory() as folder:
        settings.database = f"sqlite+aiosqlite:///{Path(folder) / 'demo.db'}"
        async with (
            serving(create_site(World()), "127.0.0.1", 8001),
            running_copilot(settings, brain),
        ):
            print(f"Dashboard: http://{settings.host}:{settings.port}  (Ctrl+C to stop)")
            await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(prog="copilot")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("demo", help="open the demo site and the dashboard")
    run.add_argument("--headless", action="store_true")
    run.add_argument("--speed", type=float, default=1.0, help="1 is human pace, 0 is instant")
    run.add_argument("--openai", action="store_true", help="real model, needs OPENAI_API_KEY")
    arguments = parser.parse_args()
    settings = Settings(headless=arguments.headless, speed=arguments.speed)
    brain: Brain = OfflineBrain()
    if arguments.openai:
        if not settings.openai_api_key:
            raise SystemExit("Set OPENAI_API_KEY in .env or in the environment first.")
        brain = OpenAIBrain(settings.openai_api_key, settings.model)
    try:
        asyncio.run(demo(settings, brain))
    except KeyboardInterrupt:
        print("Stopped")


if __name__ == "__main__":
    main()
