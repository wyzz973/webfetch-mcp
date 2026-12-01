#!/usr/bin/env python3
"""从源码直接启动 webfetch-mcp。

  python3 main.py                启动 HTTP 服务
  python3 main.py check          检查运行环境
  python3 main.py token          查看访问令牌
  python3 main.py fetch <地址>    不经过 MCP，直接抓一个地址看结果

第一次使用前先运行 ./install.sh 安装依赖。之后用哪个 Python 来执行这个文件都可以：
依赖装在项目自己的虚拟环境 .venv 里，这里会自动换成那里面的 Python。
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def _use_project_venv() -> None:
    """不是用项目虚拟环境里的 Python 启动的，就原样交给它重新执行。"""
    venv = ROOT / ".venv"
    python = venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"
    if not python.exists() or Path(sys.prefix).resolve() == venv.resolve():
        return
    os.execv(str(python), [str(python), str(ROOT / "main.py"), *sys.argv[1:]])


def main() -> None:
    _use_project_venv()
    if sys.version_info < (3, 11):
        sys.exit(
            "需要 Python 3.11 或更高版本，当前是 {}.{}。先在项目目录运行 ./install.sh，它会为项目准备好运行环境。".format(*sys.version_info[:2])
        )
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from webfetch_mcp.cli import main as run

        run()
    except ModuleNotFoundError as exc:
        if (exc.name or "").split(".")[0] == "webfetch_mcp":
            raise
        sys.exit("缺少依赖 {}：依赖还没有安装。先在项目目录运行 ./install.sh".format(exc.name))


if __name__ == "__main__":
    main()
