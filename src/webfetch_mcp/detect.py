"""判断拿到的页面是不是"真内容"：被拦截的质询页、JS 空壳、内容过少、软 404。

这里只做识别，不做绕过。识别出来之后的处理是：换成真实浏览器渲染再试一次；
仍然不行就把状态如实告诉调用方。
"""

from __future__ import annotations

import re

# 这些状态码配合"几乎没有正文"时，基本就是访问被拒或要求验证
CHALLENGE_STATUS = {401, 403, 405, 406, 412, 418, 429, 451, 468, 503, 520, 521, 522, 523, 524, 525, 526, 530}

_CHALLENGE_MARKERS = re.compile(
    "|".join(
        [
            r"just a moment",
            r"checking your browser",
            r"attention required",
            r"cf-chl-",
            r"challenge-platform",
            r"enable javascript and cookies",
            r"verify(?:ing)? (?:that )?you are (?:a )?human",
            r"are you a robot",
            r"making sure you'?re not a bot",
            r"prove your humanity",
            r"unusual traffic",
            r"access denied",
            r"request blocked",
            r"pardon our interruption",
            r"incapsula",
            r"px-captcha",
            r"datadome",
            r"captcha",
            r"anubis",
            r"安全验证",
            r"人机验证",
            r"环境异常",
            r"访问验证",
            r"滑动验证",
            r"拖动滑块",
            r"请完成验证",
            r"输入验证码",
            r"确认你是不是机器人",
            r"异常访问",
            r"请求存在异常",
            r"访问过于频繁",
            r"请求过于频繁",
            r"操作过于频繁",
            r"拒绝访问",
            r"EO_Bot_Ssid",
            r"__tst_status",
            r"acw_sc__v2",
        ]
    ),
    re.I,
)

_LOGIN_MARKERS = re.compile(
    r"登录后(?:查看|阅读|继续|可见)|请先登录|扫码登录|登录即可|sign in to (?:continue|view|read)|log in to (?:continue|view|read)",
    re.I,
)

_NOT_FOUND_MARKERS = re.compile(
    r"404\s*(?:not found|错误|页面)|page (?:was |is |could )?not (?:be )?found|页面(?:不存在|未找到|找不到|已删除|走丢)"
    r"|(?:无法|未能)找到(?:您|你)?(?:要找|访问|请求)的|内容(?:不存在|已被删除|已下线)|该(?:文章|页面|内容)(?:不存在|已被删除|已删除)",
    re.I,
)

_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_WS = re.compile(r"\s+")


def has_challenge_markers(sample: str) -> bool:
    return bool(_CHALLENGE_MARKERS.search(sample))


def blocked_reason(status: int, headers: dict[str, str], raw_sample: str, text_len: int) -> str | None:
    """返回被拦截的原因；看起来正常则返回 None。

    raw_sample 是原始响应（HTML）或浏览器可见文字的开头一段；text_len 是提取出的可见文字数。
    正文足够长时即使出现"验证码"之类的词也不算拦截——那多半是正文在讨论这个话题。
    """
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return "Cloudflare 人机质询"
    if headers.get("x-amzn-waf-action", "").lower() in ("challenge", "captcha"):
        return "AWS WAF 访问检查"
    if text_len >= 1500:
        return None
    marker = _CHALLENGE_MARKERS.search(raw_sample)
    if status in CHALLENGE_STATUS:
        return f"HTTP {status}" + (f"，页面含验证/拦截特征（{marker.group(0)}）" if marker else "")
    if status == 202 and text_len < 600:
        # 不少防护服务用"202 + 一段脚本"表示：先在浏览器里跑完检查再来
        return "HTTP 202，站点要求先通过脚本检查"
    if marker and text_len < 600:
        return f"页面含验证/拦截特征（{marker.group(0)}）"
    return None


def is_thin(text_len: int, raw_len: int, has_script: bool, markdown: str = "") -> bool:
    """内容是否少得可疑。"""
    if text_len < 80:
        return True  # 基本是空的
    if text_len < 800 and has_script:
        return True  # 带脚本的页面只提取出一点点：多半内容要靠脚本加载
    if unrendered_template(markdown):
        return True
    return text_len < 800 and raw_len > 20_000


def unrendered_template(markdown: str) -> bool:
    """前端模板没有被渲染，页面上留着成片的 {{占位符}}。

    只在占位符密集时才算：讲模板语法的长文档里也会出现 {{ }}，那是正文。
    """
    count = len(re.findall(r"\{\{\s*[\w.$\[\]()' ]{1,60}\}\}", markdown))
    return count >= 3 and count * 250 > len(markdown)


def link_heavy(markdown: str) -> bool:
    """可见文字里超过一半是链接文字：更像导航外壳，而不是一篇内容。"""
    visible = len(_WS.sub("", _LINK.sub(r"\1", markdown)))
    if visible < 200:
        return False
    linked = sum(len(_WS.sub("", match.group(1))) for match in _LINK.finditer(markdown))
    return linked > 0.5 * visible


def soft_not_found(markdown: str, text_len: int) -> bool:
    """状态码是 200，但页面内容说的是"找不到"。"""
    return text_len < 1200 and bool(_NOT_FOUND_MARKERS.search(markdown[:500]))


def login_hint(markdown: str) -> bool:
    return bool(_LOGIN_MARKERS.search(markdown[:3000]))
