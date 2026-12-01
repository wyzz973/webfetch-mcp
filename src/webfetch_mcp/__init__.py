"""webfetch-mcp：网页抓取 MCP 服务。"""

import warnings

__version__ = "0.1.0"

# 正文提取库在导入时会试着加载 SOCKS 代理支持，没装那个可选组件就打一条警告。
# 这里不需要它（出站请求由 httpx 负责），而这条警告每次启动都出现，看起来像是出了错。
warnings.filterwarnings("ignore", message="SOCKS support in urllib3")
