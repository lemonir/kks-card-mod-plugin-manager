"""作者跨文字/日语假名↔罗马音等价匹配与同包作者聚类（纯 Python 零外部依赖）。"""
from __future__ import annotations

import difflib
import re
import unicodedata
from collections import Counter

_IGNORED_SYSTEM_DIRS = {"_未分类", "未分类", "_autosave"}

_KANA_2CHAR: dict[str, str] = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho", "しぇ": "she",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho", "ちぇ": "che",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo", "じぇ": "je",
    "ぢゃ": "ja", "ぢゅ": "ju", "ぢょ": "jo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    "ふぁ": "fa", "ふぃ": "fi", "ふぇ": "fe", "ふぉ": "fo", "ふゅ": "fyu",
    "てぃ": "ti", "てゅ": "tyu", "でぃ": "di", "でゅ": "dyu",
    "とぅ": "tu", "どぅ": "du",
    "うぃ": "wi", "うぇ": "we", "うぉ": "wo",
    "つぁ": "tsa", "つぃ": "tsi", "つぇ": "tse", "つぉ": "tso",
    "ゔぁ": "va", "ゔぃ": "vi", "ゔぇ": "ve", "ゔぉ": "vo", "ゔゅ": "vyu",
    "くぁ": "kwa", "くぃ": "kwi", "くぇ": "kwe", "くぉ": "kwo",
    "ぐぁ": "gwa",
}

_KANA_1CHAR: dict[str, str] = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "wi", "ゑ": "we", "を": "wo", "ん": "n",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ゔ": "vu",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゎ": "wa",
    "っ": "",
}


def has_kana(s: str) -> bool:
    """检查是否包含日语平假名/片假名/半角片假名。"""
    for ch in s or "":
        o = ord(ch)
        if (0x3040 <= o <= 0x309F) or (0x30A0 <= o <= 0x30FF) or (0xFF66 <= o <= 0xFF9F):
            return True
    return False


def has_latin(s: str) -> bool:
    """检查 NFKC 归一化后是否包含 ASCII 英文字母。"""
    norm = unicodedata.normalize("NFKC", s or "")
    return any("a" <= ch.lower() <= "z" for ch in norm)


def _to_hiragana(text: str) -> str:
    norm = unicodedata.normalize("NFKC", text or "")
    out: list[str] = []
    for ch in norm:
        o = ord(ch)
        if 0x30A1 <= o <= 0x30F6:
            out.append(chr(o - 0x60))
        elif ch == "ヵ":
            out.append("か")
        elif ch == "ヶ":
            out.append("け")
        else:
            out.append(ch)
    return "".join(out)


def kana_to_romaji(text: str) -> str:
    """将日语平/片假名（含半角）转为罗马音，非假名字符原样保留。"""
    hira = _to_hiragana(text)
    out: list[str] = []
    i = 0
    n = len(hira)
    while i < n:
        ch = hira[i]
        if ch == "っ":
            # 促音：若下一音节以辅音（非 n）开头，双写该辅音
            nxt = ""
            if i + 2 <= n and hira[i + 1 : i + 3] in _KANA_2CHAR:
                nxt = _KANA_2CHAR[hira[i + 1 : i + 3]]
            elif i + 1 < n and hira[i + 1] in _KANA_1CHAR:
                nxt = _KANA_1CHAR[hira[i + 1]]
            if nxt and nxt[0] not in "aeioun":
                out.append(nxt[0])
            i += 1
            continue
        if ch == "ー":
            # 长音符：延续前一个输出的元音
            for prev in reversed(out):
                if prev and prev[-1] in "aeiou":
                    out.append(prev[-1])
                    break
            i += 1
            continue
        if i + 2 <= n and hira[i : i + 2] in _KANA_2CHAR:
            out.append(_KANA_2CHAR[hira[i : i + 2]])
            i += 2
            continue
        if ch in _KANA_1CHAR:
            out.append(_KANA_1CHAR[ch])
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def normalize_romaji(s: str) -> str:
    """将作者名转为统一语音规范化罗马音（消除 Hepburn/Kunrei 与常见拼写差异）。"""
    rom = kana_to_romaji(s).lower()
    rom = re.sub(r"[^a-z0-9]", "", rom)
    if not rom:
        return ""
    rom = rom.replace("cch", "ch").replace("tch", "ch")
    rom = re.sub(r"(?<!s)si", "shi", rom)
    rom = rom.replace("ti", "chi").replace("tu", "tsu").replace("hu", "fu")
    rom = rom.replace("zi", "ji").replace("di", "ji").replace("du", "zu")
    rom = rom.replace("ph", "f").replace("l", "r").replace("v", "b").replace("q", "k")
    rom = re.sub(r"c(?!h)", "k", rom)
    rom = rom.replace("oh", "o").replace("ou", "o").replace("oo", "o")
    rom = rom.replace("uu", "u").replace("ei", "e").replace("ee", "e")
    rom = rom.replace("aa", "a").replace("ii", "i")
    rom = re.sub(r"([a-z])\1+", r"\1", rom)
    return rom


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            ins = cur[j - 1] + 1
            dele = prev[j] + 1
            sub = prev[j - 1] + (0 if ca == cb else 1)
            cur.append(min(ins, dele, sub))
        prev = cur
    return prev[-1]


def _extract_name_parts(name: str) -> tuple[list[str], list[str]]:
    """拆出双语作者名中的拉丁词元与假名/CJK 词元。"""
    norm = unicodedata.normalize("NFKC", name or "").strip()
    latin_parts = re.findall(r"[A-Za-z][A-Za-z0-9_-]*", norm)
    non_latin_parts = re.findall(r"[\u3040-\u30ff\u4e00-\u9fff\u3400-\u4dbf]+", norm)
    return latin_parts, non_latin_parts


def _cross_script_romaji_match(a: str, b: str, ra: str, rb: str) -> bool:
    """仅在一侧含假名且另一侧含拉丁字母时执行的受控语音相似度匹配。"""
    if not ((has_kana(a) and has_latin(b)) or (has_kana(b) and has_latin(a))):
        return False
    if not ra or not rb:
        return False
    if min(len(ra), len(rb)) < 4 or ra[0] != rb[0]:
        return False
    if ra == rb:
        return True
    # 末尾弱元音弹性（如 makise vs makisu, arise vs arisu）
    sa = ra[:-1] if ra[-1] in "aeiou" else ra
    sb = rb[:-1] if rb[-1] in "aeiou" else rb
    if sa == sb and min(len(sa), len(sb)) >= 4:
        return True
    if min(len(ra), len(rb)) >= 5:
        if _levenshtein(ra, rb) <= 1:
            return True
        if difflib.SequenceMatcher(None, ra, rb).ratio() >= 0.84:
            return True
    return False


def _basic_norm(s: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip().casefold()


def authors_equivalent(a: str, b: str) -> bool:
    """判断两个作者名是否等价（支持日语假名↔罗马音、大小写及双语分段名）。"""
    na = _basic_norm(a)
    nb = _basic_norm(b)
    if not na or not nb:
        return False
    if na == nb:
        return True

    ra = normalize_romaji(a)
    rb = normalize_romaji(b)
    if ra and rb and min(len(ra), len(rb)) >= 3 and ra == rb:
        return True
    if _cross_script_romaji_match(a, b, ra, rb):
        return True

    # 双语混合名（如 Sirius（シリウス）、earthship 地球船、Hitori波奇）按独立词元核对
    lat_a, non_a = _extract_name_parts(a)
    lat_b, non_b = _extract_name_parts(b)

    if len(lat_a) + len(non_a) >= 2:
        for tok in lat_a:
            if len(tok) >= 4 and (tok.casefold() == nb or (has_kana(b) and _cross_script_romaji_match(b, tok, rb, normalize_romaji(tok)))):
                return True
        for tok in non_a:
            if len(tok) >= 2 and (_basic_norm(tok) == nb or (has_kana(tok) and _cross_script_romaji_match(tok, b, normalize_romaji(tok), rb))):
                return True

    if len(lat_b) + len(non_b) >= 2:
        for tok in lat_b:
            if len(tok) >= 4 and (tok.casefold() == na or (has_kana(a) and _cross_script_romaji_match(a, tok, ra, normalize_romaji(tok)))):
                return True
        for tok in non_b:
            if len(tok) >= 2 and (_basic_norm(tok) == na or (has_kana(tok) and _cross_script_romaji_match(tok, a, normalize_romaji(tok), ra))):
                return True

    return False


def match_existing_author(
    author: str,
    existing_map: dict[str, str] | None,
) -> tuple[str | None, bool]:
    """匹配目标库已有作者目录 → (目录名, 是否跨语言/别名对齐)。"""
    raw = str(author or "").strip()
    if not raw or not existing_map:
        return None, False

    cf = raw.casefold()
    if cf in existing_map:
        return existing_map[cf], False

    nfkc_cf = unicodedata.normalize("NFKC", raw).strip().casefold()
    if nfkc_cf in existing_map:
        return existing_map[nfkc_cf], False

    candidates = [d for d in existing_map.values() if d and d not in _IGNORED_SYSTEM_DIRS]
    if not candidates:
        return None, False

    # 1. 精确罗马音相等（如 Makisu -> マキス, Kirikumori -> きりくもり）
    r_author = normalize_romaji(raw)
    if len(r_author) >= 3:
        exact_romaji = [d for d in candidates if normalize_romaji(d) == r_author]
        if len(exact_romaji) == 1:
            hit = exact_romaji[0]
            return hit, (hit.casefold() != cf)

    # 2. 跨文字或双语词元等价（如 Makise -> マキス, Hitori -> Hitori波奇）
    equiv_hits = [d for d in candidates if authors_equivalent(raw, d)]
    if len(equiv_hits) == 1:
        hit = equiv_hits[0]
        return hit, (hit.casefold() != cf)

    if len(equiv_hits) > 1 and r_author:
        scored: list[tuple[float, str]] = []
        for d in equiv_hits:
            rd = normalize_romaji(d)
            same_head = 1.0 if (rd and rd[0] == r_author[0]) else 0.0
            ratio = difflib.SequenceMatcher(None, r_author, rd).ratio() if rd else 0.0
            scored.append((same_head + ratio, d))
        scored.sort(key=lambda x: x[0], reverse=True)
        if scored[0][0] - scored[1][0] >= 0.08:
            hit = scored[0][1]
            return hit, (hit.casefold() != cf)

    return None, False


def cluster_authors(authors: list[str]) -> list[list[str]]:
    """用等价关系对作者列表做并查集聚类，返回按出现频次降序排列的簇。"""
    cleaned = [str(a).strip() for a in authors if str(a).strip()]
    if not cleaned:
        return []

    counts = Counter(cleaned)
    unique = list(counts.keys())
    n = len(unique)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(x: int, y: int) -> None:
        rx, ry = find(x), find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(n):
        for j in range(i + 1, n):
            if authors_equivalent(unique[i], unique[j]):
                union(i, j)

    groups: dict[int, list[str]] = {}
    for i, name in enumerate(unique):
        groups.setdefault(find(i), []).append(name)

    clusters = []
    for members in groups.values():
        members_sorted = sorted(members, key=lambda m: (-counts[m], len(m)))
        total_freq = sum(counts[m] for m in members_sorted)
        clusters.append((total_freq, members_sorted))

    clusters.sort(key=lambda x: (-x[0], -len(x[1]), x[1][0]))
    return [m for _freq, m in clusters]
