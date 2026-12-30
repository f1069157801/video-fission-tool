"""文案数据库 —— SQLite 全部读写集中在这里。

设计要点：
    1. check_same_thread=False + RLock：UI 线程与 AI 工作线程共用连接
    2. 所有 SQL 用参数绑定，字段名走白名单，杜绝注入
    3. 所有表名/列名硬编码，不接受外部传参

五张表：
    copies       核心文案
    prompts      Prompt 模板
    generations  生成历史
    settings     AI 配置（替代 config.json，避免被 on_close 整块覆盖）
    products     产品资料（长期不变的产品事实：包装形态 / 规格 / 配料 / 卖点 / 禁止写法）
"""

import hashlib
import json
import os
import re
import sqlite3
import threading
from datetime import datetime

DB_NAME = "copywriting.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS copies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL,
    project         TEXT NOT NULL DEFAULT '通用',
    product         TEXT NOT NULL DEFAULT '',
    brand           TEXT NOT NULL DEFAULT '',
    industry        TEXT NOT NULL DEFAULT '',
    platform        TEXT NOT NULL DEFAULT '',
    copy_type       TEXT NOT NULL DEFAULT '',
    mechanism       TEXT NOT NULL DEFAULT '',
    style           TEXT NOT NULL DEFAULT '',
    hook            TEXT NOT NULL DEFAULT '',
    structure       TEXT NOT NULL DEFAULT '',
    selling_points  TEXT NOT NULL DEFAULT '',
    target_audience TEXT NOT NULL DEFAULT '',
    emotion_curve   TEXT NOT NULL DEFAULT '',
    cta             TEXT NOT NULL DEFAULT '',
    tags            TEXT NOT NULL DEFAULT '',
    source          TEXT NOT NULL DEFAULT '',
    author          TEXT NOT NULL DEFAULT '',
    rating          INTEGER NOT NULL DEFAULT 0,
    is_favorite     INTEGER NOT NULL DEFAULT 0,
    use_count       INTEGER NOT NULL DEFAULT 0,
    analyzed        INTEGER NOT NULL DEFAULT 0,
    content_hash    TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_copies_project   ON copies(project);
CREATE INDEX IF NOT EXISTS idx_copies_product   ON copies(product);
CREATE INDEX IF NOT EXISTS idx_copies_type      ON copies(copy_type);
CREATE INDEX IF NOT EXISTS idx_copies_mechanism ON copies(mechanism);
CREATE INDEX IF NOT EXISTS idx_copies_fav       ON copies(is_favorite);
CREATE INDEX IF NOT EXISTS idx_copies_created   ON copies(created_at DESC);
-- content_hash 的索引在 _migrate 里建：旧库先补列再建，这里建会因缺列失败

CREATE TABLE IF NOT EXISTS prompts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL,
    scene      TEXT NOT NULL DEFAULT 'generate',
    system     TEXT NOT NULL DEFAULT '',
    template   TEXT NOT NULL,
    variables  TEXT NOT NULL DEFAULT '[]',
    is_builtin INTEGER NOT NULL DEFAULT 0,
    enabled    INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_prompts_scene ON prompts(scene);

CREATE TABLE IF NOT EXISTS generations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    prompt_id    INTEGER,
    scene        TEXT NOT NULL DEFAULT 'generate',
    model        TEXT NOT NULL DEFAULT '',
    requirement  TEXT NOT NULL DEFAULT '',
    filters_json TEXT NOT NULL DEFAULT '',
    ref_ids      TEXT NOT NULL DEFAULT '[]',
    result       TEXT NOT NULL DEFAULT '',
    tokens_in    INTEGER NOT NULL DEFAULT 0,
    tokens_out   INTEGER NOT NULL DEFAULT 0,
    elapsed_ms   INTEGER NOT NULL DEFAULT 0,
    ok           INTEGER NOT NULL DEFAULT 1,
    error        TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_gen_created ON generations(created_at DESC);

CREATE TABLE IF NOT EXISTS golden_phrases (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    phrase      TEXT NOT NULL UNIQUE,
    copy_count  INTEGER NOT NULL DEFAULT 0,
    total_hits  INTEGER NOT NULL DEFAULT 0,
    copy_ids    TEXT NOT NULL DEFAULT '[]',
    source_type TEXT NOT NULL DEFAULT 'auto',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_golden_count ON golden_phrases(copy_count DESC);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT NOT NULL UNIQUE,
    aliases         TEXT NOT NULL DEFAULT '',
    brand           TEXT NOT NULL DEFAULT '',
    pack_form       TEXT NOT NULL DEFAULT '',
    spec            TEXT NOT NULL DEFAULT '',
    ingredients     TEXT NOT NULL DEFAULT '',
    selling_points  TEXT NOT NULL DEFAULT '',
    audience        TEXT NOT NULL DEFAULT '',
    last_deal       TEXT NOT NULL DEFAULT '',
    forbid          TEXT NOT NULL DEFAULT '',
    enabled         INTEGER NOT NULL DEFAULT 1,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_products_name ON products(name);
"""

# 查重用的两步归一化：先做「精确比对」，再做「近似比对」。
#
# 精确（_norm_content_strict）：
#   去空白 + 全角转半角 + 去常见标点 + 形近字替换。
#   目的：原文 vs 改了若干错别字 vs 改了标点 vs 输入时多打了空格 —— 这些
#   都视为同一份文案，hash 应一致。
#
# 近似（_norm_content_fuzzy + _bigrams）：
#   在精确的基础上再压扁，进一步把结构差异吃掉，用 2-gram 集合的 Jaccard
#   衡量相似度。阈值 ≥0.85 时弹窗让用户决定是否真要再入一条。

# 中文/全角标点空白，统一折叠；不删 ASCII 字母数字
_STRIP_CHARS = " \t\r\n\u3000\u00A0" + "，。！？、；：。，！？；：、·…—""''\"\"`~()（）【】《》〈〉「」『』[]{}"
_TRANS_FULLWIDTH = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ"
    "．，！？；：（）",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz"
    ".,!?;:()"
)

# 形近字修正：OCR、手输会把无写成旡之类（项目归一化那套扩到正文）
_TYPO_MAKETRANS = str.maketrans({
    "旡": "无",
    "藉": "借",
})


def _strip_punct(s: str) -> str:
    """只保留中文/ASCII 字母数字，其余标点空白全删。"""
    return "".join(ch for ch in s if not _is_junk(ch))


def _is_junk(ch: str) -> bool:
    """判定一个字符是否属于「排版噪音」——空白 + 标点 + emoji。"""
    if ch in _STRIP_CHARS:
        return True
    # 各种 Unicode 标点类别
    import unicodedata
    cat = unicodedata.category(ch)
    if cat.startswith("P"):  # P* = punctuation
        return True
    if cat.startswith("S"):  # S* = symbol
        return True
    if cat in ("Cc", "Cf"):  # 控制符 / 格式符
        return True
    return False


def _norm_content_strict(text: str) -> str:
    """精确查重的归一化：去排版噪音 + 形近字。"""
    s = (text or "")
    if not s:
        return ""
    s = s.translate(_TRANS_FULLWIDTH)
    s = s.translate(_TYPO_MAKETRANS)
    s = _strip_punct(s)
    return s.lower()


def _bigrams(s: str) -> set:
    """字符级 2-gram 集合。空串/单字返回空集。"""
    if len(s) < 2:
        return set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _content_hash(text: str) -> str:
    return hashlib.sha1(_norm_content_strict(text).encode("utf-8")).hexdigest()


# 模糊相似度阈值：0.80 取经验值
#   - 同一爆款的两次复制粘贴（多/少空格、全/半角），Jaccard ≈ 1.0
#   - 改了少量错别字（3-6 字 / 100 字文本），Jaccard ≈ 0.80-0.95
#   - 同主题不同文案（每句都有差异），Jaccard ≈ 0.3-0.6
#   0.85 会漏掉「改 6 个字」的真实重复（实测 Jaccard 0.80），
#   且查重结果只进确认弹窗由用户定夺，误报成本低，故放宽到 0.80
FUZZY_THRESHOLD = 0.80
# 长度差异超过这个比例就视为「根本不是同一篇」，不再算相似度
LEN_RATIO_CUTOFF = 0.30


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _lensim(a: str, b: str) -> float:
    la, lb = max(1, len(a)), max(1, len(b))
    return min(la, lb) / max(la, lb)


def _hit(row, similarity: float, level: str) -> dict:
    """把一条 SQL row 整理成查重返回值，带预览。"""
    content = row["content"] if "content" in row.keys() else ""
    preview = (content[:40] + "…") if content and len(content) > 40 else (content or "")
    return {
        "id": row["id"],
        "title": row["title"],
        "project": row["project"],
        "similarity": round(similarity, 3),
        "level": level,
        "content_preview": preview,
    }


# ---------------- 项目名归一化 ----------------
# 目的：近似写法归并成同一个分类，避免「示例产品」和「示例产品礼盒」
# 「示例产品」及其异体字写法在筛选、参考挑选、金句统计里各算各的。
# 规则刻意保守，只归并两类明确的等价写法：
#   1) 形近/异体字（手输、OCR 常见）：旡→无
#   2) 包装形态后缀（同一产品线的不同包装）：礼盒/盒装/套装 等
# 注意不能剥「粉」这类字 —— 「五黑粉」本身就是产品名。
_PROJECT_CHAR_VARIANTS = str.maketrans({
    "旡": "无",  # 异体字归一（旡 → 无）
})

_PROJECT_BOX_SUFFIXES = (
    "礼盒装", "大套装", "家庭装", "体验装",  # 长后缀先试，避免「礼盒装」只剥掉「礼盒」剩个「装」
    "礼盒", "盒装", "套装", "正装",
)


def normalize_project(name: str) -> str:
    """项目名归一化：去首尾空白 → 修形近字 → 剥包装后缀。"""
    raw = (name or "").strip()
    if not raw:
        return raw
    s = raw.translate(_PROJECT_CHAR_VARIANTS)
    changed = True
    while changed and len(s) > 1:
        changed = False
        for suf in _PROJECT_BOX_SUFFIXES:
            if s.endswith(suf) and len(s) - len(suf) >= 1:
                s = s[: -len(suf)]
                changed = True
                break
    return s or raw


COPY_FIELDS = (
    "title", "content", "project", "product", "brand", "industry",
    "platform", "copy_type", "mechanism", "style", "hook", "structure",
    "selling_points", "target_audience", "emotion_curve", "cta", "tags",
    "source", "author", "rating", "is_favorite", "analyzed",
    "scope",
)

# 归属：这条文案是自家的、对标的，还是跨行业参考来的
SCOPE_VALUES = ("自家", "对标品牌", "跨行业参考", "其他")

# 爆款标签复用 rating 字段（见 ui.HOT_LEVELS：0=普通 1=小爆 2=大爆），
# 这里不再单开 performance 列，避免两套标签并存导致数据打架。

ORDER_MAP = {
    "created_desc": "created_at DESC, id DESC",
    "created_asc": "created_at ASC, id ASC",
    "rating_desc": "rating DESC, created_at DESC",
    "use_desc": "use_count DESC, created_at DESC",
    "updated_desc": "updated_at DESC, id DESC",
}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _row_to_dict(row) -> dict:
    return dict(row) if row is not None else None


class CopyDB:
    """文案数据库。所有方法线程安全。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.RLock()
        # 数据版本号：每次写库 +1。界面用它判断"缓存的列表是否已过期"，
        # 比让每个调用点记得手动刷新可靠（见过漏调导致新入库的文案不显示）。
        self.version = 0

        folder = os.path.dirname(os.path.abspath(db_path))
        if folder:
            os.makedirs(folder, exist_ok=True)

        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=15)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
        except Exception:
            pass
        self._init_schema()

    # ---------------- 基础设施 ----------------

    def _init_schema(self):
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
            self._migrate()

    def _migrate(self):
        """基于 PRAGMA user_version 的增量迁移，避免每次启动全表重算哈希。"""
        cur_ver = int(self._conn.execute("PRAGMA user_version").fetchone()[0] or 0)
        if cur_ver >= 2:
            return

        with self._conn:
            cols = {
                r["name"] for r in
                self._conn.execute("PRAGMA table_info(copies)").fetchall()
            }

            if "scope" not in cols:
                self._conn.execute(
                    "ALTER TABLE copies ADD COLUMN scope TEXT NOT NULL DEFAULT '自家'")
                self._conn.execute(
                    "UPDATE copies SET scope='自家' WHERE scope IS NULL OR scope=''")
                cols.add("scope")

            if "content_hash" not in cols:
                self._conn.execute(
                    "ALTER TABLE copies ADD COLUMN content_hash TEXT NOT NULL DEFAULT ''")
                for r in self._conn.execute("SELECT id, content FROM copies").fetchall():
                    self._conn.execute(
                        "UPDATE copies SET content_hash=? WHERE id=?",
                        (_content_hash(r["content"]), r["id"]))
            else:
                for r in self._conn.execute(
                        "SELECT id, content, content_hash FROM copies").fetchall():
                    new_h = _content_hash(r["content"])
                    if new_h != (r["content_hash"] or ""):
                        self._conn.execute(
                            "UPDATE copies SET content_hash=? WHERE id=?",
                            (new_h, r["id"]))

            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_copies_hash ON copies(content_hash)")

            try:
                for r in self._conn.execute(
                        "SELECT DISTINCT project FROM copies "
                        "WHERE project IS NOT NULL AND project <> ''").fetchall():
                    p = r["project"]
                    n = normalize_project(p)
                    if n != p:
                        self._conn.execute(
                            "UPDATE copies SET project=? WHERE project=?", (n, p))
            except Exception:
                pass

            self._conn.execute("PRAGMA user_version = 2")

    def close(self):
        with self._lock:
            try:
                self._conn.commit()
                self._conn.close()
            except Exception:
                pass

    # ---------------- 文案 CRUD ----------------

    def find_dup(self, content: str, exclude_id=None) -> dict:
        """精确查重：返回与 content 归一化后一致的已有文案，没有则返回 None。

        向后兼容旧调用方。等价于 find_dup_level(content, exclude_id)['level']=='exact'。
        """
        r = self.find_dup_level(content, exclude_id=exclude_id)
        return r if r.get("level") == "exact" else None

    def find_dup_level(self, content: str, exclude_id=None) -> dict:
        """两层查重：

        - level='exact'：归一化 hash 完全一致（同一份文案粘两遍、改了几个错别字）
        - level='fuzzy'：n-gram Jaccard ≥ FUZZY_THRESHOLD（同一爆款做了较大改动）
        - level='none'：库里没有近似文案

        返回字段：id / title / project / similarity(0~1) / level / content_preview
        """
        text = content or ""
        strict = _norm_content_strict(text)
        if not strict:
            return {"level": "none", "similarity": 0.0}
        h = hashlib.sha1(strict.encode("utf-8")).hexdigest()

        sql_exact = (
            "SELECT id, title, project, content, content_hash "
            "FROM copies WHERE content_hash=?"
        )
        args_exact = [h]
        if exclude_id:
            sql_exact += " AND id<>?"
            args_exact.append(int(exclude_id))

        with self._lock:
            row = self._conn.execute(sql_exact, args_exact).fetchone()

        if row:
            return _hit(row, 1.0, "exact")

        # 模糊阶段：太短的串不参与（容易误伤，爆款文案一般也不会这么短）
        if len(strict) < 20:
            return {"level": "none", "similarity": 0.0}
        grams = _bigrams(strict)
        L = len(strict)
        # 按 raw content 长度做粗筛（SQL 这边只算字符数，不去标点，留余量）
        min_len = int(L * 0.5)   # 严格归一化后 ≥ L*0.7，原文必 ≥ L*0.5
        max_len = int(L * 2.0)   # 严格归一化后 ≤ L*1.3，原文 ≤ L*2 即可

        # 候选：库里所有 content 非空且 raw_len 在合理区间
        sql_fuzzy = (
            "SELECT id, title, project, content, content_hash "
            "FROM copies WHERE content IS NOT NULL AND content<>'' "
            "AND LENGTH(content) BETWEEN ? AND ?"
        )
        args_fuzzy = [min_len, max_len]
        if exclude_id:
            sql_fuzzy += " AND id<>?"
            args_fuzzy.append(int(exclude_id))
        # 按 id 倒序，新文案优先（用户大概率刚入过类似的）
        sql_fuzzy += " ORDER BY id DESC LIMIT 200"

        with self._lock:
            cand = self._conn.execute(sql_fuzzy, args_fuzzy).fetchall()

        best = None
        for row in cand:
            cand_strict = _norm_content_strict(row["content"])
            lensim = _lensim(strict, cand_strict)
            if lensim < 1 - LEN_RATIO_CUTOFF:
                continue
            cgrams = _bigrams(cand_strict)
            sim = _jaccard(grams, cgrams)
            if sim >= FUZZY_THRESHOLD:
                if best is None or sim > best["similarity"]:
                    best = _hit(row, sim, "fuzzy")

        return best or {"level": "none", "similarity": 0.0}

    def add_copy(self, data: dict) -> int:
        now = _now()
        clean = {k: data.get(k, "") for k in COPY_FIELDS}
        clean.setdefault("project", "通用")
        if not clean.get("project"):
            clean["project"] = "通用"
        # 项目名归一化：入库即归并（示例产品礼盒→示例产品），筛选/参考/统计才不会分家
        clean["project"] = normalize_project(clean["project"]) or "通用"
        content_hash = _content_hash(clean.get("content", ""))

        cols = list(clean.keys()) + ["content_hash", "use_count", "created_at", "updated_at"]
        marks = ",".join("?" for _ in cols)
        sql = f"INSERT INTO copies ({','.join(cols)}) VALUES ({marks})"
        vals = [clean[c] for c in clean] + [content_hash, 0, now, now]

        with self._lock:
            cur = self._conn.execute(sql, vals)
            self._conn.commit()
            self.version += 1
            return int(cur.lastrowid)

    def update_copy(self, cid: int, data: dict) -> None:
        patch = {k: v for k, v in data.items() if k in COPY_FIELDS}
        if not patch:
            return

        # 项目名归一化（与 add_copy 同口径，防止编辑器里又存回变体写法）
        if patch.get("project"):
            patch["project"] = normalize_project(patch["project"])

        # 正文被改过，查重指纹跟着重算，否则旧 hash 会误报/漏报
        if "content" in patch:
            patch["content_hash"] = _content_hash(patch["content"])

        sets = ",".join(f"{k}=?" for k in patch) + ",updated_at=?"
        vals = [patch[k] for k in patch] + [_now(), int(cid)]

        with self._lock:
            self._conn.execute(f"UPDATE copies SET {sets} WHERE id=?", vals)
            self._conn.commit()
            self.version += 1

    def delete_copy(self, cid: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM copies WHERE id=?", (int(cid),))
            self._conn.commit()
            self.version += 1

    def get_copy(self, cid: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM copies WHERE id=?", (int(cid),)
            ).fetchone()
        return _row_to_dict(row)

    def toggle_favorite(self, cid: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT is_favorite FROM copies WHERE id=?", (int(cid),)
            ).fetchone()
            new = 0 if (row and row["is_favorite"]) else 1
            self._conn.execute(
                "UPDATE copies SET is_favorite=?, updated_at=? WHERE id=?",
                (new, _now(), int(cid)),
            )
            self._conn.commit()
            self.version += 1
        return new

    def set_rating(self, cid: int, rating: int) -> None:
        rating = max(0, min(5, int(rating)))
        with self._lock:
            self._conn.execute(
                "UPDATE copies SET rating=?, updated_at=? WHERE id=?",
                (rating, _now(), int(cid)),
            )
            self._conn.commit()
            self.version += 1

    def list_copies(self, *, keyword="", project=None, product=None,
                    copy_type=None, mechanism=None, platform=None,
                    favorite=None, analyzed=None, hot=None, scope=None,
                    brand=None, industry=None,
                    order="created_desc",
                    limit=100, offset=0) -> tuple:
        where = []
        args = []

        if keyword:
            kw = f"%{keyword}%"
            # 内容关键词搜索：正文 + 标题 + 标签 + 结构 + 卖点 + 项目 一起搜
            where.append(
                "(content LIKE ? OR title LIKE ? OR tags LIKE ? "
                "OR structure LIKE ? OR selling_points LIKE ? OR project LIKE ?)"
            )
            args.extend([kw] * 6)

        for col, val in (
            ("project", project), ("product", product),
            ("copy_type", copy_type), ("mechanism", mechanism),
            ("platform", platform), ("scope", scope),
            ("brand", brand), ("industry", industry),
        ):
            if val:
                # 筛选值也归一化：按「示例产品」筛能命中历史存的「示例产品礼盒」
                if col == "project":
                    val = normalize_project(val)
                where.append(f"{col}=?")
                args.append(val)

        if favorite is not None:
            where.append("is_favorite=?")
            args.append(1 if favorite else 0)

        if analyzed is not None:
            where.append("analyzed=?")
            args.append(1 if analyzed else 0)

        if hot is not None:
            where.append("rating=?")
            args.append(int(hot))

        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        osql = ORDER_MAP.get(order, ORDER_MAP["created_desc"])

        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS c FROM copies{wsql}", args
            ).fetchone()["c"]

            rows = self._conn.execute(
                f"SELECT * FROM copies{wsql} ORDER BY {osql} LIMIT ? OFFSET ?",
                args + [int(limit), int(offset)],
            ).fetchall()

        return [dict(r) for r in rows], int(total)

    def pick_references(self, *, project=None, copy_type=None, mechanism=None,
                        platform=None, scope=None,
                        limit=5, exclude_ids=None) -> list:
        """为 AI 仿写挑选参考文案。

        打分：项目命中 3 分，机制 2 分，类型 2 分，归属命中 1 分；
        爆款标签（复用 rating）直接加权 —— 大爆 3 分、小爆 2 分；收藏 1 分。
        同分随机，避免每次都推同一批。
        """
        project = normalize_project(project or "")
        copy_type = copy_type or ""
        mechanism = mechanism or ""
        scope = scope or ""

        exclude = [int(x) for x in (exclude_ids or []) if str(x).isdigit()]
        not_in = " AND c.id NOT IN ({})".format(",".join("?" * len(exclude))) if exclude else ""

        sql = f"""
            SELECT c.*, (
                (CASE WHEN ? <> '' AND c.project = ?   THEN 3 ELSE 0 END) +
                (CASE WHEN ? <> '' AND c.mechanism = ? THEN 2 ELSE 0 END) +
                (CASE WHEN ? <> '' AND c.copy_type = ? THEN 2 ELSE 0 END) +
                (CASE WHEN ? <> '' AND c.scope = ?     THEN 1 ELSE 0 END) +
                (CASE WHEN c.rating = 2 THEN 3 ELSE 0 END) +
                (CASE WHEN c.rating = 1 THEN 2 ELSE 0 END) +
                (CASE WHEN c.is_favorite = 1 THEN 1 ELSE 0 END)
            ) AS score
            FROM copies c
            WHERE 1=1{not_in}
            ORDER BY score DESC, RANDOM()
            LIMIT ?
        """

        args = [project, project, mechanism, mechanism,
                copy_type, copy_type, scope, scope]
        args += exclude
        args.append(int(limit))

        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
            picked = [dict(r) for r in rows]
        return picked

    def get_references_by_ids(self, ids: list) -> list:
        """按指定 ID 取参考文案（「仿写这条」用），保持传入顺序，缺的跳过。
        注意：use_count 由调用方在 AI 生成成功后再调用 bump_use_count 累加，避免失败虚增。
        """
        out = []
        with self._lock:
            for x in (ids or []):
                try:
                    row = self._conn.execute(
                        "SELECT * FROM copies WHERE id=?", (int(x),)
                    ).fetchone()
                except (TypeError, ValueError):
                    continue
                if row is not None:
                    out.append(dict(row))
        return out

    def bump_use_count(self, ids: list) -> None:
        ids = [int(i) for i in (ids or []) if str(i).isdigit()]
        if not ids:
            return
        marks = ",".join("?" for _ in ids)
        with self._lock:
            self._conn.execute(
                f"UPDATE copies SET use_count = use_count + 1 WHERE id IN ({marks})",
                ids,
            )
            self._conn.commit()

    def facet_counts(self) -> dict:
        """左侧导航树的分组计数。"""
        out = {"project": {}, "scope": {}, "copy_type": {}, "mechanism": {}}
        with self._lock:
            for key, col in (
                ("project", "project"),
                ("scope", "scope"),
                ("copy_type", "copy_type"),
                ("mechanism", "mechanism"),
            ):
                rows = self._conn.execute(
                    f"SELECT {col} AS v, COUNT(*) AS c FROM copies "
                    f"WHERE {col} <> '' GROUP BY {col} ORDER BY c DESC"
                ).fetchall()
                out[key] = {r["v"]: r["c"] for r in rows}
        return out

    def all_values(self, col: str) -> list:
        if col not in ("project", "product", "copy_type", "mechanism",
                       "platform", "style", "scope", "brand", "industry"):
            return []
        with self._lock:
            rows = self._conn.execute(
                f"SELECT DISTINCT {col} AS v FROM copies WHERE {col} <> '' ORDER BY {col}"
            ).fetchall()
        out = []
        for r in rows:
            v = r["v"]
            if col == "project":
                # 下拉候选也归一化去重：不让「示例产品」「示例产品礼盒」同时出现
                v = normalize_project(v)
            if v and v not in out:
                out.append(v)
        return out

    def stats(self) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN analyzed=1 THEN 1 ELSE 0 END) AS analyzed, "
                "SUM(CASE WHEN is_favorite=1 THEN 1 ELSE 0 END) AS fav, "
                "SUM(use_count) AS refs "
                "FROM copies"
            ).fetchone()
            gen = self._conn.execute(
                "SELECT COUNT(*) AS c FROM generations"
            ).fetchone()
        return {
            "total": row["total"] or 0,
            "analyzed": row["analyzed"] or 0,
            "favorite": row["fav"] or 0,
            "referenced": row["refs"] or 0,
            "generations": gen["c"] or 0,
        }

    # ---------------- Prompt ----------------

    def list_prompts(self, scene=None) -> list:
        with self._lock:
            if scene:
                rows = self._conn.execute(
                    "SELECT * FROM prompts WHERE scene=? ORDER BY is_default DESC, id ASC",
                    (scene,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM prompts ORDER BY scene, is_default DESC, id ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    def get_prompt(self, pid: int) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM prompts WHERE id=?", (int(pid),)
            ).fetchone()
        return _row_to_dict(row)

    def get_default_prompt(self, scene: str) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM prompts WHERE scene=? AND enabled=1 "
                "ORDER BY is_default DESC, id ASC LIMIT 1",
                (scene,),
            ).fetchone()
        return _row_to_dict(row)

    def save_prompt(self, data: dict) -> int:
        now = _now()
        pid = data.get("id")
        fields = {
            "name": data.get("name", "未命名模板"),
            "scene": data.get("scene", "generate"),
            "system": data.get("system", ""),
            "template": data.get("template", ""),
            "variables": data.get("variables", "[]"),
            "is_builtin": int(data.get("is_builtin", 0)),
            "enabled": int(data.get("enabled", 1)),
            "is_default": int(data.get("is_default", 0)),
        }

        with self._lock:
            if pid:
                if fields["is_default"]:
                    self._conn.execute(
                        "UPDATE prompts SET is_default=0 WHERE scene=?",
                        (fields["scene"],),
                    )
                sets = ",".join(f"{k}=?" for k in fields) + ",updated_at=?"
                self._conn.execute(
                    f"UPDATE prompts SET {sets} WHERE id=?",
                    list(fields.values()) + [now, int(pid)],
                )
                self._conn.commit()
                return int(pid)

            if fields["is_default"]:
                self._conn.execute(
                    "UPDATE prompts SET is_default=0 WHERE scene=?",
                    (fields["scene"],),
                )
            cols = list(fields.keys()) + ["updated_at"]
            marks = ",".join("?" for _ in cols)
            cur = self._conn.execute(
                f"INSERT INTO prompts ({','.join(cols)}) VALUES ({marks})",
                list(fields.values()) + [now],
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def delete_prompt(self, pid: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT is_builtin FROM prompts WHERE id=?", (int(pid),)
            ).fetchone()
            if row and row["is_builtin"]:
                return False
            self._conn.execute("DELETE FROM prompts WHERE id=?", (int(pid),))
            self._conn.commit()
        return True

    def set_default_prompt(self, pid: int) -> None:
        with self._lock:
            row = self._conn.execute(
                "SELECT scene FROM prompts WHERE id=?", (int(pid),)
            ).fetchone()
            if not row:
                return
            self._conn.execute(
                "UPDATE prompts SET is_default=0 WHERE scene=?", (row["scene"],)
            )
            self._conn.execute(
                "UPDATE prompts SET is_default=1, enabled=1 WHERE id=?", (int(pid),)
            )
            self._conn.commit()

    def toggle_prompt(self, pid: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT enabled FROM prompts WHERE id=?", (int(pid),)
            ).fetchone()
            new = 0 if (row and row["enabled"]) else 1
            self._conn.execute(
                "UPDATE prompts SET enabled=?, updated_at=? WHERE id=?",
                (new, _now(), int(pid)),
            )
            self._conn.commit()
        return new

    # ---------------- 生成记录 ----------------

    def add_generation(self, data: dict) -> int:
        now = _now()
        ref_ids = data.get("ref_ids", [])
        if not isinstance(ref_ids, str):
            ref_ids = json.dumps(ref_ids, ensure_ascii=False)
        filters = data.get("filters_json", {})
        if not isinstance(filters, str):
            filters = json.dumps(filters, ensure_ascii=False)

        vals = (
            data.get("prompt_id"),
            data.get("scene", "generate"),
            data.get("model", ""),
            data.get("requirement", ""),
            filters,
            ref_ids,
            data.get("result", ""),
            int(data.get("tokens_in", 0)),
            int(data.get("tokens_out", 0)),
            int(data.get("elapsed_ms", 0)),
            1 if data.get("ok") else 0,
            data.get("error", ""),
            now,
        )
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO generations "
                "(prompt_id, scene, model, requirement, filters_json, ref_ids, "
                " result, tokens_in, tokens_out, elapsed_ms, ok, error, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                vals,
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def list_generations(self, limit=200) -> list:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM generations ORDER BY created_at DESC, id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def clear_generations(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM generations")
            self._conn.commit()

    # ---------------- 金句 ----------------

    def list_golden(self, source_type=None, enabled_only=False) -> list:
        where, args = [], []
        if source_type:
            where.append("source_type=?")
            args.append(source_type)
        if enabled_only:
            where.append("enabled=1")
        wsql = (" WHERE " + " AND ".join(where)) if where else ""

        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM golden_phrases{wsql} "
                f"ORDER BY copy_count DESC, total_hits DESC, id ASC",
                args,
            ).fetchall()
        return [dict(r) for r in rows]

    def add_golden(self, data: dict) -> int:
        now = _now()
        copy_ids = data.get("copy_ids", [])
        if not isinstance(copy_ids, str):
            copy_ids = json.dumps(list(copy_ids), ensure_ascii=False)

        vals = (
            data.get("phrase", ""),
            int(data.get("copy_count", 0)),
            int(data.get("total_hits", 0)),
            copy_ids,
            data.get("source_type", "auto"),
            int(data.get("enabled", 1)),
            now,
        )
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO golden_phrases "
                "(phrase, copy_count, total_hits, copy_ids, source_type, enabled, created_at) "
                "VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(phrase) DO UPDATE SET "
                " copy_count=excluded.copy_count, total_hits=excluded.total_hits, "
                " copy_ids=excluded.copy_ids, source_type=excluded.source_type",
                vals,
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_golden(self, gid: int, data: dict) -> None:
        allowed = ("phrase", "copy_count", "total_hits", "enabled")
        patch = {k: v for k, v in data.items() if k in allowed}
        if not patch:
            return
        sets = ",".join(f"{k}=?" for k in patch)
        with self._lock:
            self._conn.execute(
                f"UPDATE golden_phrases SET {sets} WHERE id=?",
                list(patch.values()) + [int(gid)],
            )
            self._conn.commit()

    def delete_golden(self, gid: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM golden_phrases WHERE id=?", (int(gid),))
            self._conn.commit()

    def toggle_golden(self, gid: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT enabled FROM golden_phrases WHERE id=?", (int(gid),)
            ).fetchone()
            new = 0 if (row and row["enabled"]) else 1
            self._conn.execute(
                "UPDATE golden_phrases SET enabled=? WHERE id=?", (new, int(gid)))
            self._conn.commit()
        return new

    def clear_golden(self, source_type=None) -> None:
        with self._lock:
            if source_type:
                self._conn.execute(
                    "DELETE FROM golden_phrases WHERE source_type=?", (source_type,))
            else:
                self._conn.execute("DELETE FROM golden_phrases")
            self._conn.commit()

    # ---------------- 设置 ----------------

    # ---------------- 产品资料 ----------------

    def list_products(self, enabled_only=False) -> list:
        sql = "SELECT * FROM products"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY enabled DESC, name"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [dict(r) for r in rows]

    def get_product(self, pid) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM products WHERE id=?", (int(pid),)
            ).fetchone()
        return dict(row) if row else {}

    def get_product_by_name(self, name: str) -> dict:
        """按标准名或别名找产品。

        先精确匹配标准名，没有再扫别名 —— 这样「五黑粉」不会被「黑粉」抢走。
        """
        name = (name or "").strip()
        if not name:
            return {}
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM products WHERE name=?", (name,)
            ).fetchone()
            if row:
                return dict(row)
            rows = self._conn.execute("SELECT * FROM products").fetchall()
        for r in rows:
            for a in re.split(r"[、,，/／|]", r["aliases"] or ""):
                if a.strip() == name:
                    return dict(r)
        return {}

    def save_product(self, data: dict) -> int:
        now = _now()
        pid = data.get("id")
        fields = {
            "name": (data.get("name") or "").strip(),
            "aliases": data.get("aliases", ""),
            "brand": data.get("brand", ""),
            "pack_form": data.get("pack_form", ""),
            "spec": data.get("spec", ""),
            "ingredients": data.get("ingredients", ""),
            "selling_points": data.get("selling_points", ""),
            "audience": data.get("audience", ""),
            "last_deal": data.get("last_deal", ""),
            "forbid": data.get("forbid", ""),
            "enabled": int(data.get("enabled", 1)),
        }
        with self._lock:
            if pid:
                sets = ",".join(f"{k}=?" for k in fields) + ",updated_at=?"
                self._conn.execute(
                    f"UPDATE products SET {sets} WHERE id=?",
                    list(fields.values()) + [now, int(pid)],
                )
                self._conn.commit()
                return int(pid)
            cols = ",".join(fields) + ",updated_at"
            marks = ",".join("?" for _ in fields) + ",?"
            cur = self._conn.execute(
                f"INSERT INTO products ({cols}) VALUES ({marks})",
                list(fields.values()) + [now],
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def delete_product(self, pid) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM products WHERE id=?", (int(pid),))
            self._conn.commit()
        return cur.rowcount > 0

    def product_names(self) -> list:
        """给生成页「输出产品」下拉用：只列启用中的产品标准名。

        别名不进下拉 —— 别名是同一个产品的另一种叫法，摆进下拉就等于让
        同一个产品占两个选项，还会跟历史文案里的旧写法各算各的。
        别名仍然参与 get_product_by_name 匹配，手打也能认出来。
        标准名之间按 normalize_project 的结果去重：示例产品/异体字写法 只留一条。
        """
        out = []
        seen = set()
        with self._lock:
            rows = self._conn.execute(
                "SELECT name, aliases FROM products WHERE enabled=1 ORDER BY name"
            ).fetchall()
        for r in rows:
            name = (r["name"] or "").strip()
            if not name:
                continue
            key = normalize_project(name)
            if key in seen:
                continue
            seen.add(key)
            out.append(name)
        return out

    def get_setting(self, key: str, default="") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def get_settings(self, keys: tuple) -> dict:
        with self._lock:
            marks = ",".join("?" for _ in keys)
            rows = self._conn.execute(
                f"SELECT key, value FROM settings WHERE key IN ({marks})", keys
            ).fetchall()
        found = {r["key"]: r["value"] for r in rows}
        return {k: found.get(k, "") for k in keys}
