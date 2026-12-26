from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .domain import Me


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="COPILOT_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    database: str = "sqlite+aiosqlite:///copilot.db"

    site_url: str = "http://127.0.0.1:8001"
    site_email: str = "demo@meadow.test"
    site_password: str = "meadow-demo"

    # Without a key the copilot uses simple built-in rules.
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY", repr=False)
    model: str = "gpt-5.4-mini"

    headless: bool = False
    speed: float = 1.0  # 1 is a relaxed person, 0 removes all pauses
    swipes_per_run: int = 20


# The fictional person the copilot works for.
DEMO_ME = Me(
    name="Danylo",
    age=29,
    city="Lviv",
    job="product designer",
    interests=("hiking", "photography", "coffee"),
    facts={
        "hiking": "I walk in the Carpathians about twice a month.",
        "photography": "Film, on an old Zenit. Slow, and I like it that way.",
        "coffee": "Filter in the morning, espresso after lunch.",
    },
)
