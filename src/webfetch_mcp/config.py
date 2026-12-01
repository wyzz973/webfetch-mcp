"""运行配置：全部来自 WEBFETCH_* 环境变量，均有默认值。启动时会自动读取 .env 文件。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; webfetch-mcp/0.1)"

_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def load_env_file() -> Path | None:
    """把 .env 里以 WEBFETCH_ 开头的项读进环境变量，返回读到的文件；没有 .env 则返回 None。

    查找顺序：WEBFETCH_ENV_FILE 指定的文件 → 当前目录的 .env → 源码所在项目根目录的 .env。
    已经存在的环境变量不会被覆盖，所以临时改一项可以直接写在启动命令前面。
    只读 WEBFETCH_ 开头的项：.env 里可能还放着别的程序用的密钥，没必要带进这个服务的环境。
    """
    explicit = os.environ.get("WEBFETCH_ENV_FILE")
    candidates = [Path(explicit).expanduser()] if explicit else [Path.cwd() / ".env", Path(__file__).resolve().parents[2] / ".env"]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            match = None if line.lstrip().startswith("#") else _ENV_LINE.match(line)
            if not match:
                continue
            key, value = match.groups()
            if not key.startswith("WEBFETCH_") or os.environ.get(key):
                continue
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            else:
                value = re.sub(r"\s+#.*$", "", value)  # 行尾注释
            os.environ[key] = value
        return path
    return None


def _get(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(f"WEBFETCH_{name}")
    return value if value not in (None, "") else default


def _get_int(name: str, default: int) -> int:
    value = _get(name)
    return int(value) if value is not None else default


def _get_float(name: str, default: float) -> float:
    value = _get(name)
    return float(value) if value is not None else default


def _get_bool(name: str, default: bool) -> bool:
    value = _get(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    # --- 服务 ---
    host: str = "0.0.0.0"
    port: int = 8000
    path: str = "/mcp"
    # 鉴权令牌：未设置时自动生成并保存到 data_dir/auth_token；设为 "none" 则关闭鉴权
    auth_token: str | None = None
    # 逗号分隔的 Host 白名单；设置后启用 DNS 重绑定保护
    allowed_hosts: str | None = None
    data_dir: Path = Path.home() / ".cache" / "webfetch-mcp"

    # --- 出站请求 ---
    user_agent: str = DEFAULT_USER_AGENT
    accept_language: str = "zh-CN,zh;q=0.9,en;q=0.8"
    # 显式出站代理；未设置时沿用 HTTP_PROXY / HTTPS_PROXY 环境变量
    proxy: str | None = None
    http_timeout: float = 30.0
    retries: int = 2
    max_bytes: int = 30 * 1024 * 1024
    # 是否允许抓取回环、内网、链路本地（云厂商元数据）地址
    allow_private: bool = False

    # --- 浏览器渲染 ---
    browser: str = "auto"  # auto | off
    browser_channel: str | None = None  # 例如 chromium / chrome / msedge；未设置时自动探测
    browser_timeout: float = 30.0
    browser_concurrency: int = 4
    browser_idle_seconds: float = 600.0

    # --- 站点适配（官方接口、开放学术数据）---
    adapters: bool = True
    # 以下三项都可以不填。填了联系邮箱，Crossref / OpenAlex 会给更稳定的额度；邮箱会随请求发给这两家
    contact_email: str | None = None
    openalex_key: str | None = None
    stackexchange_key: str | None = None  # 不填时 Stack Exchange 接口每个 IP 每天 300 次

    # --- 本地存档（抓取失败时拿旧副本顶上）---
    store: bool = True
    store_days: float = 30.0
    store_max_mb: int = 512

    # --- 输出 ---
    default_max_tokens: int = 10_000
    cache_ttl: float = 900.0
    cache_max_items: int = 256

    @property
    def outbound_proxy(self) -> str | None:
        """浏览器需要显式拿到代理地址（httpx 会自己读环境变量）。"""
        if self.proxy:
            return self.proxy
        for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            value = os.environ.get(key)
            if value:
                return value
        return None

    @property
    def no_proxy(self) -> str | None:
        return os.environ.get("NO_PROXY") or os.environ.get("no_proxy")


def load_settings() -> Settings:
    load_env_file()
    defaults = Settings()
    return Settings(
        host=_get("HOST", defaults.host),
        port=_get_int("PORT", defaults.port),
        path=_get("PATH", defaults.path),
        auth_token=_get("AUTH_TOKEN"),
        allowed_hosts=_get("ALLOWED_HOSTS"),
        data_dir=Path(_get("DATA_DIR", str(defaults.data_dir))).expanduser(),
        user_agent=_get("USER_AGENT", defaults.user_agent),
        accept_language=_get("ACCEPT_LANGUAGE", defaults.accept_language),
        proxy=_get("PROXY"),
        http_timeout=_get_float("HTTP_TIMEOUT", defaults.http_timeout),
        retries=_get_int("RETRIES", defaults.retries),
        max_bytes=_get_int("MAX_BYTES", defaults.max_bytes),
        allow_private=_get_bool("ALLOW_PRIVATE", defaults.allow_private),
        browser=_get("BROWSER", defaults.browser),
        browser_channel=_get("BROWSER_CHANNEL"),
        browser_timeout=_get_float("BROWSER_TIMEOUT", defaults.browser_timeout),
        browser_concurrency=_get_int("BROWSER_CONCURRENCY", defaults.browser_concurrency),
        browser_idle_seconds=_get_float("BROWSER_IDLE_SECONDS", defaults.browser_idle_seconds),
        adapters=_get_bool("ADAPTERS", defaults.adapters),
        contact_email=_get("CONTACT_EMAIL"),
        openalex_key=_get("OPENALEX_KEY"),
        stackexchange_key=_get("STACKEXCHANGE_KEY"),
        store=_get_bool("STORE", defaults.store),
        store_days=_get_float("STORE_DAYS", defaults.store_days),
        store_max_mb=_get_int("STORE_MAX_MB", defaults.store_max_mb),
        default_max_tokens=_get_int("DEFAULT_MAX_TOKENS", defaults.default_max_tokens),
        cache_ttl=_get_float("CACHE_TTL", defaults.cache_ttl),
        cache_max_items=_get_int("CACHE_MAX_ITEMS", defaults.cache_max_items),
    )
