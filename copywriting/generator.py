"""AI 仿写 —— 数据库检索 + Prompt 组装 + 生成 + 解析。

流程：
    条件 → pick_references 取 N 条参考 → render Prompt → AI → parse 多条结果
"""

import re
import time
from datetime import datetime

from . import analyzer
from .ai_client import AIClient
from .compliance import build_blocklist, load_words, scan, scan_typos
from .golden import build_block as build_golden_block
from .prompt_manager import mode_instruction

# 留空时的填充语：明确告诉模型这是自动档，由它自己判断
AUTO = "（未指定 —— 请你根据产品特性和创作需求，自行判断最合适的选择）"

SEP_PATTERN = re.compile(r"^\s*(?:-{3,}|={3,}|\*{3,}|#{3,})\s*$", re.M)
NUM_PATTERN = re.compile(r"^\s*(\d{1,2})\s*[.、．)）:：]\s*", re.M)


def build_references_block(copies: list) -> str:
    """把参考文案拼成给 AI 看的文本块。"""
    if not copies:
        return "（本次没有提供参考文案，请完全自由创作）"

    blocks = []
    for i, c in enumerate(copies, 1):
        lines = [f"--- 参考 {i} ---"]
        meta = []
        for key, label in (
            ("product", "产品"), ("scope", "归属"), ("brand", "品牌"),
            ("copy_type", "类型"),
            ("mechanism", "机制"), ("style", "风格"), ("hook", "钩子"),
        ):
            if c.get(key):
                meta.append(f"{label}: {c[key]}")
        if meta:
            lines.append("[" + " | ".join(meta) + "]")
        if c.get("structure"):
            lines.append(f"结构: {c['structure']}")
        lines.append(c.get("content", ""))
        blocks.append("\n".join(lines))

    return "\n\n".join(blocks)


def build_product_facts_block(db, product: str) -> str:
    """把产品资料拼成给 AI 看的文本块。

    跨产品仿写能不能成立，全看这一段：
    参考文案是别的产品时，只有这里给出的事实能盖住参考里的配料 / 规格 / 赠品 / 价格。
    """
    name = (product or "").strip()
    p = db.get_product_by_name(name) if name else {}

    if not p:
        return (
            f"【产品事实】（产品资料页里没有「{name or '未指定产品'}」的档案）\n"
            "本次没有产品事实可以依据。请只写通用的、任何同类产品都成立的说法。\n"
            "配料、规格、包装形态、价格、赠品、活动 —— 这些一律不许写，\n"
            "宁可整句不提，也不许自己编一个出来。\n"
        )

    rows = [
        ("产品名", p.get("name")),
        ("也可以叫", p.get("aliases")),
        ("品牌", p.get("brand")),
        ("包装形态", p.get("pack_form")),
        ("规格", p.get("spec")),
        ("配料", p.get("ingredients")),
        ("卖点", p.get("selling_points")),
        ("目标人群", p.get("audience")),
    ]
    body = "\n".join(f"- {k}：{v}" for k, v in rows if (v or "").strip())

    lines = [
        "【产品事实】—— 这是硬约束，优先级高于参考文案，也高于创作需求。",
        body,
        "",
        "怎么用这几条事实：",
        "1. 上面写了的，照它写。上面没写的（尤其是配料、价格、赠品、活动），一个字都不许写。",
        "   没写配料就别一个一个报配料名，用「好几种谷物食材」这类概括说法代替。",
        "2. 如果参考文案是别的产品，它里面的配料、规格、包装形态、价格、赠品",
        "   一律不许带到本次文案里 —— 只学它的开头写法、段落顺序和说话调子。",
        "3. 产品名的全称和简称都行，怎么顺口怎么来，同一条里换着叫也行；",
        "   但不许出现上面没列过的别的品牌名、别的产品名。",
    ]
    if (p.get("forbid") or "").strip():
        lines += ["", "本品禁止出现的写法（违反即废稿）：", p["forbid"].strip()]

    return "\n".join(lines) + "\n"


def parse_multi_results(text: str) -> list:
    """把 AI 输出切成多条文案。

    支持三种格式：
        1. 单独一行 --- / === 分隔
        2. 1. 2. 3. 或 1、2、3、 编号
        3. 单条整段返回
    """
    if not text:
        return []

    s = text.strip()
    # 去掉可能的代码块围栏
    fence = re.search(r"```(?:text|txt)?\s*(.*?)```", s, re.S)
    if fence:
        s = fence.group(1).strip()

    # 优先按分隔线切
    if SEP_PATTERN.search(s):
        parts = [p.strip() for p in SEP_PATTERN.split(s)]
        parts = [p for p in parts if p]
        if len(parts) >= 2:
            return [_strip_heading(p) for p in parts]

    # 其次按编号切。只认 1,2,3... 连续递增的序号，
    # 避免把正文里列举的「3. 用法」误当成第二条文案
    seq, expect = [], 1
    for m in NUM_PATTERN.finditer(s):
        try:
            v = int(m.group(1))
        except ValueError:
            continue
        if v == expect:
            seq.append(m)
            expect += 1

    if len(seq) >= 2 and seq[0].start() < 5:
        parts = []
        for i, m in enumerate(seq):
            end = seq[i + 1].start() if i + 1 < len(seq) else len(s)
            chunk = s[m.end():end].strip()
            if chunk:
                parts.append(_strip_heading(chunk))
        if len(parts) >= 2:
            return parts

    return [_strip_heading(s)]


def _strip_heading(text: str) -> str:
    """去掉"文案一：""第一条："这类模型自己加的标题行。"""
    lines = text.split("\n")
    while lines:
        first = lines[0].strip()
        if not first:
            lines.pop(0)
            continue
        if re.match(r"^(文案|版本|方案|第)\s*[一二三四五六七八九十\d]+\s*[:：、.]?\s*$", first):
            lines.pop(0)
            continue
        if re.match(r"^(文案|版本|方案)\s*[一二三四五六七八九十\d]+\s*[:：]", first):
            lines[0] = re.sub(
                r"^(文案|版本|方案)\s*[一二三四五六七八九十\d]+\s*[:：]\s*", "", first
            )
        break
    return "\n".join(lines).strip()


def build_risk_words(db=None, enabled=True, levels=("high", "medium")) -> str:
    """生成禁用词清单 + 推荐替代对照。

    关闭合规时返回空串，模板里那一段会变成空白。
    对照表让 AI 源头就知道该换成什么说法，而不是只被禁止。
    """
    if not enabled:
        return "（本次未启用合规词库）"
    from .compliance import build_replacement_block
    block = build_blocklist(db=db, levels=levels)
    repl = build_replacement_block(db=db, levels=levels)
    if repl and repl != "（无）":
        return f"{block}\n推荐替代对照（优先直接用右边的说法改写）：\n{repl}"
    return block


def generate_copies(client, pm, db, *, requirement="", product="", project="",
                    copy_type="", mechanism="", platform="", ref_count=5,
                    mode="structure_rhythm", count=3, prompt_id=None,
                    compliance=True, golden_count=0, scope=None,
                    ref_ids=None, current_deal="") -> dict:
    """执行一次 AI 仿写。

    project / product 的区别（对应界面上拆开的两组参数）：
        project  参考范围 —— 决定从库里哪些文案中挑参考
        product  输出方向 —— 写进 Prompt，决定这条文案是给哪个产品写的。
                 没单独填 project 时用 product 兜底做参考范围

    ref_ids：指定「只以这几条为参考」（文案库「仿写这条」按钮）。
        给了它就完全绕过自动挑选，ref_count 也不再起作用。

    current_deal：本期机制（价格 / 赠品 / 活动）。每期都会变，所以不进模板、
        每次生成时由界面传进来。留空时塞一句「一律不许提」，
        防止模型照着参考文案的骨架自己编一个赠品或价格。

    返回：
        {
          "results": [文案1, 文案2, ...],
          "refs":    [参考文案 dict, ...],
          "usage":   {"tokens_in": n, "tokens_out": n, "model": str},
          "elapsed_ms": int,
          "prompt_id": int,
          "rendered": {"system": str, "user": str},
        }
    """
    count = max(1, min(10, int(count or 3)))
    ref_count = max(0, min(20, int(ref_count or 0)))

    refs = []
    if ref_ids:
        # 单条仿写：参考就是用户点的那条，不掺别的
        refs = db.get_references_by_ids(ref_ids)
    elif ref_count > 0:
        refs = db.pick_references(
            project=project or product, copy_type=copy_type,
            mechanism=mechanism, platform=platform,
            scope=scope, limit=ref_count,
        )

    pid = prompt_id
    if not pid:
        default = pm.get_default("generate")
        if not default:
            raise ValueError("没有可用的生成 Prompt，请到 Prompt 页面检查")
        pid = default["id"]

    system, user = pm.render(
        pid,
        product=product or AUTO,
        product_facts=build_product_facts_block(db, product),
        current_deal=(current_deal or "").strip()
        or "（本期没有价格 / 赠品 / 活动，一律不许提）",
        copy_type=copy_type or AUTO,
        platform=platform or AUTO,
        mechanism=mechanism or AUTO,
        requirement=requirement or "（无特殊要求，按产品与机制自由发挥）",
        mode_instruction=mode_instruction(mode),
        references=build_references_block(refs),
        count=count,
        risk_words=build_risk_words(db, enabled=compliance),
        golden_phrases=build_golden_block(db, golden_count) if golden_count
        else "（本次不附带金句）",
        today=datetime.now().strftime("%Y-%m-%d"),
    )

    t0 = time.time()
    text, usage = client.chat_with_usage(
        system, user, temperature=client.temperature, max_tokens=client.max_tokens
    )
    elapsed = int((time.time() - t0) * 1000)

    # 仅在 AI 成功返回后再累加参考文案引用次数，避免失败/超时虚增计数
    if refs:
        try:
            db.bump_use_count([r["id"] for r in refs if r.get("id") is not None])
        except Exception:
            pass

    results = parse_multi_results(text)

    # 生成后本地扫描：AI 不一定听话，本地再兜一道
    checks = []
    if compliance:
        words = load_words(db)
        for i, one in enumerate(results, 1):
            hits = scan(one, words)
            typos = scan_typos(one)
            if hits or typos:
                checks.append({"index": i, "hits": hits, "typos": typos})
    else:
        words = None

    return {
        "results": results,
        "refs": refs,
        "usage": usage,
        "elapsed_ms": elapsed,
        "prompt_id": pid,
        "rendered": {"system": system, "user": user},
        "raw": text,
        "compliance": {
            "enabled": bool(compliance),
            "checks": checks,
            "clean": not checks,
        },
    }


def analyze_and_prepare(client, pm, db, content, *, known_product="",
                        prompt_id=None) -> dict:
    """拆解一条文案，返回合并好的入库数据（供界面确认后保存）。"""
    result = analyzer.analyze_copy(
        client, content, known_product=known_product,
        prompt_manager=pm, prompt_id=prompt_id,
    )
    return analyzer.merge_into_copy(
        result, {"content": content, "product": known_product}
    )
