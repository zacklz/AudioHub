"""Compare an explicit catalogue against local evidence without changing the book."""
import os
from pathlib import Path
import unicodedata

from app.engine.book_audit import _NUMBER, audit_book
from app.engine.episode_files import valid_name
from app.engine.library import AUDIO_EXTS
from app.engine.manifest import init_manifest, load_manifest, manifest_path, save_manifest, validate_episode_mapping


def book_folder(book, guard):
    p = Path(book.get("library_dir") or "")
    if (not p.is_absolute() or not p.is_dir() or p.resolve() != p
            or p == guard.library_root or not guard.is_library_path(p)
            or manifest_path(p).is_symlink()):
        raise ValueError("书目目录或清单路径不可用")
    return p


def _key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _inventory(folder):
    names = {}
    uncertain = False
    for path in folder.iterdir():
        if path.name.startswith("."):
            continue
        if path.is_symlink() or path.is_dir():
            uncertain = True
            continue
        if path.suffix.lower() not in AUDIO_EXTS:
            continue
        stem = path.stem.lstrip("\ufeff\u200b")
        m = _NUMBER.match(stem)
        if not m or not path.is_file():
            uncertain = True
            continue
        i = int(m.group(1) or m.group(2))
        if i in names or not i:
            uncertain = True
        names[i] = _key(stem[m.end():])
    return names, uncertain


def compare(book, folder, source, album_id, adapter):
    report = audit_book(folder)
    manifest = load_manifest(folder) or {}
    rows = manifest.get("episodes", [])
    if book.get("album_id") and (book.get("source"), str(book["album_id"])) != (source, album_id):
        raise ValueError("请使用本书已绑定的专辑")
    if manifest_path(folder).exists() and not rows:
        raise ValueError("清单为空，请先检查清单")
    if rows and (manifest.get("source"), str(manifest.get("album_id"))) != (source, album_id):
        raise ValueError("清单来源或专辑与本次比对不一致")
    try:
        title, tracks = adapter.episodes(album_id)
    except Exception as exc:
        raise RuntimeError("平台目录读取失败，请稍后再试") from exc
    remote = [e.to_dict() for e in tracks]
    if not remote:
        raise ValueError("平台目录为空")
    validate_episode_mapping(rows, remote, set())
    for group in (rows, remote):
        if (len({int(e["index"]) for e in group}) != len(group)
                or any(str(e["id"]).strip().lower() in ("none", "null") for e in group)):
            raise ValueError("目录含重复集号或无效标识")
    catalog = {int(e["index"]): e for e in remote}
    local = {int(e["index"]): e for e in rows}
    skipped = set(map(int, book.get("skip_indices") or [])) | set(map(int, manifest.get("skipped") or []))
    names, uncertain = _inventory(folder)
    eligible, reasons = {}, []
    matched = {i for i, name in names.items() if i in catalog and len(name) >= 3
               and name == _key(catalog[i].get("title") or "")}
    if uncertain:
        reasons.append("存在分卷、软链接、重复或无法识别的文件编号，请先人工核对")
    if rows:
        if not book.get("album_id") or not set(local).issubset(catalog):
            reasons.append("书目未绑定或平台目录不完整")
        for item in report["issues"]:
            i = item["index"]
            if item["kind"] in {"missing", "pending"} and i not in names and i in catalog:
                name = local[i].get("file")
                if not name or (valid_name(name) and not (folder / name).exists() and not (folder / name).is_symlink()):
                    eligible[i] = "章节标识一致"
    elif not names or len(matched) < 2 or len(matched) < len(names) * .95:
        reasons.append("同编号标题匹配不足 95% 或不足两条，无法确认演播版本")
    anchors = set(local) & set(catalog) if rows else matched
    for gap in report["issues"]:
        if gap["kind"] != "gap":
            continue
        a, b = gap["index"], gap["end"]
        if a - 1 not in anchors or b + 1 not in anchors:
            continue
        if b - a + 1 <= len(catalog) and all(i in catalog for i in range(a, b + 1)):
            evidence = "缺口两侧章节标识吻合" if rows else "缺口两侧标题吻合"
            eligible.update((i, evidence) for i in range(a, b + 1))
    candidates = []
    for i in sorted(eligible):
        if i in skipped or i in names:
            continue
        ep = catalog[i]
        candidates.append(dict(index=i, id=str(ep["id"]), title=ep.get("title") or "",
                               evidence=eligible[i], insert=bool(rows and i not in local), is_paid=bool(ep.get("is_paid"))))
    return dict(source=source, album_id=album_id, title=title, total=len(catalog),
                mode="manifest" if rows else "filenames", local_count=len(local or names),
                matched=len(set(local) & set(catalog)) if rows else len(matched),
                blocked="。".join(reasons), candidates=[] if reasons else candidates)


def selected_rows(plan, selection):
    if not selection or len(selection) > 100 or len({r["index"] for r in selection}) != len(selection):
        raise ValueError("每次请选择 1–100 个不同的章节")
    available = {r["index"]: r for r in plan["candidates"]}
    result = []
    for row in selection:
        current = available.get(row["index"])
        if not current or any(current[k] != row[k] for k in ("id", "title")):
            raise ValueError("目录或本地文件已变化，请重新比对")
        result.append(current)
    return result


def prepare_repair(task, db, guard, adapter):
    """Build a task-only manifest. Never replace a book manifest with this subset."""
    book = db.get_book(task["book_id"])
    if not book or str(book_folder(book, guard)) != task["output_dir"]:
        raise ValueError("书目或路径已变化")
    folder = Path(task["output_dir"])
    params = task["params"]
    selection = params["selection"]
    plan = compare(book, folder, task["source"], task["album_id"], adapter)
    if plan["mode"] != params["repair_mode"] or plan["blocked"]:
        raise ValueError(plan["blocked"] or "清单状态已改变")
    done = {r["ep_index"]: r for r in db.get_task_episodes(task["id"]) if r["done"]}
    todo = [r for r in selection if r["index"] not in done]
    if todo:
        selected_rows(plan, todo)
    subset = init_manifest(task["source"], task["album_id"], book["title"], selection)
    subset["total"] = plan["total"]
    for row, original in zip(subset["episodes"], selection):
        row["is_paid"] = original["is_paid"]
        row["insert"] = original["insert"]
        old = done.get(row["index"])
        if old:
            name = old["file_name"]
            if (not valid_name(name) or (folder / name).is_symlink() or not (folder / name).is_file()
                    or (folder / name).stat().st_size != old["file_size"]):
                raise ValueError("已完成章节有变化，请重新比对")
            row.update(done=True, file=name, size=old["file_size"], duration=old["duration_sec"])
    return subset


def install_repair(folder, task, ep, tr):
    """Install a validated file without clobbering existing audio or other rows."""
    path = Path(tr.final_path)
    dest = folder / path.name
    if (folder.resolve() != folder or path.parent.parent != folder or path.is_symlink() or not path.is_file()
            or path.suffix.lower() not in AUDIO_EXTS or path.stat().st_size <= 4096):
        raise ValueError("补集文件未通过检查")
    names, uncertain = _inventory(folder)
    if uncertain or ep["index"] in names or manifest_path(folder).is_symlink():
        raise ValueError("书库文件发生变化，请重新比对")
    manifest = load_manifest(folder)
    if task["params"]["repair_mode"] == "manifest":
        if (not manifest or manifest.get("source") != task["source"]
                or str(manifest.get("album_id")) != task["album_id"]):
            raise ValueError("书库来源发生变化")
        rows = [r for r in manifest["episodes"] if int(r["index"]) == ep["index"]]
        if ep["index"] in set(map(int, manifest.get("skipped") or [])):
            raise ValueError("章节已设为跳过")
        if not rows and ep["insert"]:
            validate_episode_mapping(manifest["episodes"], [ep], set())
            rows = [dict(id=ep["id"], index=ep["index"], title=ep["title"])]
            manifest["episodes"].extend(rows)
            manifest["episodes"].sort(key=lambda r: int(r["index"]))
            manifest["total"] = len(manifest["episodes"])
        if len(rows) != 1 or str(rows[0]["id"]) != ep["id"]:
            raise ValueError("章节对应关系发生变化")
        row = rows[0]
        name = row.get("file")
        if name and (not valid_name(name) or (folder / name).exists() or (folder / name).is_symlink()):
            raise ValueError("原文件已存在，停止补集")
        row.update(done=True, file=dest.name, size=path.stat().st_size,
                   duration=tr.duration_sec, attempts=int(ep.get("attempts") or 0) + 1)
    elif manifest is not None:
        raise ValueError("本地清单已变化")
    os.link(path, dest)
    if manifest is not None:
        try:
            save_manifest(folder, manifest)
        except Exception:
            # Remove only the link we just installed, never an existing or replaced file.
            if not dest.is_symlink() and dest.samefile(path):
                dest.unlink()
            raise
    tr.final_path = str(dest)
