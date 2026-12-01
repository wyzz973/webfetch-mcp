"""一次抓取的结果。抓取流程、站点适配、本地存档、输出渲染都围绕这个结构。"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Document:
    requested_url: str
    final_url: str
    status: int = 0  # HTTP 状态码；0 表示没有拿到响应
    via: str = "none"  # http | browser | api（站点官方接口或开放数据接口）| none
    # html | markdown | text | json | pdf | office | image | binary | raw | paper | package | qa | error
    kind: str = "error"
    # ok | blocked（被访问验证拦截）| thin（内容过少）| not_found | http_error
    # | unsupported（拿到了但转不成文本）| error（没拿到响应）
    state: str = "error"
    reason: str = ""
    mode: str = "main"
    title: str | None = None
    markdown: str = ""
    extractor: str = ""
    text_len: int = 0
    notes: list[str] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    image: tuple[bytes, str] | None = None
    anchor_offset: int | None = None
    content_type: str = ""
    size: int = 0
    elapsed_ms: int = 0
    fetched_at: float = 0.0

    # --- 内容不是直接从所请求的页面读到时，下面几项说明它的来历 ---
    # 内容来自哪里（如"npm 官方 registry 接口"），输出时写在"方式"一栏
    origin: str = ""
    # 输出时"状态"一栏的文字；为空则按 HTTP 状态码显示
    status_text: str = ""
    # 非空表示只拿到了部分内容（如论文只有题录和摘要），这里是给读者的说明
    partial: str = ""
    # 这份内容是本服务以前保存的副本时：当时的抓取时间，以及这次实时抓取为什么没成功
    stale_at: float | None = None
    stale_reason: str = ""

    @property
    def complete(self) -> bool:
        """本次实时拿到的完整内容（不是旧副本，也不是只有一部分）。"""
        return self.state == "ok" and not self.partial and self.stale_at is None


def describe_failure(document: Document) -> str:
    """一句话说明这次抓取为什么没成功，用于写进替代内容的说明里。"""
    if document.state == "blocked":
        return document.reason or "被站点拦截"
    if document.state == "thin":
        return "页面内容过少"
    if document.state == "not_found":
        return document.reason or "页面不存在"
    if document.state == "http_error":
        return f"站点返回 {document.reason}" if document.reason else "站点报错"
    if document.state == "error":
        return (document.notes[0] if document.notes else "请求失败")[:80]
    return document.reason or document.state
