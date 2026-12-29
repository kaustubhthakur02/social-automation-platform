"""Settings read from .env (Django's settings.py)."""

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    # extra="ignore" skips the other keys in .env, such as the WhatsApp tokens
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    postgres_user: str
    postgres_password: str
    postgres_db: str
    postgres_host: str = "localhost"
    postgres_port: int = 5432

    # Both are written by: uv run python -m app.auth. Without a hash, nobody can log in.
    admin_password_hash: str = ""
    session_secret: str = ""
    public_url: str = "http://127.0.0.1:8000"  # start of the links we send to approvers
    cookie_secure: bool = False  # True sends the login cookie over https only; set it when hosted

    redis_url: str = "redis://localhost:6379/0"  # the to-do list of the background worker

    media_dir: str = "media"  # uploaded images

    google_key: str = ""  # reads Google Drive; written by: uv run python -m app.drive key.json

    # Publishing: Buffer for clients, our own Meta app for the accounts it may use
    buffer_api_key: str = ""
    ig_access_token: str = ""
    ig_user_id: str = ""
    fb_page_access_token: str = ""
    fb_page_id: str = ""

    openai_api_key: str = ""
    openai_model: str = "gpt-6.1-terra"  # must have a price in ai.py

    @property
    def is_local(self) -> bool:
        """On the laptop, where clients and Meta can't open our links."""
        return any(host in self.public_url for host in ("127.0.0.1", "localhost"))

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


settings = Settings()
