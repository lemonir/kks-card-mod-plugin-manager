"""缺失 Mod 诊断与按需联网补齐引擎。"""
from __future__ import annotations

import json
import logging
import re
import socket
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import __version__, diagnostics
from .config import BUNDLED_MANUAL_LINKS_PATH, MANUAL_LINKS_PATH, RUNTIME_DIR, temp_root
from .index_db import IndexDB
from .parsers import inspect_zipmod, read_zipmod_manifest
from .safety import ToolError, safe_copy, safe_target

ProgressCB = Callable[[int, int, str], None]

UA = f"KKS-Studio-Desk/{__version__} (offline-friendly)"
HREF_RE = re.compile(r'href="([^"]+)"', re.IGNORECASE)
ZIPMOD_RE = re.compile(r"\.(zipmod|zipmod_|zip)$", re.IGNORECASE)
ART_RE = re.compile(
    r'<article class="mod-library-item[^"]*">\s*'
    r'<a class="mod-library-item-link" href="([^"]+)">(.*?)</a>\s*</article>',
    re.S,
)
FIELD_RE = re.compile(
    r'<span class="eyebrow">([^<]+)</span>\s*'
    r'(?:<strong>|<span>|<code>)(.*?)(?:</strong>|</span>|</code>)',
    re.S,
)
TOTAL_RE = re.compile(r'pagination-ellipsis">\s*\d+\s*/\s*(\d+)\s*<')

HOST_BADGES = [
    ("patreon.com", "Patreon"),
    ("pixiv.net", "Pixiv"),
    ("booth.pm", "Booth"),
    ("koikatsucards.com", "KK Archive"),
    ("betterrepack.com", "BetterRepack"),
    ("t.me", "Telegram"),
    ("gumroad.com", "Gumroad"),
    ("mega.nz", "MEGA"),
    ("drive.google", "Google Drive"),
    ("github.com", "GitHub"),
]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (s or "").lower())


def is_search_url(url: str) -> bool:
    u = (url or "").lower()
    return (
        "bing.com/search" in u
        or "google.com/search" in u
        or "/search?" in u
        or "search?q=" in u
        or "booth.pm/ja/search/" in u
    )


def platform_badge(label: str, url: str) -> str:
    u = (url or "").lower()
    for host, name in HOST_BADGES:
        if host in u:
            return name
    head = (label or "").split("：")[0].strip()
    return head if 0 < len(head) <= 16 else "链接"


# -------------------- manual_links.json 读写 --------------------

def load_manual_links(path: Path | None = None) -> dict[str, list[dict[str, str]]]:
    if path:
        target = Path(path)
    elif MANUAL_LINKS_PATH.is_file():
        target = MANUAL_LINKS_PATH
    elif BUNDLED_MANUAL_LINKS_PATH.is_file():
        target = BUNDLED_MANUAL_LINKS_PATH
    else:
        return {}
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    out: dict[str, list[dict[str, str]]] = {}
    for k, v in raw.items():
        if k.startswith("_") or not isinstance(v, list):
            continue
        cleaned = [
            {"label": str(x.get("label") or "自定义链接"), "url": str(x.get("url") or "").strip()}
            for x in v
            if isinstance(x, dict) and str(x.get("url") or "").strip().startswith("http")
        ]
        if cleaned:
            out[k] = cleaned
    return out


def _save_manual_links(data: dict[str, list[dict[str, str]]], path: Path | None = None) -> None:
    target = Path(path) if path else MANUAL_LINKS_PATH
    payload: dict[str, Any] = {
        "_说明": "人工核实过的下载来源，按角色卡/服装卡里的 GUID 精确匹配。",
    }
    payload.update(data)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def add_manual_link(guid: str, label: str, url: str, path: Path | None = None) -> dict[str, list[dict[str, str]]]:
    g = guid.strip()
    u = url.strip()
    if not g:
        raise ToolError("invalid_guid", "GUID 不能为空")
    if not u.startswith(("http://", "https://")):
        raise ToolError("invalid_url", "链接必须以 http:// 或 https:// 开头")
    data = load_manual_links(path)
    # 大小写匹配已有键
    key = next((k for k in data if k.lower() == g.lower()), g)
    lst = data.setdefault(key, [])
    if not any(x["url"] == u for x in lst):
        lst.insert(0, {"label": label.strip() or platform_badge("", u), "url": u})
    _save_manual_links(data, path)
    return data


def remove_manual_link(guid: str, url: str, path: Path | None = None) -> dict[str, list[dict[str, str]]]:
    data = load_manual_links(path)
    g_low = guid.strip().lower()
    for k in list(data.keys()):
        if k.lower() == g_low:
            data[k] = [x for x in data[k] if x["url"] != url.strip()]
            if not data[k]:
                del data[k]
    _save_manual_links(data, path)
    return data


# -------------------- 搜索兜底与源站缓存读取 --------------------

def search_links(guid: str) -> list[dict[str, str]]:
    author = re.split(r"[._\-\s]", guid.strip("[]() "))[0] or guid
    out = [
        {
            "label": "Bing 精确搜索 GUID",
            "url": f"https://cn.bing.com/search?q={urllib.parse.quote(f'\"{guid}\" koikatsu zipmod')}&ensearch=1",
            "kind": "search",
        }
    ]
    if len(author) >= 3:
        out.append({
            "label": f"Patreon 搜索 {author}",
            "url": f"https://www.patreon.com/search?q={urllib.parse.quote(author + ' koikatsu')}",
            "kind": "search",
        })
        out.append({
            "label": f"Booth 搜索 {author}",
            "url": f"https://booth.pm/ja/search/{urllib.parse.quote(author)}",
            "kind": "search",
        })
    return out


def _cache_dir() -> Path:
    d = RUNTIME_DIR / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_cached_sources() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    br_entries, ka_entries = [], []
    br_file = _cache_dir() / "source_betterrepack.json"
    ka_file = _cache_dir() / "source_kkarchive.json"
    if br_file.is_file():
        try:
            br_entries = json.loads(br_file.read_text(encoding="utf-8")).get("entries", [])
        except Exception:
            pass
    if ka_file.is_file():
        try:
            ka_entries = json.loads(ka_file.read_text(encoding="utf-8")).get("entries", [])
        except Exception:
            pass
    return br_entries, ka_entries


def _load_br_guid_cache(cache_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    cfile = (cache_dir or _cache_dir()) / "br_guid_cache.json"
    if not cfile.is_file():
        return {}
    try:
        raw = json.loads(cfile.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_br_guid_cache(cache: dict[str, dict[str, Any]], cache_dir: Path | None = None) -> None:
    cfile = (cache_dir or _cache_dir()) / "br_guid_cache.json"
    cfile.parent.mkdir(parents=True, exist_ok=True)
    cfile.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def _build_source_index(
    br_entries: list[dict], ka_entries: list[dict]
) -> tuple[list[tuple[dict, str]], dict[str, dict]]:
    ka_map: dict[str, dict] = {}
    for e in ka_entries:
        g = _norm(e.get("guid") or "")
        if g and e.get("detail_url") and g not in ka_map:
            ka_map[g] = e
    br_indexed: list[tuple[dict, str]] = []
    seen_urls: set[str] = set()
    for e in br_entries:
        fn_raw = e.get("filename") or ""
        u = e.get("url") or ""
        if not fn_raw or (u and u in seen_urls):
            continue
        if u:
            seen_urls.add(u)
        br_indexed.append((e, _norm(fn_raw)))
    return br_indexed, ka_map


def _filename_stem_norm(filename: str) -> str:
    fn = (filename or "").strip()
    for ext in (".zipmod.xltd", ".zipmod_", ".zipmod", ".zip"):
        if fn.lower().endswith(ext):
            fn = fn[: -len(ext)]
            break
    return _norm(fn)


def _build_known_filename_guids(
    ka_entries: list[dict],
    db: IndexDB | None = None,
    br_guid_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, set[str]]:
    """汇总 KK Archive、本地已索引 Mod 与探测缓存中的 文件名 -> 已知 GUID 集合。"""
    fn_map: dict[str, set[str]] = {}

    def _add(fname: str, guid_val: str) -> None:
        fl = (fname or "").strip().lower()
        gn = _norm(guid_val)
        if fl and gn:
            fn_map.setdefault(fl, set()).add(gn)

    for e in ka_entries:
        _add(e.get("filename") or "", e.get("guid") or "")

    if db is not None:
        try:
            for name, guid in db.list_mod_filename_guids():
                _add(name, guid)
        except Exception:
            pass

    if br_guid_cache:
        for fn_low, entry in br_guid_cache.items():
            if not isinstance(entry, dict):
                continue
            _add(fn_low, entry.get("guid") or "")
            for mg in entry.get("migration_guids") or []:
                _add(fn_low, mg)

    return fn_map


def _find_br_candidates(
    guid: str,
    br_indexed: list[tuple[dict, str]],
    known_fn_guids: dict[str, set[str]] | None = None,
) -> list[dict]:
    """按 GUID 匹配 BetterRepack 候选并剔除已知 GUID 明确不符的压缩包。"""
    gn = _norm(guid)
    if not gn:
        return []
    tokens = [t for t in re.split(r"[.\-_]", gn) if len(t) >= 6]
    matched: list[dict] = []
    for e, fn in br_indexed:
        if not _cand_matches_guid(gn, tokens, fn):
            continue
        if known_fn_guids:
            fn_low = (e.get("filename") or "").strip().lower()
            known_set = known_fn_guids.get(fn_low)
            if known_set and gn not in known_set:
                continue
        matched.append(e)

    matched.sort(
        key=lambda e: (
            0 if _filename_stem_norm(e.get("filename") or "") == gn else 1,
            abs(len(_filename_stem_norm(e.get("filename") or "")) - len(gn)),
        )
    )
    return matched


def _cand_matches_guid(gn: str, tokens: list[str], fn: str) -> bool:
    """避免短 GUID（如 '1'）误匹配含版本号的无关压缩包。"""
    if not gn or not fn:
        return False
    if len(gn) < 4:
        stem = fn
        for ext in (".zipmod.xltd", ".zipmod_", ".zipmod", ".zip"):
            if stem.endswith(ext):
                stem = stem[: -len(ext)]
                break
        return stem == gn
    return gn in fn or (len(tokens) >= 2 and all(t in fn for t in tokens[:2]))


def _match_cached_links(
    guid: str,
    br_entries: list[dict],
    ka_entries: list[dict],
    br_indexed: list[tuple[dict, str]] | None = None,
    ka_map: dict[str, dict] | None = None,
    known_fn_guids: dict[str, set[str]] | None = None,
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    gn = _norm(guid)
    if not gn:
        return out
    if ka_map is not None:
        ke = ka_map.get(gn)
        if ke:
            out.append({
                "label": f"KK Archive：{ke.get('name') or guid}",
                "url": ke["detail_url"],
                "kind": "kkarchive",
            })
    else:
        for e in ka_entries:
            if e.get("guid") and _norm(e["guid"]) == gn and e.get("detail_url"):
                out.append({
                    "label": f"KK Archive：{e.get('name') or guid}",
                    "url": e["detail_url"],
                    "kind": "kkarchive",
                })
                break
    indexed = br_indexed if br_indexed is not None else [(e, _norm(e.get("filename") or "")) for e in br_entries if e.get("filename")]
    for e in _find_br_candidates(guid, indexed, known_fn_guids=known_fn_guids):
        out.append({
            "label": f"BetterRepack 直链：{e.get('filename')}",
            "url": e["url"],
            "kind": "direct",
        })
        if len(out) >= 3:
            break
    return out


def scan_missing(
    cfg: dict[str, Any],
    db: IndexDB,
    card_types: list[str] | None = None,
    only_verified: bool = False,
    q: str = "",
    manual_links_path: Path | None = None,
) -> dict[str, Any]:
    """纯离线扫描缺失 Mod，并拼接已核实链接 / 缓存直链 / 搜索兜底链接。"""
    res = db.query_missing_mods(card_types=card_types)
    manual_raw = load_manual_links(manual_links_path)
    manual_map = {k.lower(): v for k, v in manual_raw.items()}
    br_entries, ka_entries = _load_cached_sources()
    br_indexed, ka_map = _build_source_index(br_entries, ka_entries)
    br_guid_cache = _load_br_guid_cache()
    known_fn_guids = _build_known_filename_guids(ka_entries, db=db, br_guid_cache=br_guid_cache)

    rows: list[dict[str, Any]] = []
    ql = q.strip().lower()
    for item in res["missing"]:
        guid = item["guid"]
        if ql and ql not in guid.lower() and not any(ql in s.lower() for s in item["samples"]):
            continue

        links: list[dict[str, str]] = []
        seen_urls: set[str] = set()

        def _push(label: str, url: str, kind: str) -> None:
            if not url or url in seen_urls:
                return
            seen_urls.add(url)
            links.append({
                "label": label,
                "url": url,
                "kind": kind,
                "badge": platform_badge(label, url),
                "is_manual": kind == "manual",
            })

        for ml in manual_map.get(guid.lower(), []):
            _push(ml["label"], ml["url"], "manual")
        for cl in _match_cached_links(guid, br_entries, ka_entries, br_indexed=br_indexed, ka_map=ka_map, known_fn_guids=known_fn_guids):
            _push(cl["label"], cl["url"], cl["kind"])
        if not links:
            for sl in search_links(guid):
                _push(sl["label"], sl["url"], sl["kind"])

        has_verified = any(not is_search_url(l["url"]) for l in links)
        if only_verified and not has_verified:
            continue

        rows.append({
            "guid": guid,
            "cards": item["cards"],
            "samples": item["samples"],
            "status": item.get("status", "missing"),
            "local_paths": item.get("local_paths", []),
            "local_games": item.get("local_games", ""),
            "has_verified": has_verified,
            "can_auto_download": any(l["kind"] == "direct" for l in links),
            "links": links[:5],
        })

    return {
        "summary": res["summary"],
        "shown": len(rows),
        "cache_info": {"betterrepack": len(br_entries), "kkarchive": len(ka_entries)},
        "rows": rows,
    }


# -------------------- 按需联网抓取与下载 --------------------

def http_get(
    url: str,
    timeout: int = 20,
    max_bytes: int = 8 << 20,
    deadline: int = 0,
    on_progress: Callable[[int, int], None] | None = None,
) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    start = time.time()
    sock_to = max(4, min(timeout, 8))
    with urllib.request.urlopen(req, timeout=sock_to) as resp:
        total_hdr = resp.headers.get("Content-Length")
        total_int = int(total_hdr) if (total_hdr and total_hdr.isdigit()) else 0
        buf = bytearray()
        while True:
            if deadline and time.time() - start > deadline:
                raise ToolError("download_timeout", f"下载超时({deadline}s，总长 {total_hdr or '未知'})：{url}")
            try:
                chunk = resp.read(262144)
            except socket.timeout:
                continue
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ToolError("response_too_large", f"响应超过上限 {max_bytes} 字节：{url}")
            if on_progress:
                on_progress(len(buf), total_int)
    return bytes(buf)


def http_download_fast(
    url: str,
    timeout: int = 20,
    max_bytes: int = 209715200,
    deadline: int = 120,
    workers: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
) -> bytes:
    """支持 HTTP Range 多连接并发分片下载，单流限速源可提速数倍；不支持时自动回退单流。"""
    start = time.time()
    total_len = 0
    accept_ranges = False
    try:
        head_req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA, "Accept": "*/*"})
        with urllib.request.urlopen(head_req, timeout=min(timeout, 10)) as hresp:
            cl = hresp.headers.get("Content-Length")
            if cl and cl.isdigit():
                total_len = int(cl)
            ar = (hresp.headers.get("Accept-Ranges") or "").lower()
            accept_ranges = "bytes" in ar
    except Exception:
        pass

    if total_len > max_bytes:
        raise ToolError("response_too_large", f"响应超过上限 {max_bytes} 字节：{url}")

    if accept_ranges and workers > 1 and total_len >= 512 * 1024:
        chunk_count = min(workers, max(2, total_len // (256 * 1024)))
        part_size = (total_len + chunk_count - 1) // chunk_count
        ranges = [
            (i, i * part_size, min(total_len - 1, (i + 1) * part_size - 1))
            for i in range(chunk_count)
            if i * part_size < total_len
        ]
        parts: list[bytes | None] = [None] * len(ranges)
        lock = threading.Lock()
        done_bytes = 0

        def _fetch_part(item: tuple[int, int, int]) -> None:
            nonlocal done_bytes
            idx_p, r_start, r_end = item
            expected = r_end - r_start + 1
            last_exc: Exception | None = None
            for attempt in range(3):
                if deadline and time.time() - start > deadline:
                    raise ToolError("download_timeout", f"下载超时({deadline}s，已完成 {done_bytes}/{total_len})")
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": UA, "Accept": "*/*", "Range": f"bytes={r_start}-{r_end}"},
                )
                sock_to = max(5, min(timeout, 10))
                chunk_got = 0
                try:
                    with urllib.request.urlopen(req, timeout=sock_to) as resp:
                        if getattr(resp, "status", 200) != 206:
                            raise RuntimeError(f"http_{getattr(resp, 'status', 0)}")
                        buf = bytearray()
                        while len(buf) < expected:
                            if deadline and time.time() - start > deadline:
                                raise ToolError("download_timeout", f"下载超时({deadline}s，已完成 {done_bytes}/{total_len})")
                            blk = resp.read(min(131072, expected - len(buf)))
                            if not blk:
                                break
                            buf.extend(blk)
                            chunk_got += len(blk)
                            with lock:
                                done_bytes += len(blk)
                                if on_progress:
                                    on_progress(done_bytes, total_len)
                        if len(buf) != expected:
                            raise RuntimeError(f"分片大小不一致 {len(buf)}/{expected}")
                        parts[idx_p] = bytes(buf)
                        return
                except ToolError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    if chunk_got:
                        with lock:
                            done_bytes = max(0, done_bytes - chunk_got)
                    if attempt < 2:
                        time.sleep(0.4 * (attempt + 1))
                        continue
            raise last_exc or RuntimeError("分片下载失败")

        try:
            with ThreadPoolExecutor(max_workers=len(ranges)) as ex:
                futs = [ex.submit(_fetch_part, r) for r in ranges]
                for f in futs:
                    f.result()
            assembled = b"".join(p for p in parts if p is not None)
            if len(assembled) == total_len:
                return assembled
        except ToolError:
            raise
        except Exception:
            pass

    rem_deadline = max(5, int(deadline - (time.time() - start))) if deadline else 0
    return http_get(url, timeout=timeout, max_bytes=max_bytes, deadline=rem_deadline, on_progress=on_progress)


def refresh_online_sources(cfg: dict[str, Any], progress_cb: ProgressCB | None = None) -> dict[str, Any]:
    """按需联网刷新 BetterRepack Apaxy 与 KK Archive 索引缓存。"""
    cdir = _cache_dir()
    br_count, ka_count = 0, 0
    errors: list[str] = []

    for spec in cfg.get("sources", []):
        if not spec.get("enabled", True):
            continue
        stype = spec.get("type")
        timeout = int(spec.get("timeout", 20))
        if stype == "apaxy":
            base = spec["base_url"].rstrip("/") + "/"
            max_depth = int(spec.get("max_depth", 3))
            max_pages = int(spec.get("max_index_pages", 90))
            seen, queue, entries = set(), [(base, 0)], []
            seen_entry_urls: set[str] = set()
            pages = 0
            while queue and pages < max_pages:
                url, depth = queue.pop(0)
                if url in seen:
                    continue
                seen.add(url)
                pages += 1
                if progress_cb:
                    progress_cb(pages, max_pages, f"抓取 BetterRepack 索引第 {pages}/{max_pages} 页")
                try:
                    html = http_get(url, timeout=timeout, deadline=30).decode("utf-8", "replace")
                except Exception as e:
                    errors.append(f"BetterRepack {url}: {e}")
                    continue
                for href in HREF_RE.findall(html):
                    if href.startswith(("?", "../")) or "theme/" in href:
                        continue
                    full = urllib.parse.urljoin(url, href)
                    if not full.startswith(base):
                        continue
                    if href.endswith("/") and depth < max_depth:
                        queue.append((full, depth + 1))
                    elif ZIPMOD_RE.search(urllib.parse.unquote(href)):
                        if full not in seen_entry_urls:
                            seen_entry_urls.add(full)
                            entries.append({
                                "url": full,
                                "filename": urllib.parse.unquote(Path(urllib.parse.urlparse(full).path).name),
                            })
            (cdir / "source_betterrepack.json").write_text(
                json.dumps({"ts": time.time(), "entries": entries}, ensure_ascii=False),
                encoding="utf-8",
            )
            br_count = len(entries)

        elif stype == "kkarchive":
            base = spec.get("index_url", "https://koikatsucards.com/zh-CN/mod_library").rstrip("/")
            try:
                first = http_get(base, timeout=timeout, deadline=30).decode("utf-8", "replace")
                m = TOTAL_RE.search(first)
                pages = int(m.group(1)) if m else 1
                max_p = int(spec.get("max_pages", 0))
                limit = pages if not max_p else min(pages, max_p)

                def _parse_page(html: str) -> list[dict[str, str]]:
                    out = []
                    for href, inner in ART_RE.findall(html):
                        f = {}
                        for k, v in FIELD_RE.findall(inner):
                            f[k.strip()] = re.sub(r"<[^>]+>", "", v).strip()
                        if f.get("Guid") or f.get("名称"):
                            out.append({
                                "guid": f.get("Guid") or "",
                                "name": f.get("名称") or "",
                                "version": f.get("版本") or "",
                                "author": f.get("作者") or "",
                                "filename": f.get("文件名") or "",
                                "detail_url": urllib.parse.urljoin(base, href),
                            })
                    return out

                entries = _parse_page(first)
                if limit > 1:
                    workers = int(spec.get("workers", 5))
                    done_p = 1

                    def _fetch_p(n: int) -> list[dict[str, str]]:
                        try:
                            return _parse_page(http_get(f"{base}?page={n}", timeout=timeout, deadline=25).decode("utf-8", "replace"))
                        except Exception:
                            return []

                    with ThreadPoolExecutor(max_workers=workers) as ex:
                        for chunk in ex.map(_fetch_p, range(2, limit + 1)):
                            entries.extend(chunk)
                            done_p += 1
                            if progress_cb and (done_p % 10 == 0 or done_p == limit):
                                progress_cb(done_p, limit, f"抓取 KK Archive {done_p}/{limit} 页")

                (cdir / "source_kkarchive.json").write_text(
                    json.dumps({"ts": time.time(), "entries": entries}, ensure_ascii=False),
                    encoding="utf-8",
                )
                ka_count = len(entries)
            except Exception as e:
                errors.append(f"KK Archive: {e}")

    return {"betterrepack": br_count, "kkarchive": ka_count, "errors": errors}


def download_missing(
    guids: list[str],
    cfg: dict[str, Any],
    db: IndexDB,
    progress_cb: ProgressCB | None = None,
) -> dict[str, Any]:
    """尝试从 BetterRepack 直链下载选中 GUID，严格校验 manifest.guid 后按作者入库。"""
    br_entries, ka_entries = _load_cached_sources()
    if not br_entries:
        raise ToolError("no_source_cache", "尚未联网抓取源站索引，请先点击「联网刷新源站」")

    dl_cfg = cfg["download"]
    timeout = int(dl_cfg.get("timeout", 20))
    deadline = int(dl_cfg.get("deadline", 120))
    max_bytes = int(dl_cfg.get("max_bytes", 209715200))
    workers = max(2, min(8, int(dl_cfg.get("workers", 6))))
    target_root = Path(cfg["paths"]["mods_import_target"])
    existing_map, _ = db.list_existing_authors(target_root)

    downloaded, failed = [], []
    total = len(guids)
    br_indexed, _ = _build_source_index(br_entries, [])
    br_guid_cache = _load_br_guid_cache()
    known_fn_guids = _build_known_filename_guids(ka_entries, db=db, br_guid_cache=br_guid_cache)
    cache_dirty = False
    url_cache: dict[str, Path] = {}

    with tempfile.TemporaryDirectory(prefix="kks_desk_dl_", dir=str(temp_root())) as td:
        staging_dir = Path(td)
        try:
            for idx, guid in enumerate(guids, 1):
                try:
                    if progress_cb:
                        progress_cb(
                            (idx - 1) * 100,
                            max(total * 100, 100),
                            f"下载 {idx}/{total}（成功 {len(downloaded)} / 失败 {len(failed)}）：{guid}",
                        )
                    gn = _norm(guid)
                    cands = _find_br_candidates(guid, br_indexed, known_fn_guids=known_fn_guids)
                    if not cands:
                        failed.append({"guid": guid, "error": "BetterRepack 中无匹配候选文件（已排除已知 GUID 不符项）", "url": ""})
                        continue

                    ok = False
                    last_err = ""
                    last_url = cands[0].get("url", "")
                    for cand in cands[:3]:
                        cand_url = cand["url"]
                        last_url = cand_url
                        try:
                            cached_file = url_cache.get(cand_url)
                            if cached_file and cached_file.is_file():
                                tmp_file = cached_file
                            else:
                                last_ui_ts = 0.0
                                dl_t0 = time.time()

                                def _on_dl_prog(got: int, tot: int) -> None:
                                    nonlocal last_ui_ts
                                    now = time.time()
                                    if now - last_ui_ts < 0.35 and (not tot or got < tot):
                                        return
                                    last_ui_ts = now
                                    mb_got = got / (1024 * 1024)
                                    spd = (got / 1024) / max(now - dl_t0, 0.1)
                                    if tot > 0:
                                        mb_tot = tot / (1024 * 1024)
                                        frac = (idx - 1) + min(0.95, got / tot)
                                        if progress_cb:
                                            progress_cb(
                                                int(frac * 100),
                                                max(total * 100, 100),
                                                f"下载 {idx}/{total} ({mb_got:.1f}/{mb_tot:.1f} MB, {spd:.0f} KB/s · 成功 {len(downloaded)}/失败 {len(failed)})：{guid}",
                                            )
                                    elif progress_cb:
                                        progress_cb(
                                            (idx - 1) * 100,
                                            max(total * 100, 100),
                                            f"下载 {idx}/{total} ({mb_got:.1f} MB, {spd:.0f} KB/s)：{guid}",
                                        )

                                data = http_download_fast(
                                    cand_url,
                                    timeout=timeout,
                                    max_bytes=max_bytes,
                                    deadline=deadline,
                                    workers=workers,
                                    on_progress=_on_dl_prog,
                                )
                                tmp_file = staging_dir / f"dl_{len(url_cache)}_{Path(cand['filename']).name}"
                                tmp_file.write_bytes(data)
                                url_cache[cand_url] = tmp_file

                            mf = read_zipmod_manifest(tmp_file, verify_zip=True)
                            actual_guid = (mf.get("guid") or "").strip()
                            mig_guids = mf.get("migration_guids") or []
                            fn_low = (cand.get("filename") or "").strip().lower()
                            if fn_low:
                                br_guid_cache[fn_low] = {
                                    "guid": actual_guid,
                                    "migration_guids": mig_guids,
                                }
                                cache_dirty = True
                                gset = known_fn_guids.setdefault(fn_low, set())
                                if _norm(actual_guid):
                                    gset.add(_norm(actual_guid))
                                for mg in mig_guids:
                                    if _norm(mg):
                                        gset.add(_norm(mg))

                            is_exact = _norm(actual_guid) == gn
                            is_migrated = (not is_exact) and any(_norm(mg) == gn for mg in mig_guids)
                            if not (is_exact or is_migrated):
                                last_err = f"GUID 不匹配（期望 {guid}，实得 {actual_guid or '空'}）"
                                continue
                            zinfo = inspect_zipmod(tmp_file, cfg, existing_map=existing_map)
                            dst = safe_target(target_root / zinfo["folder_name"], Path(cand["filename"]).name)
                            safe_copy(tmp_file, dst, verify_size=True)
                            db.upsert_mod(dst, cfg)
                            downloaded.append({
                                "guid": guid,
                                "folder": zinfo["folder_name"],
                                "destination": str(dst),
                                "matched_via": "migration" if is_migrated else "guid",
                                "actual_guid": actual_guid,
                            })
                            ok = True
                            break
                        except Exception as e:
                            last_err = str(e)
                            continue
                    if not ok:
                        failed.append({"guid": guid, "error": last_err or "下载失败", "url": last_url})
                except Exception as outer_e:
                    failed.append({"guid": guid, "error": str(outer_e), "url": ""})
        finally:
            if cache_dirty:
                try:
                    _save_br_guid_cache(br_guid_cache)
                except Exception:
                    pass

    diagnostics.log_event(
        "missing",
        logging.WARNING if failed else logging.INFO,
        f"缺失 Mod 下载完成：成功 {len(downloaded)}，失败 {len(failed)}",
        extra={"requested": len(guids), "downloaded": len(downloaded), "failed": len(failed)},
    )
    return {"downloaded": downloaded, "failed": failed}
