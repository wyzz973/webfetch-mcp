"""用搜索接口拉一批真实 URL，批量评测 webfetch 的成功率和内容质量。

  python eval/search_eval.py collect                 调搜索接口，生成 eval/out/corpus.jsonl
  python eval/search_eval.py run [--limit N] [--per-domain K] [--render auto|never] [--tag 名称] [--store]
  python eval/search_eval.py report [--tag 名称]       汇总某次运行的结果

搜索接口的地址和密钥从项目根目录的 .env 读取（DEEPSEEK_SEARCH_URL / DEEPSEEK_API_KEY）。

质量怎么判：搜索结果里自带该页面的正文摘录。从摘录里均匀取若干个定长片段，看有多少能在
我们抓到的内容里原样找到（"对照命中率"）。命中率高说明抓到的确实是那篇文章；
状态显示成功但命中率很低，说明拿到的可能是登录墙、验证页或提取错了地方。

评测默认关闭本地存档（--store 可打开）：存档会用以前保存的副本顶替这次没抓到的页面，
打开它量出来的就不是"现在能实时抓到多少"了。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval" / "out"

QUERIES = [
    "Python asyncio 入门教程",
    "Kubernetes Pod 一直 Pending 怎么排查",
    "React useEffect 依赖数组 闭包陷阱",
    "MySQL 索引失效的常见原因",
    "大模型 RAG 检索增强 最佳实践",
    "个人所得税 专项附加扣除 标准",
    "劳动合同到期不续签 经济补偿金怎么算",
    "感冒发烧 布洛芬 对乙酰氨基酚 区别",
    "日本旅游签证 办理材料 流程",
    "红烧肉的做法 家常",
    "新能源汽车 购置税 减免政策",
    "考研 数学一 复习规划",
    "美联储 利率决议 最新",
    "A股 半导体板块 行情分析",
    "iPhone 17 Pro 评测",
    "量子计算 最新进展 论文",
    "世界杯 赛程 积分榜",
    "三体 小说 影评 解读",
    "北京 落户 政策 条件",
    "二手房 交易 税费 计算",
    "高血压 饮食 注意事项",
    "Rust 所有权 借用 生命周期 详解",
    "机器学习 梯度下降 原理",
    "Docker 容器 网络模式 区别",
    "深圳 周末 去哪玩 攻略",
    "how to fix CORS error in fetch",
    "PostgreSQL vs MySQL performance comparison",
    "CRISPR gene editing review paper",
    "Federal Reserve interest rate decision",
    "best practices for REST API design",
    "transformer attention mechanism explained",
    "climate change IPCC report summary",
    "how does TLS 1.3 handshake work",
    "TypeScript generics tutorial",
    "Linux kernel scheduler EEVDF",
    "James Webb telescope latest discoveries",
    "Mediterranean diet health benefits study",
    "Model Context Protocol specification",
    "site reliability engineering error budget",
    "history of the fall of the Roman Empire",
]


def load_env() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


# --------------------------------------------------------------------------- 对照命中率

_LINK_TARGET = re.compile(r"\]\([^)]*\)|\[[^\]]*\]:\s*\S+|https?://\S+")
_NON_WORD = re.compile(r"[\W_]+", re.U)


def _norm(text: str) -> str:
    return _NON_WORD.sub("", _LINK_TARGET.sub("", text)).lower()


def reference_overlap(reference: str, markdown: str, *, seg_len: int = 16, max_segs: int = 40) -> float | None:
    ref, doc = _norm(reference), _norm(markdown)
    if len(ref) < seg_len * 4:
        return None
    count = min(max_segs, len(ref) // seg_len)
    step = (len(ref) - seg_len) / max(1, count - 1)
    segments = [ref[int(i * step) : int(i * step) + seg_len] for i in range(count)]
    return sum(1 for seg in segments if seg in doc) / count


# --------------------------------------------------------------------------- collect


async def collect(args: argparse.Namespace) -> None:
    load_env()
    endpoint = os.environ.get("DEEPSEEK_SEARCH_URL")
    key = os.environ.get("DEEPSEEK_API_KEY")
    if not endpoint or not key:
        sys.exit("缺少 DEEPSEEK_SEARCH_URL 或 DEEPSEEK_API_KEY（写在项目根目录的 .env 里）")
    OUT.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    seen: set[str] = set()
    async with httpx.AsyncClient(timeout=60) as client:
        for index, query in enumerate(QUERIES, 1):
            try:
                response = await client.post(endpoint, headers={"Authorization": f"Bearer {key}"}, json={"query": query, "count": args.count})
                response.raise_for_status()
                results = response.json().get("results", [])
            except Exception as exc:  # noqa: BLE001
                print(f"[{index}/{len(QUERIES)}] {query}：搜索失败 {type(exc).__name__} {exc}")
                continue
            fresh = 0
            for item in results:
                url = item.get("url") or ""
                bare = url.split("#", 1)[0]
                if not bare or bare in seen:
                    continue
                seen.add(bare)
                fresh += 1
                rows.append(
                    {
                        "query": query,
                        "url": url,
                        "site": item.get("site_name") or "",
                        "date": item.get("date"),
                        "title": item.get("title") or "",
                        "reference": item.get("content") or item.get("summary") or item.get("snippet") or "",
                    }
                )
            print(f"[{index}/{len(QUERIES)}] {query}：{len(results)} 条，新增 {fresh} 条")
    path = OUT / "corpus.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    hosts = Counter(urlsplit(r["url"]).hostname for r in rows)
    print(f"\n共 {len(rows)} 个不重复地址，{len(hosts)} 个域名，已写入 {path}")
    print("出现最多的域名：", ", ".join(f"{h}×{n}" for h, n in hosts.most_common(15)))


# --------------------------------------------------------------------------- run


def select(rows: list[dict], per_domain: int, limit: int) -> list[dict]:
    taken: Counter[str] = Counter()
    chosen: list[dict] = []
    for row in rows:
        host = urlsplit(row["url"]).hostname or ""
        if taken[host] >= per_domain:
            continue
        taken[host] += 1
        chosen.append(row)
        if len(chosen) >= limit:
            break
    return chosen


async def run(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(ROOT / "src"))
    if not args.store:
        os.environ["WEBFETCH_STORE"] = "off"
    from webfetch_mcp.config import load_settings
    from webfetch_mcp.pipeline import Pipeline

    corpus_path = OUT / "corpus.jsonl"
    if not corpus_path.exists():
        sys.exit("还没有语料，先运行 collect")
    rows = [json.loads(line) for line in corpus_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if args.only:
        wanted = [line.strip() for line in Path(args.only).read_text(encoding="utf-8").splitlines() if line.strip()]
        by_url = {r["url"]: r for r in rows}
        chosen = [by_url[u] for u in wanted if u in by_url]
    else:
        chosen = select(rows, args.per_domain, args.limit)
    print(f"语料 {len(rows)} 条，本次评测 {len(chosen)} 条（每个域名最多 {args.per_domain} 条），render={args.render}", flush=True)

    path = OUT / f"results-{args.tag}.jsonl"
    path.write_text("", encoding="utf-8")
    pipeline = Pipeline(load_settings())
    gate = asyncio.Semaphore(args.concurrency)
    host_gates: dict[str, asyncio.Semaphore] = defaultdict(lambda: asyncio.Semaphore(2))
    records: list[dict] = []
    done = 0

    async def one(row: dict) -> None:
        nonlocal done
        host = urlsplit(row["url"]).hostname or ""
        async with gate, host_gates[host]:
            started = time.monotonic()
            try:
                document = await asyncio.wait_for(pipeline.get(row["url"], render=args.render), timeout=150)
                record = {
                    "state": document.state,
                    "reason": document.reason,
                    "via": document.via,
                    "kind": document.kind,
                    "extractor": document.extractor,
                    "status": document.status,
                    "text_len": document.text_len,
                    "chars": len(document.markdown),
                    "title": document.title,
                    "notes": document.notes,
                    "origin": document.origin,
                    "partial": bool(document.partial),
                    "stale": document.stale_at is not None,
                    "overlap": reference_overlap(row["reference"], document.markdown),
                    "head": document.markdown[:300],
                }
            except Exception as exc:  # noqa: BLE001
                record = {"state": "crash", "reason": f"{type(exc).__name__}: {exc}"[:200], "via": "none", "kind": "error", "extractor": "", "status": 0, "text_len": 0, "chars": 0, "title": None, "notes": [], "overlap": None, "head": ""}
            record.update(url=row["url"], host=host, query=row["query"], ref_len=len(row["reference"]), seconds=round(time.monotonic() - started, 2))
            records.append(record)
            with path.open("a", encoding="utf-8") as handle:  # 边跑边落盘，中途被打断也不丢结果
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            done += 1
            if done % 20 == 0 or done == len(chosen):
                print(f"  进度 {done}/{len(chosen)}", flush=True)

    started = time.monotonic()
    try:
        await asyncio.gather(*(one(row) for row in chosen))
    finally:
        await pipeline.aclose()
    print(f"总耗时 {time.monotonic() - started:.0f} 秒，结果写入 {path}\n", flush=True)
    summarize(records)


# --------------------------------------------------------------------------- report


def verdict(record: dict) -> str:
    """把一条结果归为：成功 / 部分 / 旧副本 / 可疑 / 失败。

    部分：页面没抓到，从开放数据里拿到了一部分（如论文只有题录和摘要）。
    旧副本：这次没抓到，返回的是本地存档里以前保存的内容（只在打开 --store 时出现）。
    """
    if record["state"] != "ok":
        return "失败"
    if record.get("stale"):
        return "旧副本"
    if record.get("partial"):
        return "部分"
    overlap = record.get("overlap")
    if overlap is not None and overlap < 0.25:
        return "可疑"
    return "成功"


def summarize(records: list[dict]) -> None:
    total = len(records)
    if not total:
        print("没有结果")
        return
    verdicts = Counter(verdict(r) for r in records)
    print(f"=== 总览（{total} 条）===")
    for name in ("成功", "部分", "旧副本", "可疑", "失败"):
        if verdicts[name] or name in ("成功", "失败"):
            print(f"  {name}: {verdicts[name]:>4}  {verdicts[name] / total:6.1%}")
    print("\n=== 按状态 ===")
    for state, count in Counter(r["state"] for r in records).most_common():
        print(f"  {state:<11}{count:>4}  {count / total:6.1%}")
    print("\n=== 成功结果的来源 ===")
    good = [r for r in records if verdict(r) == "成功"]
    for key, count in Counter(f"{r['via']}/{r['kind']}/{r['extractor']}" for r in good).most_common():
        print(f"  {key:<34}{count:>4}")
    overlaps = [r["overlap"] for r in good if r.get("overlap") is not None]
    if overlaps:
        buckets = Counter("≥0.8" if o >= 0.8 else "0.5–0.8" if o >= 0.5 else "0.25–0.5" for o in overlaps)
        print(f"\n=== 成功结果的对照命中率（{len(overlaps)} 条有对照）===")
        print(f"  中位数 {statistics.median(overlaps):.2f}，" + "，".join(f"{k}: {buckets[k]}" for k in ("≥0.8", "0.5–0.8", "0.25–0.5")))
    seconds = sorted(r["seconds"] for r in records)
    print(f"\n=== 耗时 ===\n  中位数 {statistics.median(seconds):.1f}s，90 分位 {seconds[int(0.9 * (len(seconds) - 1))]:.1f}s，最长 {seconds[-1]:.1f}s")
    for via in ("http", "browser", "api"):
        part = [r["seconds"] for r in records if r["via"] == via]
        if part:
            print(f"  {via:<8}{len(part):>4} 条，中位数 {statistics.median(part):.1f}s")
    bad = [r for r in records if verdict(r) != "成功"]
    if bad:
        print(f"\n=== 未成功的 {len(bad)} 条 ===")
        for r in sorted(bad, key=lambda item: (item["state"], item["host"])):
            overlap = "-" if r.get("overlap") is None else f"{r['overlap']:.2f}"
            print(f"  [{verdict(r)}] {r['state']:<10} via={r['via']:<7} HTTP {r['status']:<3} 文字={r['text_len']:<6} 命中={overlap:<5} {r['host']}  {r['reason']}")
            print(f"        {r['url'][:120]}")


def report(args: argparse.Namespace) -> None:
    path = OUT / f"results-{args.tag}.jsonl"
    if not path.exists():
        sys.exit(f"找不到 {path}")
    summarize([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_collect = sub.add_parser("collect")
    p_collect.add_argument("--count", type=int, default=10, help="每个查询要多少条结果")
    p_run = sub.add_parser("run")
    p_run.add_argument("--limit", type=int, default=150)
    p_run.add_argument("--per-domain", type=int, default=3)
    p_run.add_argument("--render", choices=["auto", "never", "always"], default="auto")
    p_run.add_argument("--concurrency", type=int, default=8)
    p_run.add_argument("--tag", default="latest")
    p_run.add_argument("--only", help="只评测这个文件里列出的地址（每行一个）")
    p_run.add_argument("--store", action="store_true", help="打开本地存档（默认关闭，见文件开头的说明）")
    p_report = sub.add_parser("report")
    p_report.add_argument("--tag", default="latest")
    args = parser.parse_args()
    if args.command == "collect":
        asyncio.run(collect(args))
    elif args.command == "run":
        asyncio.run(run(args))
    else:
        report(args)


if __name__ == "__main__":
    main()
