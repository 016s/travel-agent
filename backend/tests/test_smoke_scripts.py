import os
import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent


def run_smoke(module: str) -> tuple[int, str]:
    # 空字符串的环境变量优先于 backend/.env(load_dotenv 不覆盖已存在的变量),
    # 所以无论本机配没配 Key,都模拟"没有 Key"
    env = {
        "PATH": "",
        "LLM_API_KEY": "",
        "TENCENT_MAP_KEY": "",
        "MEITUAN_API_KEY": "",
        "PYTHONUTF8": "1",  # 子进程固定输出 UTF-8,不受控制台编码(如 GBK)影响
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
    }
    result = subprocess.run(
        [sys.executable, "-m", module], cwd=BACKEND, env=env, capture_output=True, timeout=30
    )
    return result.returncode, result.stdout.decode("utf-8", errors="replace")


@pytest.mark.parametrize(
    "module, key",
    [
        ("smoke.deepseek", "LLM_API_KEY"),
        ("smoke.tencent_map", "TENCENT_MAP_KEY"),
        ("smoke.route_map", "TENCENT_MAP_KEY"),
        ("smoke.save_note", "LLM_API_KEY"),
        ("smoke.sync", "LLM_API_KEY"),
        ("smoke.web_search", "LLM_API_KEY"),
        ("smoke.meituan", "MEITUAN_API_KEY"),
    ],
)
def test_smoke_script_without_key_skips_with_a_clear_message(module, key):
    returncode, stdout = run_smoke(module)

    assert returncode == 0
    assert key in stdout
    assert "跳过" in stdout
