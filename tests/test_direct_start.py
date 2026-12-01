import os
import subprocess
import sys
from pathlib import Path

import pytest

from webfetch_mcp import config

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith("WEBFETCH_") or key == "OTHER_SECRET":
            monkeypatch.delenv(key, raising=False)
    return monkeypatch


def test_env_file_is_loaded(tmp_path, clean_env):
    env = tmp_path / "custom.env"
    env.write_text(
        "# 注释\n"
        "WEBFETCH_PORT=9100   # 行尾注释\n"
        'export WEBFETCH_AUTH_TOKEN="带 # 号的令牌"\n'
        "WEBFETCH_STORE=off\n"
        "WEBFETCH_USER_AGENT='my agent/1.0'\n"
        "OTHER_SECRET=别的程序的密钥\n"
        "这一行不是配置\n",
        encoding="utf-8",
    )
    clean_env.setenv("WEBFETCH_ENV_FILE", str(env))
    settings = config.load_settings()
    assert settings.port == 9100
    assert settings.auth_token == "带 # 号的令牌"  # 引号里的 # 不是注释
    assert settings.store is False
    assert settings.user_agent == "my agent/1.0"
    assert "OTHER_SECRET" not in os.environ  # 只读 WEBFETCH_ 开头的项


def test_real_environment_wins_over_env_file(tmp_path, clean_env):
    env = tmp_path / "custom.env"
    env.write_text("WEBFETCH_PORT=9100\nWEBFETCH_HOST=127.0.0.1\n", encoding="utf-8")
    clean_env.setenv("WEBFETCH_ENV_FILE", str(env))
    clean_env.setenv("WEBFETCH_PORT", "9200")
    settings = config.load_settings()
    assert settings.port == 9200  # 命令行里设置的优先
    assert settings.host == "127.0.0.1"


def test_env_file_in_working_directory_is_found(tmp_path, clean_env):
    (tmp_path / ".env").write_text("WEBFETCH_PORT=9300\n", encoding="utf-8")
    clean_env.chdir(tmp_path)
    assert config.load_env_file() == tmp_path / ".env"
    assert config.load_settings().port == 9300


def test_missing_env_file_is_fine(tmp_path, clean_env):
    clean_env.setenv("WEBFETCH_ENV_FILE", str(tmp_path / "no-such-file.env"))
    assert config.load_env_file() is None
    assert config.load_settings().port == 8000


def test_main_py_starts_from_source():
    """python main.py 不需要先把项目装成包。"""
    env = {key: value for key, value in os.environ.items() if not key.startswith("WEBFETCH_")}
    result = subprocess.run([sys.executable, str(ROOT / "main.py"), "--help"], capture_output=True, text=True, timeout=60, env=env, cwd="/")
    assert result.returncode == 0, result.stderr
    assert "check" in result.stdout and "serve" in result.stdout
    module = subprocess.run([sys.executable, "-m", "webfetch_mcp", "--help"], capture_output=True, text=True, timeout=60, env=env | {"PYTHONPATH": str(ROOT / "src")}, cwd="/")
    assert module.returncode == 0 and "check" in module.stdout


def test_browser_driver_failure_is_reported_clearly(monkeypatch):
    """系统缺库时 Playwright 的驱动程序起不来：要报成"浏览器不可用"并给出修复办法，而不是抛一个笼统的异常。"""
    import asyncio

    import playwright.async_api

    from webfetch_mcp.browser import BrowserPool, BrowserUnavailable
    from webfetch_mcp.config import Settings

    starts = 0

    class BrokenDriver:
        async def start(self):
            nonlocal starts
            starts += 1
            raise Exception("Connection closed while reading from the driver")

    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: BrokenDriver())
    pool = BrowserPool(Settings())

    async def scenario():
        messages = []
        for _ in range(2):
            try:
                await pool.probe()
            except BrowserUnavailable as exc:
                messages.append(str(exc))
        await pool.aclose()
        return messages

    first, second = asyncio.run(scenario())
    assert "libatomic" in first and "./install.sh" in first
    assert second == first
    assert starts == 1  # 几分钟内不反复重试
