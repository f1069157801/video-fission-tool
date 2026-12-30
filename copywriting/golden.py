"""金句挖掘：从文案库里找出反复出现的短语。

思路：把每条文案按标点切句，对每句滑窗取 5~24 字的片段，
统计「出现在多少条不同文案里」。跨文案复现的才算金句，
同一条文案里重复念三遍不算。

用法：
    界面点「开始扫描」→ refresh(db) → 写入 golden_phrases
    创作时勾选「附带金句」→ build_block(db, n) 注入 Prompt
"""

import json
import re
from collections import defaultdict
from datetime import datetime

SENT_SPLIT = re.compile(r"[。！？；!?;\n\r，,、]+")
KEEP = re.compile(r"[\u4e00-\u9fa5A-Za-z0-9]")

# 常见虚词：金句不能以这些开头或结尾，否则挖出来一堆"的"和"了"
STOP_CHARS = set(
    "的了是在和就都而及与也很你我他她它这那有个们中为了上下到说要会着没看好看吧呢啊哦"
    "的地得着过把被让给从对向于之乎者也矣焉哉"
)


def _norm(text: str) -> str:
    """只保留中英文和数字，去掉标点空格 emoji。"""
    return "".join(KEEP.findall(text or ""))


def split_sentences(text: str) -> list:
    parts = SENT_SPLIT.split(text or "")
    out = []
    for p in parts:
        s = _norm(p)
        if len(s) >= 4:
            out.append(s)
    return out


def extract_candidates(text: str, min_len=5, max_len=24) -> list:
    """对一段文本滑窗取出所有候选片段（已去重）。"""
    seen = set()
    for sent in split_sentences(text):
        n = len(sent)
        if n < min_len:
            continue
        upper = min(n, max_len)
        for size in range(min_len, upper + 1):
            for i in range(0, n - size + 1):
                frag = sent[i:i + size]
                if frag[0] in STOP_CHARS or frag[-1] in STOP_CHARS:
                    continue
                # 纯虚词/单字重复跳过
                if all(c in STOP_CHARS for c in frag):
                    continue
                if len(set(frag)) <= 2:
                    continue
                seen.add(frag)
    return list(seen)


def mine(db, *, min_copy=2, min_len=5, max_len=24, limit=300) -> list:
    """扫描全文案库，返回金句候选。

    返回 [{"phrase", "copy_count", "total_hits", "copy_ids"}]
    按 出现文案数 → 总次数 → 长度 降序。
    """
    rows = db.list_copies(limit=100000)[0]

    counter = defaultdict(int)      # phrase -> 总出现次数
    copies = defaultdict(set)       # phrase -> 出现在哪些文案
    lengths = {}

    for row in rows:
        cid = row.get("id")
        text = row.get("content") or ""
        if not text:
            continue
        for frag in extract_candidates(text, min_len, max_len):
            counter[frag] += 1
            copies[frag].add(cid)
            lengths[frag] = len(frag)

    # 只保留跨文案复现的
    items = []
    for phrase, cids in copies.items():
        if len(cids) < min_copy:
            continue
        items.append({
            "phrase": phrase,
            "copy_count": len(cids),
            "total_hits": counter[phrase],
            "length": lengths[phrase],
            "copy_ids": sorted(cids),
        })

    items.sort(key=lambda x: (-x["copy_count"], -x["total_hits"], -x["length"]))

    # 去重：若短句是已选长句的子串且覆盖的文案数相同，丢掉短句
    kept = []
    for it in items:
        covered = False
        for k in kept:
            if it["phrase"] in k["phrase"] and it["copy_count"] <= k["copy_count"]:
                covered = True
                break
        if not covered:
            kept.append(it)
        if len(kept) >= limit:
            break

    return kept


IGNORED_KEY = "golden.ignored"


def load_ignored(db) -> list:
    """被用户删掉、不希望再被挖出来的金句。"""
    if db is None:
        return []
    try:
        raw = db.get_setting(IGNORED_KEY, "")
        obj = json.loads(raw) if raw else []
        return [str(x) for x in obj] if isinstance(obj, list) else []
    except Exception:
        return []


def add_ignored(db, phrase: str) -> None:
    """删除金句时调用：既从表里删掉，也记进忽略列表，扫描不再挖出来。"""
    if db is None or not phrase:
        return
    items = [x for x in load_ignored(db) if x != phrase]
    items.insert(0, phrase)
    try:
        db.set_setting(IGNORED_KEY, json.dumps(items[:500], ensure_ascii=False))
    except Exception:
        pass


def clear_ignored(db) -> None:
    if db is None:
        return
    try:
        db.set_setting(IGNORED_KEY, "[]")
    except Exception:
        pass


def refresh(db, *, min_copy=2, min_len=5, max_len=24, limit=300,
            keep_manual=True) -> dict:
    """重新扫描并覆盖写入金句表。

    有两点必须保住，否则用户的心血会被一次扫描冲掉：
      1. 停用状态 —— 之前停用的金句，重新扫描后仍然停用
      2. 删除决定 —— 删掉的进了忽略列表，不会再被挖出来
    手动添加的金句（source_type='manual'）默认保留。
    """
    # 扫描前先记住现有状态
    old_enabled = {}
    try:
        for r in db.list_golden():
            old_enabled[r.get("phrase", "")] = int(r.get("enabled", 1) or 0)
    except Exception:
        pass

    ignored = set(load_ignored(db))

    items = mine(db, min_copy=min_copy, min_len=min_len,
                 max_len=max_len, limit=limit)
    items = [it for it in items if it["phrase"] not in ignored]

    if keep_manual:
        for m in db.list_golden(source_type="manual"):
            if m.get("phrase") in ignored:
                continue
            items.append({
                "phrase": m["phrase"],
                "copy_count": m.get("copy_count", 0),
                "total_hits": m.get("total_hits", 0),
                "copy_ids": [],
                "source_type": "manual",
                "enabled": m.get("enabled", 1),
            })

    db.clear_golden(source_type="auto")
    n = 0
    for it in items:
        if it.get("source_type") == "manual":
            continue
        db.add_golden({
            "phrase": it["phrase"],
            "copy_count": it["copy_count"],
            "total_hits": it["total_hits"],
            "copy_ids": it["copy_ids"],
            "source_type": "auto",
            # 沿用之前的启用/停用状态，只有新挖出来的才默认启用
            "enabled": old_enabled.get(it["phrase"], 1),
        })
        n += 1

    return {"scanned": len(db.list_copies(limit=100000)[0]), "golden": n}


def build_block(db, limit=8) -> str:
    """给 Prompt 用的金句块。"""
    rows = [r for r in db.list_golden() if r.get("enabled")]
    if not rows:
        return "（暂无金句，可到「金句库」页扫描生成）"

    rows = rows[:limit]
    lines = []
    for i, r in enumerate(rows, 1):
        lines.append(f"{i}. {r['phrase']}（在 {r.get('copy_count', 0)} 条文案里出现过）")
    return "\n".join(lines)


GOLDEN_RULE = """文案库里有些表达被反复使用、已经过验证，会在提示里作为「金句库」给出。
可以借用它们的说法和节奏，但不要原封不动整句照搬，要和本次的产品、卖点重新组合。
用不上的直接忽略，不要为了凑而硬塞。"""
