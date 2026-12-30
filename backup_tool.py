# -*- coding: utf-8 -*-
"""旭阳裂变工具 —— 数据备份 / 恢复（可选数据项版）

独立脚本，只依赖 Python 标准库（tkinter + sqlite3 + zipfile）。
迁移到新机器时，把这个 .py 文件一起拷过去，不用装任何东西就能跑。

为什么不能手工复制 copywriting.db：
    数据库是 WAL 模式，改动先写进 copywriting.db-wal，
    软件关闭或积累到一定量才合并回主库。实测过 -wal 能到 197KB
    而主库才 88KB —— 只复制主库文件会丢掉最近的数据。
    本工具用 sqlite3 的 backup API 生成一致快照，绕开这个问题。

支持按数据项勾选：
    备份：只把勾选的数据打进 zip（数据库按表拆分，
          没勾的表在快照里直接 DROP 掉）
    恢复：弹窗列出备份里实际含有的数据项，勾选恢复。
          数据库整库勾选 = 整文件替换（原行为）；
          只勾部分表 = 逐表合并，没勾的表保持本机现状不动。

用法：
    双击运行 → 勾选要备份的数据 → 点「备份数据」得到一个 zip →
    拷到新机器 → 新机器先装好主程序并运行一次 →
    再打开本工具点「恢复数据」，勾选要恢复的项
"""

import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime

APP_NAME = "旭阳的裂变工具"

# =========================================================
# 可选数据项定义
#   (key, 界面文字, 类型, 目标)
#   type=table → copywriting.db 里的表
#   type=file  → 数据目录下的单个文件
#   type=dir   → 数据目录下的整个目录（logs/）
# =========================================================

ITEM_DEFS = [
    ("copies",      "文案库",                          "table", "copies"),
    ("prompts",     "Prompt 模板",                     "table", "prompts"),
    ("generations", "生成记录",                        "table", "generations"),
    ("golden",      "金句库",                          "table", "golden_phrases"),
    ("products",    "产品资料",                        "table", "products"),
    ("settings",    "AI 设置 / 合规词库 / 最近输入",   "table", "settings"),
    ("config",      "主程序配置（素材目录、输出目录、公式参数）",
                    "file", "config.json"),
    ("projects",    "项目档案",                        "file", "projects.json"),
    ("history",     "视频生成历史",                    "file", "history.json"),
    ("probe",       "素材探测缓存",                    "file", "probe_cache.json"),
    ("logs",        "运行日志",                        "dir",   "logs"),
]

# copywriting.db 里全部业务表（与 copywriting/database.py 的 SCHEMA 对应）
DB_TABLES = ["copies", "prompts", "generations", "golden_phrases", "products", "settings"]

# 表 → 统计展示名
TABLE_LABELS = {
    "copies": "文案",
    "prompts": "Prompt 模板",
    "generations": "生成记录",
    "golden_phrases": "金句",
    "products": "产品资料",
    "settings": "设置项",
}

# 必需文件：勾了但不存在时给出警告（缓存和日志不算）
REQUIRED_FILES = {"config.json", "history.json"}

ALL_ITEM_KEYS = [k for k, _l, _t, _d in ITEM_DEFS]

MANIFEST = "backup_manifest.json"
DB_NAME = "copywriting.db"
API_KEY = "ai.api_key_enc"


def _tables_of(selected):
    """把勾选的 key 集合翻译成数据库表名列表（按 DB_TABLES 顺序）"""
    keys = set(selected or ())
    return [t for k, _l, kind, t in ITEM_DEFS
            if kind == "table" and k in keys]


# =========================================================
# 路径
# =========================================================

def app_data_dir():
    local = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local, APP_NAME)


def data_dir():
    return os.path.join(app_data_dir(), "data")


def read_stats(d, tables=None):
    """读取数据库统计。返回 {表名: 行数}（只统计 tables 指定的表）。"""
    stats = {}
    db = os.path.join(d, DB_NAME)
    if not os.path.exists(db):
        return stats
    want = tables if tables is not None else DB_TABLES
    try:
        conn = sqlite3.connect(db)
        for t in want:
            try:
                stats[t] = int(
                    conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
            except Exception:
                stats[t] = 0
        conn.close()
    except Exception:
        pass
    return stats


# =========================================================
# 备份
# =========================================================

def snapshot_db(src_db, out_db):
    """用 SQLite backup API 生成一致快照（自动包含 WAL 里的内容）。"""
    src = sqlite3.connect(src_db)
    dst = sqlite3.connect(out_db)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def strip_api_key(db_path):
    """从快照里剔除 API Key，只保留其余设置项。

    两个原因：
      1. Key 用 Windows DPAPI 加密、绑定用户账户，拷到别的机器也解不开，是废数据
      2. 把一个凭据密文到处拷贝本身就不合适
    其余设置（接口地址、模型、温度、合规词库、金句、最近输入）照常迁移。
    """
    try:
        conn = sqlite3.connect(db_path)
        conn.execute(f"DELETE FROM settings WHERE key='{API_KEY}'")
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


def has_api_key(db_path):
    try:
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            f"SELECT value FROM settings WHERE key='{API_KEY}'").fetchone()
        conn.close()
        return bool(row and (row[0] or "").strip())
    except Exception:
        return False


def make_backup(src_data_dir, out_zip, selected=None, strip_key=True):
    """把勾选的数据打包成 zip。返回清单 dict。

    selected   勾选的数据项 key 集合；None = 全部
    strip_key=True  导出迁移用：剔除 API Key
    strip_key=False 恢复前的自动回滚备份用：同一台机器，Key 要留着
    """
    selected = set(selected) if selected is not None else set(ALL_ITEM_KEYS)
    tmp = tempfile.mkdtemp(prefix="cw_bak_")
    try:
        packed = []
        missing = []
        tables = _tables_of(selected)

        # ---- 数据库：快照 + 按勾选裁剪表 ----
        db_src = os.path.join(src_data_dir, DB_NAME)
        if tables and os.path.exists(db_src):
            db_dst = os.path.join(tmp, DB_NAME)
            snapshot_db(db_src, db_dst)
            if set(tables) != set(DB_TABLES):
                conn = sqlite3.connect(db_dst)
                for t in DB_TABLES:
                    if t not in tables:
                        conn.execute(f"DROP TABLE IF EXISTS {t}")
                conn.commit()
                conn.close()
            if strip_key and "settings" in tables:
                strip_api_key(db_dst)
            packed.append(DB_NAME)
        elif tables:
            missing.append(DB_NAME)

        # ---- 普通文件 ----
        for key, _label, kind, target in ITEM_DEFS:
            if kind != "file" or key not in selected:
                continue
            src = os.path.join(src_data_dir, target)
            if not os.path.exists(src):
                if target in REQUIRED_FILES:
                    missing.append(target)
                continue
            shutil.copy2(src, os.path.join(tmp, target))
            packed.append(target)

        # ---- logs 目录 ----
        if "logs" in selected:
            logs = os.path.join(src_data_dir, "logs")
            if os.path.isdir(logs):
                shutil.copytree(logs, os.path.join(tmp, "logs"))
                packed.append("logs/")

        stats = read_stats(src_data_dir, tables)

        manifest = {
            "app": APP_NAME,
            "tool": "backup_tool",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "selected": sorted(selected),
            "tables": tables,
            "files": packed,
            "stats": stats,
            "settings": stats.get("settings", 0),
        }
        with open(os.path.join(tmp, MANIFEST), "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)

        os.makedirs(os.path.dirname(os.path.abspath(out_zip)) or ".",
                    exist_ok=True)
        with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
            for root, _dirs, files in os.walk(tmp):
                for fn in files:
                    p = os.path.join(root, fn)
                    z.write(p, os.path.relpath(p, tmp))

        return {"ok": True, "zip": out_zip, "packed": packed,
                "missing": missing, "manifest": manifest}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_manifest(zip_path):
    try:
        with zipfile.ZipFile(zip_path) as z:
            if MANIFEST not in z.namelist():
                return None
            return json.loads(z.read(MANIFEST).decode("utf-8"))
    except Exception:
        return None


def _zip_names(zip_path):
    try:
        with zipfile.ZipFile(zip_path) as z:
            return set(z.namelist())
    except Exception:
        return set()


def manifest_available(manifest, names):
    """根据 zip 实际内容判断每个数据项是否可恢复。

    物理文件为准（manifest 只做表级参考），避免清单与内容不一致。
    旧备份没有 tables 字段 → 视为含全部表。
    """
    res = {}
    db_present = DB_NAME in names
    if db_present:
        tables = None
        if manifest and isinstance(manifest.get("tables"), list):
            tables = set(manifest["tables"])
        tables = tables if tables else set(DB_TABLES)
    for key, _label, kind, target in ITEM_DEFS:
        if kind == "table":
            res[key] = bool(db_present and target in tables)
        elif kind == "file":
            res[key] = target in names
        else:  # dir
            res[key] = any(n.startswith("logs/") for n in names)
    return res


# =========================================================
# 恢复
# =========================================================

def _merge_tables(src_db, dst_db, tables):
    """把备份里的指定表合并进当前库，未勾选的表保持不动。

    - 目标库不存在：整文件复制过来，再 DROP 没勾的表
    - 目标库存在：ATTACH 备份库，逐表「清空 + 整表搬入」
      缺表时按备份里的建表语句补建（不复制 schema，避免和
      copywriting/database.py 的 SCHEMA 产生两份漂移）
    - settings 部分恢复时：备份里没有 API Key（导出时剔除了）
      而本机有 → 保留本机的 Key，避免恢复个设置把 Key 洗掉
    """
    tables = [t for t in DB_TABLES if t in set(tables)]

    if not os.path.exists(dst_db):
        shutil.copy2(src_db, dst_db)
        conn = sqlite3.connect(dst_db)
        try:
            for t in DB_TABLES:
                if t not in tables:
                    conn.execute(f"DROP TABLE IF EXISTS {t}")
            conn.commit()
        finally:
            conn.close()
        return

    conn = sqlite3.connect(dst_db, timeout=2.0)
    try:
        conn.execute("ATTACH DATABASE ? AS src", (src_db,))
        saved_key = None
        if "settings" in tables:
            try:
                row = conn.execute(
                    "SELECT value FROM main.settings WHERE key=?", (API_KEY,)
                ).fetchone()
                if row and (row[0] or "").strip():
                    saved_key = row[0]
            except Exception:
                saved_key = None

        for t in tables:
            src_has = conn.execute(
                "SELECT sql FROM src.sqlite_master "
                "WHERE type='table' AND name=?", (t,)).fetchone()
            if not src_has or not src_has[0]:
                continue  # 备份里没有这张表（兼容旧版备份），跳过
            has = conn.execute(
                "SELECT 1 FROM main.sqlite_master "
                "WHERE type='table' AND name=?", (t,)).fetchone()
            if not has:
                conn.execute(src_has[0])
            # 按源表与目标表的公共列交集插入，兼容跨版本 Schema 变更
            dst_cols = [r[1] for r in conn.execute(f"PRAGMA main.table_info({t})").fetchall()]
            src_cols = {r[1] for r in conn.execute(f"PRAGMA src.table_info({t})").fetchall()}
            common = [c for c in dst_cols if c in src_cols]
            if not common:
                continue
            col_sql = ", ".join(f'"{c}"' for c in common)
            conn.execute(f"DELETE FROM main.{t}")
            conn.execute(f"INSERT INTO main.{t} ({col_sql}) SELECT {col_sql} FROM src.{t}")

        if "settings" in tables and saved_key is not None:
            row = conn.execute(
                "SELECT value FROM src.settings WHERE key=?", (API_KEY,)
            ).fetchone()
            if not row or not (row[0] or "").strip():
                conn.execute(
                    "INSERT OR REPLACE INTO main.settings(key, value) "
                    "VALUES(?, ?)", (API_KEY, saved_key))

        conn.commit()
    finally:
        try:
            conn.execute("DETACH DATABASE src")
        except Exception:
            pass
        conn.close()


def _check_db_not_busy(dst_db):
    """检测目标 SQLite 数据库是否正被主程序/文案中心占用，避免覆盖活跃 WAL 库导致损坏。"""
    if not os.path.exists(dst_db):
        return True, ""
    try:
        conn = sqlite3.connect(dst_db, timeout=1.0)
        try:
            conn.execute("BEGIN EXCLUSIVE")
            conn.rollback()
        finally:
            conn.close()
        return True, ""
    except sqlite3.OperationalError:
        return False, "数据库正被占用，请先关闭「旭阳的裂变工具」和「AI 文案中心」后再恢复"
    except Exception as e:
        return False, f"无法访问目标数据库：{e}"


def _safe_extract_backup(z, tmp_dir):
    """安全解压备份 zip：防 Zip-Slip（含 Windows 盘符绕过）并仅允许白名单文件/目录。"""
    allowed_files = {MANIFEST, DB_NAME, "config.json", "projects.json", "history.json", "probe_cache.json"}
    real_base = os.path.realpath(tmp_dir)
    for m in z.infolist():
        if m.is_dir():
            continue
        raw = m.filename.replace("\\", "/")
        if not raw or raw.startswith("/") or ":" in raw:
            raise RuntimeError(f"备份包包含非法路径：{m.filename}")
        parts = [p for p in raw.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise RuntimeError(f"备份包包含越界路径：{m.filename}")
        top = parts[0]
        if not (top in allowed_files and len(parts) == 1) and top != "logs":
            continue  # 跳过非白名单条目
        target = os.path.realpath(os.path.join(real_base, *parts))
        if os.path.commonpath([real_base, target]) != real_base or target == real_base:
            raise RuntimeError(f"备份包路径越界：{m.filename}")
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with z.open(m) as src, open(target, "wb") as dst:
            shutil.copyfileobj(src, dst)


def restore_backup(zip_path, dst_data_dir, selected=None, backup_current=True):
    """从 zip 恢复勾选的数据项。返回 dict。

    selected       要恢复的数据项 key 集合；None = 备份里有的全恢复
    恢复前会把当前数据另存一份完整 zip，避免误操作覆盖后回不来。
    """
    if not zipfile.is_zipfile(zip_path):
        return {"ok": False, "error": "这不是有效的 zip 备份文件"}

    manifest = read_manifest(zip_path)
    if not manifest:
        return {"ok": False,
                "error": "备份里没有找到清单文件，可能不是本工具生成的"}

    names = _zip_names(zip_path)
    avail = manifest_available(manifest, names)
    if selected is None:
        selected = {k for k, v in avail.items() if v}
    else:
        selected = {k for k in set(selected) if avail.get(k)}

    if not selected:
        return {"ok": False, "error": "勾选的数据在备份里都不存在，没有可恢复的内容"}

    os.makedirs(dst_data_dir, exist_ok=True)
    tables = _tables_of(selected)
    dst_db = os.path.join(dst_data_dir, DB_NAME)
    if tables:
        ok_free, busy_msg = _check_db_not_busy(dst_db)
        if not ok_free:
            return {"ok": False, "error": busy_msg}

    rollback_zip = None

    # 回滚备份永远是全量的：不管这次恢复勾了什么，
    # 恢复前把当前所有数据完整留一份才保险
    if backup_current and any(
        os.path.exists(os.path.join(dst_data_dir, n))
        for n in [DB_NAME, "config.json", "projects.json", "history.json", "probe_cache.json"]
    ):
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        rollback_zip = os.path.join(
            app_data_dir(), f"恢复前自动备份_{stamp}.zip")
        try:
            make_backup(dst_data_dir, rollback_zip,
                        selected=None, strip_key=False)
        except Exception:
            rollback_zip = None

    tmp = tempfile.mkdtemp(prefix="cw_rst_")
    try:
        with zipfile.ZipFile(zip_path) as z:
            _safe_extract_backup(z, tmp)

        restored = []

        # ---- 数据库 ----
        src_db = os.path.join(tmp, DB_NAME)
        if tables and os.path.exists(src_db):
            if set(tables) == set(DB_TABLES):
                # 使用 SQLite 原生 backup() 写入目标库，兼容 WAL 且避免残留 -wal/-shm 破坏数据
                src_conn = sqlite3.connect(src_db)
                dst_conn = sqlite3.connect(dst_db, timeout=5.0)
                try:
                    src_conn.backup(dst_conn)
                    dst_conn.commit()
                finally:
                    dst_conn.close()
                    src_conn.close()
            else:
                _merge_tables(src_db, dst_db, tables)
            for t in tables:
                restored.append(TABLE_LABELS.get(t, t))

        # ---- 普通文件 ----
        for key, label, kind, target in ITEM_DEFS:
            if kind != "file" or key not in selected:
                continue
            src = os.path.join(tmp, target)
            if os.path.exists(src):
                shutil.copy2(src, os.path.join(dst_data_dir, target))
                restored.append(label)

        # ---- logs 目录 ----
        if "logs" in selected:
            logs_src = os.path.join(tmp, "logs")
            if os.path.isdir(logs_src):
                logs_dst = os.path.join(dst_data_dir, "logs")
                if os.path.isdir(logs_dst):
                    shutil.rmtree(logs_dst, ignore_errors=True)
                shutil.copytree(logs_src, logs_dst)
                restored.append("运行日志")

        return {"ok": True, "restored": restored,
                "rollback": rollback_zip, "manifest": manifest}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_key_after_restore(d):
    """恢复后检查 API Key 能否解密。

    DPAPI 绑定 Windows 用户账户，换机器/换账户必然失效。
    """
    db = os.path.join(d, DB_NAME)
    if not os.path.exists(db):
        return {"present": False, "readable": False}
    try:
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            f"SELECT value FROM settings WHERE key='{API_KEY}'").fetchone()
        conn.close()
    except Exception:
        return {"present": False, "readable": False}

    if not row or not (row["value"] or "").strip():
        return {"present": False, "readable": False}

    cipher = row["value"]
    try:
        from copywriting.security import unprotect
        plain = unprotect(cipher)
    except Exception:
        plain = ""

    return {"present": True, "readable": bool(plain), "cipher": cipher[:12]}


def clear_key(d):
    """清空已失效的 Key，避免界面上显示成解密失败。"""
    db = os.path.join(d, DB_NAME)
    try:
        conn = sqlite3.connect(db)
        conn.execute(
            f"UPDATE settings SET value='' WHERE key='{API_KEY}'")
        conn.commit()
        conn.close()
        return True
    except Exception:
        return False


# =========================================================
# 界面
# =========================================================

def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f"{APP_NAME} —— 数据备份与恢复")
    root.geometry("760x700")
    root.resizable(False, False)

    d = data_dir()

    # ---- 顶部：目录 ----
    top = tk.Frame(root, padx=18, pady=14)
    top.pack(fill="x")
    tk.Label(top, text="当前数据目录", font=("微软雅黑", 9),
             fg="#888").pack(anchor="w")
    tk.Label(top, text=d, font=("Consolas", 10),
             fg="#333").pack(anchor="w")

    # ---- 统计 ----
    box = tk.LabelFrame(root, text=" 当前数据 ", padx=14, pady=10,
                        font=("微软雅黑", 10))
    box.pack(fill="x", padx=18, pady=(0, 10))

    stat_var = tk.StringVar(value="读取中…")
    tk.Label(box, textvariable=stat_var, font=("微软雅黑", 10),
             justify="left", anchor="w").pack(anchor="w")

    def refresh():
        stats = read_stats(d)
        if not stats:
            stat_var.set("未发现数据库（还没使用过 AI 文案中心）")
            return
        lines = []
        row = []
        for t in DB_TABLES:
            row.append(f"{TABLE_LABELS[t]} {stats.get(t, 0)} 条")
            if len(row) == 2:
                lines.append("　　".join(row))
                row = []
        if row:
            lines.append("　　".join(row))
        stat_var.set("\n".join(lines))

    refresh()

    # ---- 勾选要备份的数据 ----
    sel = tk.LabelFrame(root, text=" 选择要备份的数据 ", padx=14, pady=8,
                        font=("微软雅黑", 10))
    sel.pack(fill="both", expand=True, padx=18, pady=(0, 10))

    sel_top = tk.Frame(sel)
    sel_top.pack(fill="x", pady=(0, 4))

    check_vars = {}
    # 默认：除日志外全勾（日志对迁移没用，只在需要排查时勾上）
    default_on = {k for k in ALL_ITEM_KEYS} - {"logs"}

    def set_all(val):
        for v in check_vars.values():
            v.set(val)

    tk.Button(sel_top, text="全选", font=("微软雅黑", 9),
              relief="flat", bg="#e5e7eb",
              command=lambda: set_all(True)).pack(side="left")
    tk.Button(sel_top, text="清空", font=("微软雅黑", 9),
              relief="flat", bg="#e5e7eb",
              command=lambda: set_all(False)).pack(side="left", padx=(8, 0))
    tk.Label(sel_top, text="恢复时会在弹窗里按备份实际内容再选一次",
             font=("微软雅黑", 9), fg="#888").pack(side="right")

    grid = tk.Frame(sel)
    grid.pack(fill="x")
    for i, (key, label, kind, _target) in enumerate(ITEM_DEFS):
        var = tk.BooleanVar(value=key in default_on)
        check_vars[key] = var
        cb = tk.Checkbutton(
            grid, text=label, variable=var,
            font=("微软雅黑", 10), anchor="w")
        cb.grid(row=i // 2, column=i % 2, sticky="w",
                padx=(0, 24), pady=4)

    def checked_keys():
        return {k for k, v in check_vars.items() if v.get()}

    # ---- 按钮 ----
    btns = tk.Frame(root, padx=18, pady=6)
    btns.pack(fill="x")

    def do_backup():
        keys = checked_keys()
        if not keys:
            messagebox.showwarning("没有勾选", "请先勾选要备份的数据。")
            return

        default = os.path.join(
            os.path.expanduser("~"), "Desktop",
            f"{APP_NAME}_数据_{datetime.now().strftime('%Y%m%d_%H%M')}.zip")
        path = filedialog.asksaveasfilename(
            title="备份到", defaultextension=".zip",
            initialfile=os.path.basename(default),
            filetypes=[("ZIP 备份", "*.zip")])
        if not path:
            return
        try:
            res = make_backup(d, path, selected=keys)
        except Exception as e:
            messagebox.showerror("备份失败", str(e))
            return

        if res["missing"]:
            messagebox.showwarning(
                "部分数据缺失",
                "以下勾选的数据不存在，已跳过：\n" + "、".join(res["missing"]))

        m = res["manifest"]
        parts = []
        for t in m["tables"]:
            parts.append(f"{TABLE_LABELS[t]} {m['stats'].get(t, 0)}")
        for f in m["files"]:
            if f.endswith(".json"):
                parts.append(f)
            elif f == "logs/":
                parts.append("运行日志")
        messagebox.showinfo(
            "备份完成",
            f"已备份到：\n{path}\n\n" + "、".join(parts))

    def ask_restore_selection(mf, avail):
        """弹窗让用户勾选要恢复的数据。返回 key 集合，取消返回 None。"""
        win = tk.Toplevel(root)
        win.title("选择要恢复的数据")
        win.geometry("500x430")
        win.resizable(False, False)
        win.transient(root)
        win.grab_set()

        when = mf.get("created_at", "未知") if mf else "未知"
        tk.Label(win, text=f"备份时间：{when}", font=("微软雅黑", 10, "bold")
                 ).pack(anchor="w", padx=18, pady=(14, 2))
        tk.Label(win, text="勾选要恢复的项目，没勾的保持本机现状不动：",
                 font=("微软雅黑", 9), fg="#555").pack(anchor="w", padx=18)

        body = tk.Frame(win)
        body.pack(fill="both", expand=True, padx=18, pady=8)

        # 统计数字：新清单按表名，旧清单按展示名
        stats = {}
        if mf and isinstance(mf.get("stats"), dict):
            stats = mf["stats"]

        vars_ = {}
        for key, label, kind, target in ITEM_DEFS:
            if not avail.get(key):
                continue
            text = label
            if kind == "table":
                n = stats.get(target)
                if n is None:
                    n = stats.get(TABLE_LABELS.get(target, ""))
                if n is not None:
                    text = f"{label}　（{n} 条）"
            var = tk.BooleanVar(value=True)
            vars_[key] = var
            tk.Checkbutton(body, text=text, variable=var,
                           font=("微软雅黑", 10), anchor="w"
                           ).pack(fill="x", pady=3)

        result = {"sel": None}

        def _ok():
            result["sel"] = {k for k, v in vars_.items() if v.get()}
            win.destroy()

        def _cancel():
            win.destroy()

        foot = tk.Frame(win)
        foot.pack(fill="x", padx=18, pady=(2, 14))
        tk.Button(foot, text="恢 复", command=_ok,
                  font=("微软雅黑", 11, "bold"), bg="#2dd4bf", fg="white",
                  relief="flat", padx=26, pady=6).pack(side="left")
        tk.Button(foot, text="取 消", command=_cancel,
                  font=("微软雅黑", 10), bg="#374151", fg="white",
                  relief="flat", padx=20, pady=6).pack(side="left", padx=10)

        win.protocol("WM_DELETE_WINDOW", _cancel)
        root.wait_window(win)
        return result["sel"]

    def do_restore():
        path = filedialog.askopenfilename(
            title="选择备份文件", filetypes=[("ZIP 备份", "*.zip")])
        if not path:
            return

        mf = read_manifest(path)
        names = _zip_names(path)
        if not mf and not names:
            messagebox.showerror("恢复失败", "无法读取这个文件")
            return

        avail = manifest_available(mf, names)
        if not any(avail.values()):
            messagebox.showerror("恢复失败",
                                 "备份里没有找到可恢复的数据。")
            return

        if not mf and not messagebox.askyesno(
                "不是标准备份",
                "这个文件里没有备份清单，可能不是本工具生成的。\n仍要继续恢复吗？"):
            return

        sel_keys = ask_restore_selection(mf, avail)
        if not sel_keys:
            if sel_keys is not None:
                messagebox.showwarning("没有勾选", "请至少勾选一项要恢复的数据。")
            return

        labels = [l for k, l, _t, _d in ITEM_DEFS if k in sel_keys]
        if not messagebox.askyesno(
                "确认恢复",
                "即将恢复：\n" + "、".join(labels) +
                "\n\n所选数据会被备份里的内容覆盖"
                "（当前数据会先自动另存一份）。\n继续？"):
            return

        try:
            res = restore_backup(path, d, selected=sel_keys,
                                 backup_current=True)
        except Exception as e:
            messagebox.showerror("恢复失败", str(e))
            return

        if not res.get("ok"):
            messagebox.showerror("恢复失败", res.get("error", "未知错误"))
            return

        tip = "恢复完成：\n" + "、".join(res["restored"])
        if res.get("rollback"):
            tip += f"\n\n恢复前的旧数据已另存为：\n{res['rollback']}"

        key = check_key_after_restore(d)
        if not key.get("present"):
            tip += ("\n\nAPI Key 不随备份迁移（绑定 Windows 账户，"
                    "拷过去也用不了）。\n请到「AI 设置」重新填一次，"
                    "其余设置已带过来。")
        elif key.get("readable"):
            tip += "\n\nAPI Key：同机同账户，可正常解密。"
        else:
            clear_key(d)
            tip += ("\n\n已保存的 API Key 在本机解不开，已清空。"
                    "\n请到「AI 设置」重新填写。")

        messagebox.showinfo("恢复完成", tip)
        refresh()

    tk.Button(btns, text="备份数据", command=do_backup,
              font=("微软雅黑", 11, "bold"), bg="#2dd4bf", fg="white",
              relief="flat", padx=24, pady=8).pack(side="left", padx=(0, 12))
    tk.Button(btns, text="恢复数据", command=do_restore,
              font=("微软雅黑", 11), bg="#374151", fg="white",
              relief="flat", padx=24, pady=8).pack(side="left")
    tk.Button(btns, text="刷新", command=refresh,
              font=("微软雅黑", 10), padx=16, pady=8).pack(side="right")

    # ---- 说明 ----
    note = tk.LabelFrame(root, text=" 注意事项 ", padx=14, pady=8,
                         font=("微软雅黑", 10))
    note.pack(fill="x", padx=18, pady=(4, 14))
    tk.Label(
        note,
        text=("1. 备份/恢复前先关掉裂变工具，避免 SQLite 正在写入\n"
              "2. 只勾部分数据库内容时走逐表合并，没勾的表不会被覆盖\n"
              "3. 不要手工只复制 copywriting.db —— 数据在 -wal 文件里，"
              "只拷主库会丢内容\n"
              "4. API Key 绑定 Windows 账户，换机器后需重新填一次"
              "（部分恢复设置时本机已有的 Key 会保留）\n"
              "5. 数据目录与程序目录分开，覆盖/更新程序不会影响数据；"
              "换机器在本工具里恢复即可\n"
              "6. 本脚本复制到新机器后直接双击即可运行，不需要装任何库"),
        font=("微软雅黑", 9), fg="#555", justify="left", anchor="w",
    ).pack(anchor="w")

    root.mainloop()


if __name__ == "__main__":
    run_gui()
