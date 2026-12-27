from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="COPILOT_", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    # How people reach the dashboard. With https, cookies are sent over https only.
    public_url: str = "http://127.0.0.1:8000"
    data_dir: Path = Path("data")

    signup: bool = False  # let visitors create accounts themselves
    max_running: int = 5  # every running copilot has a browser of its own

    site_url: str = "http://127.0.0.1:8001"
    site_password: str = "meadow-demo"

    # Without a key the copilot uses simple built-in rules.
    openai_api_key: str = Field(default="", validation_alias="OPENAI_API_KEY", repr=False)
    model: str = "gpt-5.4-mini"

    # Without these there is only the free plan. Test keys only.
    stripe_secret_key: str = Field(default="", repr=False)
    stripe_webhook_secret: str = Field(default="", repr=False)
    stripe_price: str = ""

    headless: bool = True
    speed: float = 1.0  # 1 is a relaxed person, 0 removes all pauses
