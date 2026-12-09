"""从 backend/environment.yml 的 pip 一节取出运行后端需要的依赖,一行一个,给 `pip install -r` 用。

项目约定 environment.yml 是唯一的依赖清单(没有 requirements.txt),Docker 镜像也从它来,
这样本机和部署用的是同一份。只用标准库:构建镜像的这一步里还没有装任何东西。

不装在服务器上用不到的:LangGraph Studio 调试(langgraph-cli)、测试(pytest*)、重新生成字体的 fonttools。
"""

import re
import sys

SKIP = {"langgraph-cli", "pytest", "pytest-asyncio", "fonttools"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def pip_requirements(text: str) -> list[str]:
    requirements: list[str] = []
    pip_indent: int | None = None
    for raw in text.splitlines():
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if pip_indent is None:
            if stripped == "- pip:":
                pip_indent = indent
            continue
        if not stripped or stripped.startswith("#"):
            continue
        if indent <= pip_indent:  # 缩进回到 pip 这一项同级或更浅:pip 一节结束
            break
        if not stripped.startswith("- "):
            continue
        spec = stripped[2:].split(" #", 1)[0].strip()
        match = NAME.match(spec)
        if match and match.group(0).lower() not in SKIP:
            requirements.append(spec)
    return requirements


if __name__ == "__main__":
    found = pip_requirements(open(sys.argv[1], encoding="utf-8").read())
    if not found:
        sys.exit("environment.yml 里没找到 pip 依赖")
    print("\n".join(found))
