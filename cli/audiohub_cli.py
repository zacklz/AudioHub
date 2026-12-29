#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Zero-dependency CLI client for Audio Hub (designed for Agents & scripting)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _load_env_file(path: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


def resolve_conn() -> Tuple[str, str]:
    url = os.environ.get("AUDIOHUB_URL", "").strip()
    key = os.environ.get("AUDIOHUB_API_KEY", "").strip()
    if not (url and key):
        env_path = Path(os.path.expanduser("~/.cc-connect/secrets/audiohub.env"))
        vals = _load_env_file(env_path)
        url = url or vals.get("AUDIOHUB_URL", "")
        key = key or vals.get("AUDIOHUB_API_KEY", "")
    url = (url or "http://127.0.0.1:8120").rstrip("/")
    return url, key


def api_call(
    method: str,
    path: str,
    *,
    query: Optional[Dict[str, Any]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 120,
) -> Any:
    base_url, api_key = resolve_conn()
    full_url = base_url + path
    if query:
        clean_q = {k: v for k, v in query.items() if v is not None and v != ""}
        if clean_q:
            full_url += "?" + urllib.parse.urlencode(clean_q)
    headers: Dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(full_url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "ignore")
        sys.stderr.write(f"HTTP {e.code} {method} {path}: {body}\n")
        sys.exit(2)


def _print_out(obj: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=2))
        return
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _parse_skip(raw: str) -> List[int]:
    out: List[int] = []
    if not raw:
        return out
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        if "-" in p:
            a, b = p.split("-", 1)
            out.extend(range(int(a), int(b) + 1))
        else:
            out.append(int(p))
    return sorted(set(out))


def main() -> int:
    ap = argparse.ArgumentParser(description="Audio Hub Agent CLI")
    ap.add_argument("--json", action="store_true", help="输出原始 JSON")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("health", help="服务探活")
    sub.add_parser("capabilities", help="Agent API 能力自发现")
    sub.add_parser("overview", help="服务/账号/配额/活跃任务快照")
    sub.add_parser("library", help="只读盘库去重清单")

    p = sub.add_parser("sources", help="三源状态")
    p.add_argument("--check", action="store_true", help="主动校验登录态")

    p = sub.add_parser("search", help="多源聚合搜索")
    p.add_argument("keyword")
    p.add_argument("--src", default="all", choices=["all", "xima", "qqvip", "kw"])
    p.add_argument("--page", type=int, default=1)

    p = sub.add_parser("episodes", help="查询剧集与片花辅助提示")
    p.add_argument("src", choices=["xima", "qqvip", "kw"])
    p.add_argument("album_id")

    p = sub.add_parser("probe", help="运行可取率探针")
    p.add_argument("src", choices=["xima", "qqvip", "kw"])
    p.add_argument("album_id")
    p.add_argument("--sample-n", type=int, default=20)

    p = sub.add_parser("quick-order", help="Agent 一站式预检/编排下单")
    p.add_argument("src", choices=["xima", "qqvip", "kw"])
    p.add_argument("album_id")
    p.add_argument("--title", default="")
    p.add_argument("--narrator", default="")
    p.add_argument("--skip", default="", help="排除集号，如 1-3,63")
    p.add_argument("--profile", default="conservative", choices=["conservative", "standard", "fast", "custom"])
    p.add_argument("--execute", action="store_true", help="真正执行试水并入队（默认 dry-run）")
    p.add_argument("--no-probe", action="store_true")
    p.add_argument("--force-after-probe-warn", action="store_true")

    p = sub.add_parser("discover", help="热门榜单发现")
    p.add_argument("--src", default="xima", choices=["xima", "qqvip"])
    p.add_argument("--category", default="all")
    p.add_argument("--sort", default="hot")

    sub.add_parser("books", help="查看已登记听书库书目")
    sub.add_parser("books-import", help="只读扫描并导入存量听书库")
    sub.add_parser("sub-check", help="检查全部已订阅连载书目")

    p = sub.add_parser("scrape-browse", help="浏览本地媒体目录（刮削整理用）")
    p.add_argument("--path", default="")

    p = sub.add_parser("scrape-match", help="联网匹配有声书元数据")
    p.add_argument("keyword")
    p.add_argument("--src", default="all", choices=["all", "xima", "qqvip", "kw"])

    p = sub.add_parser("tasks", help="任务列表")
    p.add_argument("--status", default="")
    p.add_argument("--limit", type=int, default=50)

    for cname in ("task", "logs", "pause", "resume", "cancel"):
        sp = sub.add_parser(cname)
        sp.add_argument("task_id")

    p = sub.add_parser("retry", help="重试失败集或指定集")
    p.add_argument("task_id")
    p.add_argument("--episodes", default="", help="集号列表，如 1,5,9")

    p = sub.add_parser("events", help="查看事件与通知状态")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--type", default="")

    args = ap.parse_args()
    c = args.cmd

    if c == "health":
        res = api_call("GET", "/api/health")
    elif c == "capabilities":
        res = api_call("GET", "/api/agent/capabilities")
    elif c == "overview":
        res = api_call("GET", "/api/agent/overview")
    elif c == "library":
        res = api_call("GET", "/api/agent/library")
        if not args.json:
            print(f"听书库共 {res['book_count']} 本（{res['manifest_count']} 本带 .manifest.json）:")
            for b in res["books"]:
                tag = f"[{b['manifest']['source']}:{b['manifest']['album_id']}]" if b.get("manifest") else "[未绑定源]"
                print(f"  - {b['folder']} ({b['audio_files']} 轨) {tag}")
            return 0
    elif c == "sources":
        res = api_call("GET", "/api/sources", query={"check": "true" if args.check else None})
    elif c == "search":
        res = api_call("GET", "/api/search", query={"src": args.src, "q": args.keyword, "page": args.page})
        if not args.json:
            for it in res.get("results") or []:
                lib = " [已在库]" if it.get("in_library") else ""
                print(f"[{it['source']}] {it['id']} | {it['title']}{lib} | 演播:{it.get('narrator') or '-'} | 集数:{it.get('episode_count') or '-'}")
            if res.get("errors"):
                print("异常源:", res["errors"], file=sys.stderr)
            return 0
    elif c == "episodes":
        res = api_call("GET", f"/api/albums/{args.src}/{urllib.parse.quote(args.album_id)}/episodes")
    elif c == "probe":
        res = api_call("POST", f"/api/albums/{args.src}/{urllib.parse.quote(args.album_id)}/probe", payload={"sample_n": args.sample_n})
    elif c == "quick-order":
        payload = {
            "source": args.src,
            "album_id": args.album_id,
            "title": args.title,
            "narrator": args.narrator,
            "skip": _parse_skip(args.skip),
            "profile": args.profile,
            "dry_run": not args.execute,
            "run_probe": not args.no_probe,
            "force_after_probe_warn": args.force_after_probe_warn,
        }
        res = api_call("POST", "/api/agent/quick-order", payload=payload, timeout=180)
    elif c == "tasks":
        res = api_call("GET", "/api/tasks", query={"status": args.status or None, "limit": args.limit})
    elif c == "task":
        res = api_call("GET", f"/api/tasks/{args.task_id}")
    elif c == "logs":
        res = api_call("GET", f"/api/tasks/{args.task_id}/logs")
    elif c in ("pause", "resume", "cancel"):
        res = api_call("POST", f"/api/tasks/{args.task_id}/{c}")
    elif c == "retry":
        eps = _parse_skip(args.episodes) if args.episodes else None
        res = api_call("POST", f"/api/tasks/{args.task_id}/retry", payload={"episodes": eps})
    elif c == "events":
        res = api_call("GET", "/api/events", query={"limit": args.limit, "event_type": args.type or None})
    elif c == "discover":
        res = api_call("GET", "/api/discover", query={"src": args.src, "category": args.category, "sort": args.sort})
    elif c == "books":
        res = api_call("GET", "/api/books")
    elif c == "books-import":
        res = api_call("POST", "/api/books/import")
    elif c == "sub-check":
        res = api_call("POST", "/api/subscriptions/check-all")
    elif c == "scrape-browse":
        res = api_call("GET", "/api/scraper/browse", query={"path": args.path or None})
    elif c == "scrape-match":
        res = api_call("POST", "/api/scraper/match", payload={"keyword": args.keyword, "src": args.src})
    else:
        raise ValueError(c)

    _print_out(res, args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
