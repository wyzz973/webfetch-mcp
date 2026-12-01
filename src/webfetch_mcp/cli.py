"""命令行入口。从源码目录用 `python3 main.py` 运行，装成包之后也可以用 `webfetch-mcp`，参数相同。

  python3 main.py                启动 HTTP 服务（等同 serve）
  python3 main.py serve --stdio  以 stdio 方式运行（本机客户端直接拉起进程时用）
  python3 main.py fetch <url>    不经过 MCP，直接抓取一个地址并打印结果（调试用）
  python3 main.py token          打印 HTTP 服务使用的鉴权令牌
  python3 main.py check          检查运行环境：配置、数据目录、出网、浏览器
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import platform
import socket
import sys
import time

from .config import load_env_file, load_settings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="webfetch-mcp", description="网页抓取 MCP 服务")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="启动服务（默认命令）")
    serve.add_argument("--host", help="监听地址，默认取 WEBFETCH_HOST 或 0.0.0.0")
    serve.add_argument("--port", type=int, help="监听端口，默认取 WEBFETCH_PORT 或 8000")
    serve.add_argument("--stdio", action="store_true", help="使用 stdio 传输而不是 HTTP")

    fetch = sub.add_parser("fetch", help="直接抓取一个地址并打印结果")
    fetch.add_argument("url")
    fetch.add_argument("--mode", choices=["main", "full", "raw"], default="main")
    fetch.add_argument("--render", choices=["auto", "always", "never"], default="auto")
    fetch.add_argument("--search")
    fetch.add_argument("--offset", type=int)
    fetch.add_argument("--max-tokens", type=int)
    fetch.add_argument("--fresh", action="store_true")

    sub.add_parser("token", help="打印鉴权令牌")
    sub.add_parser("check", help="检查运行环境：配置、数据目录、出网、浏览器")
    return parser


async def _check() -> int:
    """逐项检查这台机器能不能把服务跑好，每项一行。有不通过的项时返回 1。"""
    from .browser import BrowserPool, BrowserUnavailable
    from .http_fetch import FetchError, HttpFetcher
    from .netguard import BlockedAddressError
    from .server import resolve_token

    env_file = load_env_file()
    settings = load_settings()
    problems = 0

    def report(ok: bool | None, label: str, detail: str) -> None:
        nonlocal problems
        problems += ok is False
        print(f"[{'通过' if ok else '注意' if ok is None else '失败'}] {label}：{detail}")

    report(True, "Python", f"{platform.python_version()}（{sys.executable}）")
    report(True, "配置文件", str(env_file) if env_file else "没有找到 .env，全部使用默认值和环境变量")

    try:
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        probe = settings.data_dir / ".write-test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        report(True, "数据目录", f"{settings.data_dir} 可写")
    except OSError as exc:
        report(False, "数据目录", f"{settings.data_dir} 不可写（{exc}）。用 WEBFETCH_DATA_DIR 换一个目录")

    try:
        token = resolve_token(settings)
        if token is None:
            report(None, "访问令牌", "鉴权已关闭，任何能访问端口的人都可以使用本服务")
        elif settings.auth_token:
            report(True, "访问令牌", "已在配置里设置")
        else:
            report(True, "访问令牌", "自动生成，用 `python3 main.py token` 查看")
    except OSError as exc:
        report(False, "访问令牌", f"无法保存自动生成的令牌（{exc}）")

    bind_host = "127.0.0.1" if settings.host in ("0.0.0.0", "::") else settings.host
    try:
        with socket.socket(socket.AF_INET6 if ":" in bind_host else socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((bind_host, settings.port))
        report(True, "监听端口", f"{settings.host}:{settings.port} 可用，MCP 端点是 {settings.path}")
    except OSError:
        report(None, "监听端口", f"{settings.port} 已被占用。如果是本服务已经在运行，这是正常的；否则用 WEBFETCH_PORT 换一个")

    route = f"经代理 {settings.outbound_proxy}" if settings.outbound_proxy else "直连"
    fetcher = HttpFetcher(dataclasses.replace(settings, http_timeout=12.0, retries=0))

    async def reach(url: str) -> str | None:
        started = time.monotonic()
        try:
            fetched = await fetcher.fetch(url)
        except (FetchError, BlockedAddressError) as exc:
            return None if not str(exc) else f"失败：{exc}"
        return f"HTTP {fetched.status}，{time.monotonic() - started:.1f} 秒"

    try:
        domestic, abroad = await asyncio.gather(reach("https://www.baidu.com/"), reach("https://example.com/"))
    finally:
        await fetcher.aclose()
    for label, result in (("出网（国内站点）", domestic), ("出网（国外站点）", abroad)):
        ok = bool(result) and result.startswith("HTTP")
        hint = "" if ok else "。这类站点会抓不到；需要的话在 .env 里用 WEBFETCH_PROXY 设置代理"
        report(ok, label, f"{route}，{result or '失败'}{hint}")

    pool = BrowserPool(settings)
    try:
        channel = await pool.probe()
        report(True, "浏览器渲染", f"可用（{channel}）")
    except BrowserUnavailable as exc:
        if pool.enabled:
            report(False, "浏览器渲染", f"{exc}。服务仍可启动，但必须执行脚本才有内容的页面会抓不全")
        else:
            report(None, "浏览器渲染", f"{exc}：必须执行脚本才有内容的页面会抓不全")
    except Exception as exc:  # noqa: BLE001 —— 自检本身不能因为浏览器的意外错误而崩掉
        report(False, "浏览器渲染", f"启动时出现意外错误（{type(exc).__name__}: {str(exc).strip()[:120]}）。服务仍可启动，但必须执行脚本才有内容的页面会抓不全")
    finally:
        try:
            await pool.aclose()
        except Exception:  # noqa: BLE001
            pass

    print("\n全部通过，可以启动：python3 main.py" if not problems else f"\n有 {problems} 项没有通过，见上面标了“失败”的行。")
    return 1 if problems else 0


async def _fetch_once(args: argparse.Namespace) -> int:
    from .http_fetch import FetchError
    from .pipeline import Pipeline
    from .render import render

    settings = load_settings()
    pipeline = Pipeline(settings)
    try:
        document = await pipeline.get(args.url, mode=args.mode, render=args.render, fresh=args.fresh)
        print(render(document, offset=args.offset, max_tokens=args.max_tokens or settings.default_max_tokens, search=args.search))
        if document.image is not None:
            print(f"（另有一张图片内容：{len(document.image[0]):,} 字节，{document.image[1]}）")
        return 0 if document.state != "error" else 1
    except FetchError as exc:
        print(f"抓取失败: {exc}", file=sys.stderr)
        return 1
    finally:
        await pipeline.aclose()


def main(argv: list[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("trafilatura").setLevel(logging.ERROR)
    command = args.command or "serve"

    if command == "fetch":
        raise SystemExit(asyncio.run(_fetch_once(args)))

    if command == "token":
        from .server import resolve_token

        token = resolve_token(load_settings())
        print(token if token else "（鉴权已关闭）")
        return

    if command == "check":
        logging.getLogger().setLevel(logging.WARNING)
        raise SystemExit(asyncio.run(_check()))

    from .server import serve_http, serve_stdio

    env_file = load_env_file()
    settings = load_settings()
    if env_file:
        logging.getLogger("webfetch").warning("已读取配置文件 %s", env_file)
    overrides = {}
    if getattr(args, "host", None):
        overrides["host"] = args.host
    if getattr(args, "port", None):
        overrides["port"] = args.port
    if overrides:
        settings = dataclasses.replace(settings, **overrides)
    if getattr(args, "stdio", False):
        serve_stdio(settings)
    else:
        try:
            asyncio.run(serve_http(settings))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
