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
TAB = chr(9)
CR = chr(13)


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
LLM_BASE_URL = "https://api.deepseek.com"
LLM_MODEL = "deepseek-chat"
TENCENT_KEY = "test-tencent-key-bbbb"
MCP_URL = "http://gateway.example.com/mcp/test-token-cccc="
MEITUAN_TOKEN = "test-meituan-token-dddd"
ENV_NAMES = (
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "TENCENT_MAP_KEY",
    "WEATHER_MCP_URL",
    "MEITUAN_API_KEY",
)


def answers(
    llm: list[str] | None = None,
    base_url: list[str] | None = None,
    model: list[str] | None = None,
    tencent: list[str] | None = None,
    mcp: list[str] | None = None,
    meituan: list[str] | None = None,
) -> list[str]:
    """按向导的阶段拼出输入:开场 banner 的"按 Enter 继续",DeepSeek 的 API Key、
    接口地址、模型名的输入加结尾的"按 Enter 继续",腾讯地图的输入,天气通的输入,
    美团的可选输入。某一项写了成功的值只需要一次输入;全空要 3 次,向导才放弃
    (缺省就是 3 次空);美团是可选项,回车一次就跳过。"""
    lines = [""]
    lines += llm if llm is not None else [""] * 3
    lines += base_url if base_url is not None else [""] * 3
    lines += model if model is not None else [""] * 3
    lines += [""]
    lines += tencent if tencent is not None else [""] * 3
    lines += mcp if mcp is not None else [""] * 3
    lines += meituan if meituan is not None else [""]
    return lines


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


ALL_FIVE = {
    "LLM_API_KEY": LLM_KEY,
    "LLM_BASE_URL": LLM_BASE_URL,
    "LLM_MODEL": LLM_MODEL,
    "TENCENT_MAP_KEY": TENCENT_KEY,
    "WEATHER_MCP_URL": MCP_URL,
}


def test_typing_all_values_writes_all_of_them(tmp_path):
    result, written, opened = run_wizard(
        tmp_path, answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL])
    )

    assert result.returncode == 0
    assert key_lines(written) == ALL_FIVE
    assert opened.exists()  # 浏览器是被桩接住的,不是真的打开


def test_pressing_enter_without_input_does_not_write_empty_values(tmp_path):
    result, written, _ = run_wizard(tmp_path, [""] * 40)

    assert result.returncode == 0
    assert key_lines(written) == {}  # 既没有空值,也没有这些变量
    assert not any(name in written for name in ENV_NAMES)


def test_skipped_items_are_listed_as_still_to_do_with_how_to_fix(tmp_path):
    result, _, _ = run_wizard(tmp_path, [""] * 40)

    out = result.stdout
    assert "没有输入" in out  # 追问时的提示
    assert "still to do by hand" in out
    todo = out.split("still to do by hand")[1]
    assert "DeepSeek" in todo and "腾讯地图" in todo and "天气通" in todo
    assert "LLM_BASE_URL" in todo and "LLM_MODEL" in todo
    assert "setup-keys.sh" in todo


def test_empty_input_is_asked_again_and_a_later_value_is_accepted(tmp_path):
    # DeepSeek Key:空、空、第三次填写;其余各项正常填写
    result, written, _ = run_wizard(
        tmp_path,
        answers(["", "", LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL]),
    )

    assert result.returncode == 0
    assert key_lines(written) == ALL_FIVE
    assert result.stdout.count("没有输入") >= 2


def test_after_three_empty_answers_the_wizard_moves_on_to_the_next_item(tmp_path):
    # DeepSeek Key 三次全空被跳过,后面各项仍然可以正常配置
    result, written, _ = run_wizard(
        tmp_path,
        answers(["", "", ""], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL]),
    )

    expected = {k: v for k, v in ALL_FIVE.items() if k != "LLM_API_KEY"}
    assert key_lines(written) == expected
    assert "DeepSeek" in result.stdout.split("still to do by hand")[1]


def test_whitespace_only_input_counts_as_empty(tmp_path):
    spaces = ["   ", TAB, "  "]

    _, written, _ = run_wizard(tmp_path, answers(spaces, spaces, spaces, spaces, spaces))

    assert key_lines(written) == {}


def test_surrounding_whitespace_is_stripped_from_a_pasted_value(tmp_path):
    _, written, _ = run_wizard(
        tmp_path,
        answers(
            [f"  {LLM_KEY}  "],
            [f" {LLM_BASE_URL}  "],
            [f" {LLM_MODEL} "],
            [f"{TENCENT_KEY} "],
            [f" {MCP_URL}  "],
        ),
    )

    assert key_lines(written) == ALL_FIVE


def test_pressing_enter_keeps_values_that_are_already_configured(tmp_path):
    existing = (
        f"LLM_API_KEY='{LLM_KEY}'\n"
        f"LLM_BASE_URL='{LLM_BASE_URL}'\n"
        f"LLM_MODEL='{LLM_MODEL}'\n"
        f"TENCENT_MAP_KEY='{TENCENT_KEY}'\n"
        f"WEATHER_MCP_URL='{MCP_URL}'\n"
    )

    result, written, _ = run_wizard(tmp_path, [""] * 12, existing_env=existing)

    assert key_lines(written) == ALL_FIVE
    assert "still to do by hand" not in result.stdout


def test_an_existing_empty_value_is_not_kept_silently(tmp_path):
    # 上一次(旧版向导)留下的空值:回车不能算"保留当前值"
    existing = (
        "LLM_API_KEY=''\nLLM_BASE_URL=''\nLLM_MODEL=''\nTENCENT_MAP_KEY=''\nWEATHER_MCP_URL=''\n"
    )

    result, written, _ = run_wizard(tmp_path, [""] * 40, existing_env=existing)

    assert "still to do by hand" in result.stdout
    # 旧文件里的空值行还在(向导不会删),但没有被当成"已配置"保留:全都仍列在待办里
    assert all(value == "" for value in key_lines(written).values())


def test_input_ending_early_does_not_hang_or_write_empty_values(tmp_path):
    result, written, _ = run_wizard(tmp_path, [])  # stdin 立刻结束

    assert result.returncode == 0
    assert key_lines(written) == {}


def test_a_bare_carriage_return_is_treated_as_empty_input(tmp_path):
    # Windows 终端或粘贴常带 \r;旧版向导把它当成内容写进 .env,覆盖了真实的 Key
    result, written, _ = run_wizard(
        tmp_path, answers([CR] * 3, [CR] * 3, [CR] * 3, [CR] * 3, [CR] * 3)
    )

    assert key_lines(written) == {}
    assert "still to do by hand" in result.stdout


def test_carriage_return_after_a_pasted_value_is_stripped(tmp_path):
    _, written, _ = run_wizard(
        tmp_path,
        answers(
            [LLM_KEY + CR],
            [LLM_BASE_URL + CR],
            [LLM_MODEL + CR],
            [TENCENT_KEY + CR],
            [MCP_URL + CR],
        ),
    )

    assert key_lines(written) == ALL_FIVE


def test_the_weather_mcp_address_is_asked_for_and_never_echoed(tmp_path):
    result, written, opened = run_wizard(
        tmp_path, answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL])
    )

    assert key_lines(written)["WEATHER_MCP_URL"] == MCP_URL
    assert "天气通" in result.stdout
    assert MCP_URL not in result.stdout  # 地址是带凭证的秘密:输入时不回显,完成后也不打印
    assert "market.aliyun.com" in opened.read_text(encoding="utf-8")  # 打开的是开通页面


def test_skipping_the_weather_mcp_address_is_allowed_and_the_consequence_is_stated(tmp_path):
    result, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], ["", "", ""]),
    )

    expected = {k: v for k, v in ALL_FIVE.items() if k != "WEATHER_MCP_URL"}
    assert key_lines(written) == expected
    todo = result.stdout.split("still to do by hand")[1]
    assert "天气通" in todo and "DeepSeek" not in todo and "腾讯地图" not in todo
    assert "腾讯天气" in todo  # 说明跳过的后果:天气只剩今天起 7 天


def test_an_address_that_is_not_an_http_url_is_asked_again(tmp_path):
    result, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], ["not-a-url", MCP_URL]),
    )

    assert key_lines(written)["WEATHER_MCP_URL"] == MCP_URL
    assert "不是以 http" in result.stdout


def test_a_model_base_url_that_is_not_an_http_url_is_asked_again(tmp_path):
    result, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], ["not-a-url", LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL]),
    )

    assert key_lines(written)["LLM_BASE_URL"] == LLM_BASE_URL
    assert "不是以 http" in result.stdout


def test_skipping_the_model_address_and_name_lists_them_as_to_do(tmp_path):
    result, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], ["", "", ""], ["", "", ""], [TENCENT_KEY], [MCP_URL]),
    )

    assert key_lines(written) == {
        "LLM_API_KEY": LLM_KEY,
        "TENCENT_MAP_KEY": TENCENT_KEY,
        "WEATHER_MCP_URL": MCP_URL,
    }
    todo = result.stdout.split("still to do by hand")[1]
    assert "LLM_BASE_URL" in todo and "LLM_MODEL" in todo


def test_typing_the_meituan_token_writes_it(tmp_path):
    result, written, _ = run_wizard(
        tmp_path,
        answers(
            [LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL], [MEITUAN_TOKEN]
        ),
    )

    assert key_lines(written) == {**ALL_FIVE, "MEITUAN_API_KEY": MEITUAN_TOKEN}
    assert MEITUAN_TOKEN not in result.stdout  # Token 是秘密:输入时不回显,完成后也不打印


def test_meituan_is_optional_and_skipping_it_writes_nothing_and_lists_no_todo(tmp_path):
    result, written, _ = run_wizard(
        tmp_path, answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL], [""])
    )

    assert key_lines(written) == ALL_FIVE
    assert "still to do by hand" not in result.stdout
    assert "美团" in result.stdout  # 阶段说明里提示了这是可选项


def test_pressing_enter_keeps_an_existing_meituan_token(tmp_path):
    existing = f"MEITUAN_API_KEY='{MEITUAN_TOKEN}'\n"

    _, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL], [""]),
        existing_env=existing,
    )

    assert key_lines(written)["MEITUAN_API_KEY"] == MEITUAN_TOKEN


def test_an_existing_empty_meituan_value_is_not_kept(tmp_path):
    existing = "MEITUAN_API_KEY=''\n"

    _, written, _ = run_wizard(
        tmp_path,
        answers([LLM_KEY], [LLM_BASE_URL], [LLM_MODEL], [TENCENT_KEY], [MCP_URL], [""]),
        existing_env=existing,
    )

    assert key_lines(written).get("MEITUAN_API_KEY") == ""
