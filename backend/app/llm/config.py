"""模型配置:三个值都从 backend/.env 读,不设默认值。

缺一个就是配置错误(而不是悄悄用某个默认值):接口返回 503 并说明缺的是哪个变量,
启动日志里也一眼能看出来。校验方式和一份 API 的入参一样——必填、不接受空串、地址要合法。
"""

from collections.abc import Mapping  

from pydantic import BaseModel, field_validator

REQUIRED = ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")


class LLMConfig(BaseModel):
    base_url: str
    api_key: str
    model: str

    @field_validator("base_url", "api_key", "model")
    @classmethod
    def _not_blank(cls, value: str, info) -> str:
        if not value.strip():
            raise ValueError(f"{info.field_name} 不能为空")
        return value.strip()

    @field_validator("base_url")
    @classmethod
    def _valid_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("要填写完整地址,以 http:// 或 https:// 开头")
        return value.rstrip("/")  # 拼接 "/chat/completions" 时不该出现双斜杠

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "LLMConfig":
        # 一次报出所有缺的变量,免得改一个重启一次才发现还差另一个
        missing = [name for name in REQUIRED if not (env.get(name) or "").strip()]
        if missing:
            raise ValueError(f"未配置:{'、'.join(missing)}")
        return cls(
            base_url=env["LLM_BASE_URL"],
            api_key=env["LLM_API_KEY"],
            model=env["LLM_MODEL"],
        )
