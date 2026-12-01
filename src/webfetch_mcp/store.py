"""本地存档：把成功抓到的内容存在磁盘上，以后实时抓取失败时拿旧副本顶上。

用得越久，能兜住的地址越多。旧副本只在这次实时抓取没成功时才会用，并且输出里会明确写出它是
哪一天保存的，不会冒充实时内容。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import zlib
from dataclasses import asdict, fields
from pathlib import Path

from .document import Document

log = logging.getLogger("webfetch.store")

MAX_DOCUMENT_CHARS = 1_500_000  # 再长的内容不存
_FIELDS = {item.name for item in fields(Document)}


class PageStore:
    def __init__(self, path: Path, *, max_age_days: float, max_mb: int) -> None:
        self.path = path
        self.max_age = max_age_days * 86400.0
        self.max_bytes = max_mb * 1024 * 1024
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        self._broken = False
        self._puts = 0

    def _connect(self) -> sqlite3.Connection | None:
        if self._db is not None or self._broken:
            return self._db
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False, timeout=5.0)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.execute("CREATE TABLE IF NOT EXISTS pages (key TEXT PRIMARY KEY, saved_at REAL NOT NULL, size INTEGER NOT NULL, body BLOB NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS pages_saved_at ON pages (saved_at)")
            db.commit()
            self._db = db
        except (sqlite3.Error, OSError) as exc:
            # 存档只是锦上添花：磁盘不可写之类的问题不应该影响正常抓取
            log.warning("本地存档不可用（%s），本次运行不再使用：%s", self.path, exc)
            self._broken = True
        return self._db

    def put(self, key: str, document: Document) -> None:
        """保存一份完整的实时抓取结果。图片、过长的内容不存。"""
        if document.image is not None or not document.markdown or len(document.markdown) > MAX_DOCUMENT_CHARS:
            return
        data = asdict(document)
        data.pop("image", None)
        body = zlib.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"), 6)
        with self._lock:
            db = self._connect()
            if db is None:
                return
            try:
                db.execute("INSERT OR REPLACE INTO pages (key, saved_at, size, body) VALUES (?, ?, ?, ?)", (key, time.time(), len(body), body))
                db.commit()
                self._puts += 1
                if self._puts % 50 == 1:
                    self._prune(db)
            except sqlite3.Error as exc:
                log.warning("写入本地存档失败：%s", exc)

    def get(self, key: str) -> Document | None:
        """取出保存过的副本；没有或已过期则返回 None。"""
        with self._lock:
            db = self._connect()
            if db is None:
                return None
            try:
                row = db.execute("SELECT saved_at, body FROM pages WHERE key = ?", (key,)).fetchone()
            except sqlite3.Error as exc:
                log.warning("读取本地存档失败：%s", exc)
                return None
        if row is None:
            return None
        saved_at, body = row
        if time.time() - saved_at > self.max_age:
            return None
        try:
            data = json.loads(zlib.decompress(body).decode("utf-8"))
        except (zlib.error, ValueError):
            return None
        # 结构以后可能增减字段：只取现在认识的
        document = Document(**{name: value for name, value in data.items() if name in _FIELDS})
        document.fetched_at = saved_at
        return document

    def _prune(self, db: sqlite3.Connection) -> None:
        db.execute("DELETE FROM pages WHERE saved_at < ?", (time.time() - self.max_age,))
        total = db.execute("SELECT COALESCE(SUM(size), 0) FROM pages").fetchone()[0]
        while total > self.max_bytes:
            # 超出容量：从最旧的开始删
            oldest = db.execute("SELECT key, size FROM pages ORDER BY saved_at LIMIT 200").fetchall()
            if not oldest:
                break
            for key, size in oldest:
                db.execute("DELETE FROM pages WHERE key = ?", (key,))
                total -= size
                if total <= self.max_bytes:
                    break
        db.commit()

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                try:
                    self._db.close()
                finally:
                    self._db = None
