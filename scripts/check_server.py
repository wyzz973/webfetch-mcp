"""部署后自检：用 MCP 客户端连上服务，列出工具并实际调用一次。

用法：
  python scripts/check_server.py http://服务器地址:8000/mcp  <令牌>  [要抓取的测试地址]
"""

from __future__ import annotations

import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client


async def main(url: str, token: str, target: str) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with create_mcp_http_client(headers=headers) as http_client:
        async with streamable_http_client(url, http_client=http_client) as streams:
            async with ClientSession(streams[0], streams[1]) as session:
                init = await session.initialize()
                print(f"已连接：{init.server_info.name} {init.server_info.version}，协议版本 {init.protocol_version}")
                tools = await session.list_tools()
                for tool in tools.tools:
                    props = list((tool.input_schema or {}).get("properties", {}))
                    print(f"工具 {tool.name}：参数 {props}，_meta={tool.meta}")
                result = await session.call_tool("fetch", {"url": target, "max_tokens": 300})
                kinds = [block.type for block in result.content]
                print(f"\n调用 fetch({target!r})：is_error={result.is_error}，内容块={kinds}")
                for block in result.content:
                    if block.type == "text":
                        print(block.text[:900])
                return 1 if result.is_error else 0


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    endpoint = sys.argv[1]
    secret = sys.argv[2] if len(sys.argv) > 2 else ""
    test_url = sys.argv[3] if len(sys.argv) > 3 else "https://example.com/"
    raise SystemExit(asyncio.run(main(endpoint, secret, test_url)))
