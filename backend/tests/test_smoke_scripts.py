import subprocess
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent.parent


def run_smoke(module: str) -> subprocess.CompletedProcess:
    # 空字符串的环境变量优先于 backend/.env(load_dotenv 不覆盖已存在的变量),
    # 所以这里无论本机配没配 Key,都模拟"没有 Key"
    env = {"PATH": "", "LLM_API_KEY": "", "AMAP_API_KEY": "", "SYSTEMROOT": "C:\Windows"}
    return subprocess.run(
        [sys.executable, "-m", module], cwd=BACKEND, env=env, capture_output=True, text=True, timeout=30
    )


@pytest.mark.parametrize(
    "module, key", [("smoke.deepseek", "LLM_API_KEY"), ("smoke.amap", "AMAP_API_KEY")]
)
def test_smoke_script_without_key_skips_with_a_clear_message(module, key):
    result = run_smoke(module)

    assert result.returncode == 0
    assert key in result.stdout
    assert "跳过" in result.stdout


def test_default_pytest_run_does_not_collect_smoke_scripts():
    ini = (BACKEND / "pytest.ini").read_text(encoding="utf-8")

    assert "testpaths = tests" in ini
