import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def require_env(name: str) -> str:
    """返回环境变量值;没配置就打印提示并以 0 退出(跳过,不算失败)。"""
    value = os.environ.get(name, "").strip()
    if not value:
        print(f"跳过:未配置 {name}。运行 bash scripts/setup-keys.sh 或在 backend/.env 中填写后再试。")
        sys.exit(0)
    return value


def ok(message: str) -> None:
    print(f"通过:{message}")


def fail(message: str) -> None:
    print(f"失败:{message}")
    sys.exit(1)
