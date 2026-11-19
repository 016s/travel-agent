"""scripts/setup-keys.sh:Key 为空时不能"成功"写入空值。

向导在隔离的临时目录里真实运行:输入从 stdin 喂入,.env 写到临时文件,
打开浏览器的命令换成只记录网址的桩,绝不会弹出真实页面。
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent.parent / "scripts" / "setup-keys.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(BASH is None, reason="需要 bash")

REAL_ENV = SCRIPT.parent.parent / "backend" / ".env"


def _fingerprint(path: Path) -> str | None:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


@pytest.fixture(autouse=True)
def real_env_file_is_never_touched():
    """向导写文件的目标必须是测试的临时文件。真实的 backend/.env 里是真密钥,
    一旦被改动立刻失败(事后无法恢复,所以还要在运行前确认脚本支持改写目标)。"""
    assert "WIZARD_ENV_FILE" in SCRIPT.read_text(encoding="utf-8"), "脚本不支持改写目标文件,拒绝运行"
    before = _fingerprint(REAL_ENV)
    yield
    assert _fingerprint(REAL_ENV) == before, "测试修改了真实的 backend/.env!"

LLM_KEY = "test-llm-key-aaaa"
AMAP_KEY = "test-amap-key-bbbb"


def run_wizard(tmp_path: Path, lines: list[str], existing_env: str | None = None):
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    opened = tmp_path / "opened.log"
    for name in ("open", "xdg-open", "wslview", "explorer.exe"):
        stub = stubs / name
        stub.write_text(f'#!/bin/sh\necho "$@" >> "{opened.as_posix()}"\n', encoding="utf-8")
        stub.chmod(0o755)
    env_file = tmp_path / "test.env"
    if existing_env is not None:
        # 字节写入:文本模式在 Windows 上会把 \n 写成 \r\n
        env_file.write_bytes(existing_env.encode("utf-8"))
    # PATH 只含桩和 bash 自带的工具目录,够不到系统自带的真实打开命令
    bash_dir = Path(BASH).resolve().parent
    tool_dirs = [bash_dir, bash_dir.parent / "usr" / "bin", bash_dir.parent]
    path = os.pathsep.join([str(stubs), *map(str, tool_dirs)])
    env = {
        "PATH": path,
        "WIZARD_ENV_FILE": env_file.as_posix(),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "HOME": str(tmp_path),
        "TERM": "dumb",
    }
    # 以字节喂入输入:文本模式在 Windows 上会把 \n 变成 \r\n,"按回车"就成了一个 \r 字符,
    # 旧版向导正是把它当成内容写进了 .env
    result = subprocess.run(
        [BASH, SCRIPT.as_posix()],
        input="".join(line + "\n" for line in lines).encode("utf-8"),
        env=env,
        capture_output=True,
        timeout=60,
    )
    result.stdout = result.stdout.decode("utf-8", errors="replace")
    written = env_file.read_bytes().decode("utf-8") if env_file.exists() else ""
    return result, written, opened


def key_lines(written: str) -> dict[str, str]:
    pairs = (line.split("=", 1) for line in written.splitlines() if "=" in line)
    return {k: v.strip("'") for k, v in pairs}


def test_typing_both_keys_writes_both(tmp_path):
    result, written, opened = run_wizard(tmp_path, ["", LLM_KEY, "", AMAP_KEY, ""])

    assert result.returncode == 0
    assert key_lines(written) == {"LLM_API_KEY": LLM_KEY, "AMAP_API_KEY": AMAP_KEY}
    assert opened.exists()  # 浏览器是被桩接住的,不是真的打开


def test_pressing_enter_without_input_does_not_write_empty_keys(tmp_path):
    result, written, _ = run_wizard(tmp_path, [""] * 20)

    assert result.returncode == 0
    assert key_lines(written) == {}  # 既没有空值,也没有这两个变量
    assert "LLM_API_KEY" not in written and "AMAP_API_KEY" not in written


def test_skipped_keys_are_listed_as_still_to_do_with_how_to_fix(tmp_path):
    result, _, _ = run_wizard(tmp_path, [""] * 20)

    out = result.stdout
    assert "没有输入" in out  # 追问时的提示
    assert "still to do by hand" in out
    assert "DeepSeek" in out.split("still to do by hand")[1]
    assert "高德" in out.split("still to do by hand")[1]
    assert "setup-keys.sh" in out.split("still to do by hand")[1]


def test_empty_input_is_asked_again_and_a_later_value_is_accepted(tmp_path):
    # DeepSeek:空、空、第三次填写;高德:正常填写
    result, written, _ = run_wizard(tmp_path, ["", "", "", LLM_KEY, "", AMAP_KEY, ""])

    assert result.returncode == 0
    assert key_lines(written)["LLM_API_KEY"] == LLM_KEY
    assert result.stdout.count("没有输入") >= 2


def test_after_three_empty_answers_the_wizard_moves_on_to_the_next_key(tmp_path):
    # DeepSeek 三次全空被跳过,高德仍然可以正常配置
    # banner 1 行 + DeepSeek 三次空 + 一个"按 Enter 继续" = 5 个空行,然后才是高德
    result, written, _ = run_wizard(tmp_path, ["", "", "", "", "", AMAP_KEY, ""])

    assert key_lines(written) == {"AMAP_API_KEY": AMAP_KEY}
    assert "DeepSeek" in result.stdout.split("still to do by hand")[1]


def test_whitespace_only_input_counts_as_empty(tmp_path):
    result, written, _ = run_wizard(tmp_path, ["", "   ", "\t", "  ", "", "", ""] + [""] * 10)

    assert key_lines(written) == {}


def test_surrounding_whitespace_is_stripped_from_a_pasted_key(tmp_path):
    _, written, _ = run_wizard(tmp_path, ["", f"  {LLM_KEY}  ", "", f"{AMAP_KEY} ", ""])

    assert key_lines(written) == {"LLM_API_KEY": LLM_KEY, "AMAP_API_KEY": AMAP_KEY}


def test_pressing_enter_keeps_a_key_that_is_already_configured(tmp_path):
    existing = f"LLM_API_KEY='{LLM_KEY}'\nAMAP_API_KEY='{AMAP_KEY}'\n"

    result, written, _ = run_wizard(tmp_path, [""] * 10, existing_env=existing)

    assert key_lines(written) == {"LLM_API_KEY": LLM_KEY, "AMAP_API_KEY": AMAP_KEY}
    assert "still to do by hand" not in result.stdout


def test_an_existing_empty_value_is_not_kept_silently(tmp_path):
    # 上一次(旧版向导)留下的空值:回车不能算"保留当前值"
    existing = "LLM_API_KEY=''\nAMAP_API_KEY=''\n"

    result, written, _ = run_wizard(tmp_path, [""] * 20, existing_env=existing)

    assert "still to do by hand" in result.stdout


def test_input_ending_early_does_not_hang_or_write_empty_values(tmp_path):
    result, written, _ = run_wizard(tmp_path, [])  # stdin 立刻结束

    assert result.returncode == 0
    assert key_lines(written) == {}


def test_a_bare_carriage_return_is_treated_as_empty_input(tmp_path):
    # Windows 终端或粘贴常带 \r;旧版向导把它当成内容写进 .env,覆盖了真实的 Key
    result, written, _ = run_wizard(tmp_path, ["", "\r", "\r", "\r", "", "\r", "\r", "\r"] + [""] * 6)

    assert key_lines(written) == {}
    assert "still to do by hand" in result.stdout


def test_carriage_return_after_a_pasted_key_is_stripped(tmp_path):
    _, written, _ = run_wizard(tmp_path, ["", f"{LLM_KEY}\r", "", f"{AMAP_KEY}\r", ""])

    assert key_lines(written) == {"LLM_API_KEY": LLM_KEY, "AMAP_API_KEY": AMAP_KEY}
