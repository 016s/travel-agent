from collections.abc import Mapping

from pydantic import BaseModel

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class LLMConfig(BaseModel):
    base_url: str
    api_key: str
    model: str

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "LLMConfig":
        api_key = env.get("LLM_API_KEY", "").strip()
        if not api_key:
            raise ValueError("LLM_API_KEY 未配置")
        # 空字符串视为未设置(.env.example 里留空的情况)
        return cls(
            base_url=(env.get("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
            api_key=api_key,
            model=env.get("LLM_MODEL") or DEFAULT_MODEL,
        )
