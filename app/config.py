"""Environment settings shared by the engine and the API."""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv


DEEPSEEK_BASE_URL = "https://api.deepseek.com"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_DEFAULT_MODEL = "deepseek/deepseek-chat"


@dataclass(frozen=True)
class Settings:
    deepseek_api_key: str = field(default="", repr=False)
    deepseek_model: str = "deepseek-chat"
    rate_limit_per_ip_per_hour: int = 30
    daily_global_limit: int = 300
    port: int = 8000


def load_settings() -> Settings:
    load_dotenv()
    return Settings(
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", ""),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        rate_limit_per_ip_per_hour=int(os.getenv("RATE_LIMIT_PER_IP_PER_HOUR", "30")),
        daily_global_limit=int(os.getenv("DAILY_GLOBAL_LIMIT", "300")),
        port=int(os.getenv("PORT", "8000")),
    )
