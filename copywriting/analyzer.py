"""AI 文案拆解 —— 把一条爆款文案变成结构化字段。

容错是这里的重点：模型经常漏字段、把数组写成字符串、多包一层 data。
任何异常都不能让界面崩掉，缺的字段留空让用户手填。
"""

from copywriting.ai_client import AIClient

ANALYZE_FIELDS = (
    "title", "product", "copy_type", "mechanism", "style", "hook",
    "structure", "selling_points", "target_audience", "emotion_curve",
    "cta", "tags",
)

# 只用于人工复核展示，不写进 copies 表
REVIEW_FIELDS = ("typos", "risk_notes")

MAX_LEN = {
    "title": 40,
    "product": 60,
    "copy_type": 40,
    "mechanism": 40,
    "style": 40,
    "hook": 60,
    "structure": 500,
    "selling_points": 500,
    "target_audience": 200,
    "emotion_curve": 200,
    "cta": 200,
    "typos": 500,
    "risk_notes": 500,
}


def _clean(value, limit=None) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "、".join(str(x) for x in value)
    elif isinstance(value, dict):
        value = "、".join(f"{k}:{v}" for k, v in value.items())
    s = str(value).strip()
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    if limit and len(s) > limit:
        s = s[:limit].rstrip() + "…"
    return s


def normalize_result(obj: dict) -> dict:
    """把模型返回的任意结构规整成 copies 表能吃的字段。"""
    if not isinstance(obj, dict):
        return {}

    # 有些模型会多包一层
    for key in ("data", "result", "output", "文案拆解"):
        if key in obj and isinstance(obj[key], dict) and len(obj) <= 3:
            obj = obj[key]
            break

    out = {}
    for f in ANALYZE_FIELDS + REVIEW_FIELDS:
        out[f] = _clean(obj.get(f, ""), MAX_LEN.get(f))

    # tags 特判：数组 → 逗号串
    tags = obj.get("tags", "")
    if isinstance(tags, (list, tuple)):
        tags = ",".join(_clean(t) for t in tags if _clean(t))
    out["tags"] = _clean(tags, 300)

    # 错别字/风险提示：数组 → 换行串
    for f in REVIEW_FIELDS:
        v = obj.get(f, "")
        if isinstance(v, (list, tuple)):
            out[f] = "\n".join(_clean(x, 120) for x in v if _clean(x))
        else:
            out[f] = _clean(v, MAX_LEN.get(f))

    # product 为 unknown / 未知 / 无 视为未识别
    if out["product"].lower() in ("unknown", "未知", "无", "none", "null", "n/a"):
        out["product"] = ""

    return out


def analyze_copy(client: AIClient, content: str, *, known_product="",
                 prompt_manager=None, prompt_id=None, temperature=0.3) -> dict:
    """调用 AI 拆解一条文案，返回规整后的字段字典。

    失败时抛 AIError，由界面层捕获展示。
    """
    content = (content or "").strip()
    if not content:
        raise ValueError("文案内容为空，无法拆解")
    if len(content) > 8000:
        content = content[:8000]

    if prompt_manager is not None:
        if prompt_id:
            system, user = prompt_manager.render(
                prompt_id, product=known_product or "", copy_text=content
            )
        else:
            p = prompt_manager.get_default("analyze")
            if not p:
                raise ValueError("没有可用的拆解 Prompt，请到 Prompt 页面检查")
            system, user = prompt_manager.render(
                p["id"], product=known_product or "", copy_text=content
            )
    else:
        from copywriting.prompt_manager import (ANALYZE_SYSTEM, ANALYZE_TEMPLATE,
                                                PLACEHOLDER)
        system = ANALYZE_SYSTEM
        user = ANALYZE_TEMPLATE
        for m in PLACEHOLDER.finditer(user):
            user = user.replace(
                m.group(0),
                known_product or "" if m.group(1) == "product" else content
            )

    raw = client.chat_json(system, user, temperature=temperature)
    result = normalize_result(raw)

    # 已知产品优先，模型猜的不算数
    if known_product:
        result["product"] = known_product

    result["analyzed"] = 1
    return result


def extract_review(result: dict) -> dict:
    """取出 AI 给的错别字与风险提示，供界面展示，不入库。"""
    return {f: (result or {}).get(f, "") for f in REVIEW_FIELDS}


def merge_into_copy(result: dict, original: dict = None) -> dict:
    """把拆解结果合并成一份可直接 add_copy / update_copy 的数据。"""
    data = {}
    for f in ANALYZE_FIELDS:
        data[f] = result.get(f, "")
    data["analyzed"] = 1

    if original:
        for k in ("content", "title", "project", "source", "author", "platform"):
            if k in original:
                data[k] = original[k]
        # 拆解没出标题时，沿用原标题
        if not data.get("title") and original.get("title"):
            data["title"] = original["title"]

    return data
