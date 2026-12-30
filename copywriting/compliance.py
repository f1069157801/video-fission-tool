"""合规检测：违规高风险词 + 常见错别字。

分三层防御：
    1. 生成前 —— 把高危词注入 Prompt，让 AI 从源头避开
    2. 生成后 —— 本地扫描，命中即标注，不等平台审核
    3. 入库时 —— 顺带做错别字检查，避免口播稿念错字

词库分级：
    high    高危：广告法禁用 / 平台必拒，必须避免
    medium  中危：容易触发人工复审，尽量替换
    low     低危：仅提示，按场景判断

用户自定义词存在 settings 表的 compliance.words（JSON），
结构：{"high": [], "medium": [], "allow": []}，allow 为白名单。
"""

import json
import re

LEVEL_LABELS = {"high": "高危", "medium": "中危", "low": "低危"}
LEVEL_ORDER = {"high": 0, "medium": 1, "low": 2}

CUSTOM_KEY = "compliance.words"

# =========================================================
# 内置词库
# =========================================================

BUILTIN_RISK = {
    "极限词": {
        "level": "high",
        "words": [
            "第一", "唯一", "首个", "最好", "最佳", "最优", "最强", "最高级",
            "最低价", "最便宜", "最省钱", "顶级", "极品", "极致", "绝无仅有",
            "史无前例", "前无古人", "全国第一", "全网第一", "行业第一",
            "销量第一", "排名第一", "独一无二", "无人能及", "空前绝后",
            "No.1", "NO.1", "TOP1", "Top1", "天花板", "天花板级",
        ],
    },
    "医疗功效": {
        "level": "high",
        "words": [
            "治疗", "疗效", "治愈", "根治", "痊愈", "抗癌", "消炎", "杀菌",
            "排毒", "瘦身", "减肥", "燃脂", "祛痘", "祛斑", "美白", "丰胸",
            "壮阳", "延年益寿", "包治百病", "药到病除", "无副作用",
            "医用", "药用", "处方", "特效",
            "脱发", "防脱", "生发", "生发乌发",
        ],
    },
    "虚假承诺": {
        "level": "high",
        "words": [
            "包治", "无效退款", "百分之百", "百分百", "一定能", "保证能",
            "绝对能", "绝对有效", "永久", "终身", "彻底解决", "永不反弹",
            "一次解决", "立竿见影", "马上见效", "当天见效", "包好", "包会",
            "不成功退全款",
        ],
    },
    "站外引流": {
        "level": "high",
        "words": [
            "加微信", "加V", "加v", "微信号", "加QQ", "QQ群", "扫码加",
            "私聊", "私我", "私信我", "站外", "淘宝搜", "京东搜",
            "拼多多搜", "添加客服",
        ],
    },
    "迷信低俗": {
        "level": "high",
        "words": [
            "风水", "转运", "辟邪", "招财", "旺夫", "克夫", "改命",
            "算命", "保佑",
        ],
    },
    "紧迫诱导": {
        "level": "medium",
        "words": [
            "最后一天", "仅剩", "仅此一天", "秒杀", "抢光了", "倒计时",
            "手慢无", "不买就没了", "错过再等一年", "清仓", "亏本清仓",
            "老板跑路", "厂家倒闭",
        ],
    },
    "数据无依据": {
        "level": "medium",
        "words": [
            "销量领先", "销量冠军", "万人好评", "百万用户", "用户突破",
            "回头客", "复购率第一", "口碑第一", "全网销量", "畅销全球",
        ],
    },
    "绝对化用语": {
        "level": "medium",
        "words": [
            "绝对", "百分百", "一定", "肯定能", "万无一失", "零风险",
            "完全无害", "所有人都能", "任何人都可以",
        ],
    },
}

# 高危词替换建议（帮助文案改写而不是干瞪眼）。
# 每个禁用词给多个替代：先是稳妥的合规说法，再是口语 / 网络说法。
# 自定义替换存在 settings 表 compliance.replacements（每行「词->替1/替2」），
# 与内置表合并，自定义优先。
CUSTOM_REPL_KEY = "compliance.replacements"

RISK_SUGGEST = {
    # ---- 极限词 ----
    "第一": "领先 / 靠前 / 很能打",
    "唯一": "少见 / 很难碰到",
    "首个": "罕见 / 新尝试",
    "最好": "更适合 / 更顺手",
    "最佳": "更合适",
    "最优": "更划算",
    "最强": "够用 / 够猛",
    "顶级": "用料扎实 / 高配",
    "极品": "用心之作",
    "极致": "到位 / 讲究",
    "天花板": "很能打 / 硬核",
    "独一无二": "少见 / 有个性",
    "绝无仅有": "少见",
    "史无前例": "罕见",
    "前无古人": "少见",
    "空前绝后": "少见",
    "无人能及": "表现靠前",
    "销量第一": "库存走得快 / 很多人回购",
    "排名第一": "表现靠前",
    # ---- 医疗功效 ----
    "治疗": "改善 / 调理 / 养护",
    "疗效": "使用感受 / 效果反馈",
    "治愈": "缓解 / 舒缓",
    "根治": "长期调理 / 慢慢改善",
    "痊愈": "恢复 / 好转",
    "消炎": "舒缓 / 温和呵护",
    "杀菌": "清洁 / 洁净",
    "排毒": "代谢顺畅 / 轻盈感",
    "瘦身": "塑形 / 显瘦",
    "减肥": "体重管理 / 塑形 / 掉秤",
    "燃脂": "代谢支持 / 活力加成",
    "祛痘": "肌肤稳定 / 平滑",
    "祛斑": "均匀肤色 / 提亮",
    "美白": "提亮 / 透亮",
    "丰胸": "曲线管理",
    "壮阳": "精力管理",
    "延年益寿": "长期状态在线",
    "包治百病": "日常养护",
    "药到病除": "坚持调理 / 慢慢养",
    "无副作用": "温和 / 成分干净",
    "医用": "专研配方 / 实验室同源",
    "药用": "成分党 / 专门配方",
    "特效": "特色 / 看点",
    "脱发": "掉发多 / 发量烦恼 / 发际线焦虑",
    "防脱": "发量养护 / 减少掉发顾虑",
    "生发": "蓬松感 / 显发量",
    # ---- 虚假承诺 ----
    "包治": "坚持调理",
    "百分之百": "大多数情况下",
    "百分百": "大多数情况下",
    "一定能": "大概率能",
    "保证能": "通常能",
    "绝对能": "基本能",
    "绝对有效": "通常有效果",
    "永久": "很长时间 / 长期",
    "终身": "长期",
    "彻底解决": "慢慢改善 / 逐步改善",
    "永不反弹": "坚持是关键",
    "一次解决": "分步骤来",
    "立竿见影": "坚持用感受变化",
    "马上见效": "用几天感受下",
    "当天见效": "头几天留意变化",
    "包好": "值得试试",
    "包会": "容易上手",
    # ---- 紧迫诱导 ----
    "最后一天": "活动到本周日",
    "仅剩": "库存不多",
    "秒杀": "限时活动",
    "抢光了": "库存紧张",
    "倒计时": "活动进行中",
    "手慢无": "先到先得",
    "清仓": "换季整理",
    "亏本清仓": "价格实惠",
    "老板跑路": "让利活动",
    "厂家倒闭": "厂家让利",
    "错过再等一年": "下次不知何时",
    # ---- 数据无依据 ----
    "销量领先": "很多人在用",
    "销量冠军": "走量快",
    "万人好评": "评论区都在聊",
    "百万用户": "口口相传 / 用户不少",
    "回头客": "常回购的人不少",
    "全网销量": "整体卖得动",
    "畅销全球": "各地都有人买",
    # ---- 绝对化用语 ----
    "绝对": "基本 / 通常",
    "一定": "大概率 / 多半",
    "万无一失": "稳妥",
    "零风险": "试试不亏",
    "完全无害": "温和",
    "所有人都能": "大多数人都行",
    "任何人都可以": "大多数人可以",
}

# 可以放心「一键替换」的子集：这些词整词性强，不会被嵌在
# 正常短语里（比如「第一」会嵌进「第一次」，就不能自动换）。
AUTO_SAFE_REPL = frozenset({
    "瘦身", "减肥", "燃脂", "美白", "祛痘", "祛斑", "排毒",
    "消炎", "杀菌", "治疗", "治愈", "根治", "痊愈", "疗效",
    "丰胸", "壮阳", "脱发", "防脱", "生发", "延年益寿",
    "包治百病", "药到病除", "无副作用", "立竿见影", "马上见效",
    "当天见效", "秒杀", "最后一天", "手慢无", "抢光了", "倒计时",
    "清仓", "亏本清仓", "老板跑路", "厂家倒闭", "万人好评",
    "百万用户", "畅销全球", "绝无仅有", "史无前例", "前无古人",
    "空前绝后", "无人能及", "天花板",
})

# =========================================================
# 常见错别字（口播稿最怕念错字）
# =========================================================

TYPO_MAP = {
    "在次": "再次", "即然": "既然", "既使": "即使", "做为": "作为",
    "部份": "部分", "登陆": "登录", "帐户": "账户", "按装": "安装",
    "甘败下风": "甘拜下风", "自抱自弃": "自暴自弃", "针贬": "针砭",
    "泊来品": "舶来品", "脉博": "脉搏", "松驰": "松弛",
    "一愁莫展": "一筹莫展", "穿流不息": "川流不息", "精萃": "精粹",
    "重迭": "重叠", "渡假村": "度假村", "防碍": "妨碍",
    "幅射": "辐射", "一幅对联": "一副对联", "天翻地复": "天翻地覆",
    "言简意骇": "言简意赅", "气慨": "气概", "一股作气": "一鼓作气",
    "悬梁刺骨": "悬梁刺股", "粗旷": "粗犷", "食不裹腹": "食不果腹",
    "震憾": "震撼", "凑和": "凑合", "侯车室": "候车室",
    "迫不急待": "迫不及待", "一如继往": "一如既往", "草管人命": "草菅人命",
    "娇揉造作": "矫揉造作", "挖墙角": "挖墙脚", "一诺千斤": "一诺千金",
    "不径而走": "不胫而走", "峻工": "竣工", "不落巢臼": "不落窠臼",
    "烩炙人口": "脍炙人口", "打腊": "打蜡", "死皮癞脸": "死皮赖脸",
    "兰天白云": "蓝天白云", "鼎立相助": "鼎力相助", "再接再励": "再接再厉",
    "老俩口": "老两口", "黄梁美梦": "黄粱美梦", "了望": "瞭望",
    "水笼头": "水龙头", "杀戳": "杀戮", "痉孪": "痉挛",
    "美仑美奂": "美轮美奂", "罗唆": "啰嗦", "蛛丝蚂迹": "蛛丝马迹",
    "萎糜不振": "萎靡不振", "沉缅": "沉湎", "名信片": "明信片",
    "默守成规": "墨守成规", "大姆指": "大拇指", "沤心沥血": "呕心沥血",
    "凭添": "平添", "出奇不意": "出其不意", "修茸": "修葺",
    "亲睐": "青睐", "入场卷": "入场券", "声名雀起": "声名鹊起",
    "欣尝": "欣赏", "谈笑风声": "谈笑风生", "人情事故": "人情世故",
    "有持无恐": "有恃无恐", "追朔": "追溯", "鬼鬼崇崇": "鬼鬼祟祟",
    "金榜提名": "金榜题名", "走头无路": "走投无路", "趋之若骛": "趋之若鹜",
    "迁徒": "迁徙", "洁白无暇": "洁白无瑕", "渲泄": "宣泄",
    "寒喧": "寒暄", "弦律": "旋律", "膺品": "赝品",
    "不能自己": "不能自已", "尤如": "犹如", "竭泽而鱼": "竭泽而渔",
    "滥芋充数": "滥竽充数", "世外桃园": "世外桃源", "脏款": "赃款",
    "蜇伏": "蛰伏", "装祯": "装帧", "坐阵": "坐镇",
    "旁证博引": "旁征博引", "灸手可热": "炙手可热", "姿意妄为": "恣意妄为",
    "一股脑": "一股脑儿", "不醒人事": "不省人事", "不假思索": "不假思索",
    "反应情况": "反映情况", "反应意见": "反映意见",
}

# 易混同音/近音字对 —— 不自动改，只提示人工确认
HOMOPHONE_PAIRS = [
    ("在", "再"), ("做", "作"), ("副", "幅"), ("长", "常"),
    ("应", "因"), ("须", "需"), ("即", "既"), ("度", "渡"),
    ("哪", "那"), ("他", "她"), ("采", "彩"), ("汇", "会"),
    ("连", "联"), ("文", "纹"), ("值", "植"), ("震", "振"),
]


# =========================================================
# 词库加载
# =========================================================

def default_custom() -> dict:
    return {"high": [], "medium": [], "allow": []}


def load_custom(db) -> dict:
    if db is None:
        return default_custom()
    try:
        raw = db.get_setting(CUSTOM_KEY, "")
        if not raw:
            return default_custom()
        obj = json.loads(raw)
        out = default_custom()
        for k in out:
            v = obj.get(k, [])
            if isinstance(v, list):
                out[k] = [str(x).strip() for x in v if str(x).strip()]
        return out
    except Exception:
        return default_custom()


def save_custom(db, data: dict) -> None:
    if db is None:
        return
    clean = default_custom()
    for k in clean:
        v = data.get(k, [])
        if isinstance(v, str):
            v = [x.strip() for x in re.split(r"[,，\n]", v) if x.strip()]
        clean[k] = [str(x).strip() for x in v if str(x).strip()]
    db.set_setting(CUSTOM_KEY, json.dumps(clean, ensure_ascii=False))


# =========================================================
# 替换建议（内置 + 自定义）
# =========================================================

def parse_replacement_lines(text: str) -> list:
    """把「词->替1/替2」按行解析成 [(word, suggest), ...]。

    分隔符宽松：-> / → / => / = / ： 都认；替代项之间用 / 或 、 分隔。
    """
    out = []
    if not text:
        return out
    for line in re.split(r"[\n;；]", text):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = TYPO_SPLIT.split(s, maxsplit=1)
        if len(parts) != 2:
            continue
        w = parts[0].strip()
        r = parts[1].strip()
        # 统一替代项分隔符为 " / "
        r = " / ".join(
            x.strip() for x in re.split(r"[/、|]", r) if x.strip())
        if w and r and w != r:
            out.append((w, r))
    return out


def load_custom_replacements(db) -> dict:
    """读用户自定义替换表，返回 {word: suggest}。"""
    if db is None:
        return {}
    try:
        raw = db.get_setting(CUSTOM_REPL_KEY, "")
        if not raw:
            return {}
        return {w: r for w, r in parse_replacement_lines(raw)}
    except Exception:
        return {}


def save_custom_replacements(db, text: str) -> None:
    if db is None:
        return
    lines = []
    for w, r in parse_replacement_lines(text):
        lines.append(f"{w}->{r.replace(' / ', '/')}")
    db.set_setting(CUSTOM_REPL_KEY, "\n".join(lines))


def load_replacements(db=None) -> dict:
    """合并内置 + 自定义替换表（自定义优先），返回 {word: suggest}。"""
    out = dict(RISK_SUGGEST)
    try:
        out.update(load_custom_replacements(db))
    except Exception:
        pass
    return out


def build_replacement_block(words: dict = None, db=None,
                            levels=("high", "medium"), max_n=80) -> str:
    """给 Prompt 用的「禁用词 → 推荐替代」对照段。

    排序：高危词优先（它们最不能出现），同级里长词优先（信息量大）。
    """
    if words is None:
        words = load_words(db)
    repl = load_replacements(db)

    # 只列实际生效的禁用词里有替代的
    active = []
    for lvl in levels:
        for w, _cat in words.get(lvl, []):
            if w in repl:
                active.append((w, lvl))
    seen = set()
    lines = []
    for w, _lvl in sorted(active, key=lambda x: (LEVEL_ORDER.get(x[1], 9),
                                                 -len(x[0]))):
        if w in seen:
            continue
        seen.add(w)
        # Prompt 里紧凑一点，用「；」分隔替代项
        lines.append(f"{w} → {repl[w].replace(' / ', '；')}")
        if len(lines) >= max_n:
            break
    if not lines:
        return "（无）"
    return "\n".join(lines)


def load_words(db=None) -> dict:
    """合并内置词库与用户自定义词，返回 {level: [(word, category), ...]}。"""
    custom = load_custom(db)
    allow = set(custom.get("allow", []))

    out = {"high": [], "medium": [], "low": []}

    for cat, block in BUILTIN_RISK.items():
        lvl = block.get("level", "medium")
        for w in block.get("words", []):
            if w and w not in allow:
                out[lvl].append((w, cat))

    for lvl in ("high", "medium"):
        for w in custom.get(lvl, []):
            if w and w not in allow:
                out[lvl].append((w, "自定义"))

    # 去重，长词优先（避免短词把长词切开）
    for lvl in out:
        seen, uniq = set(), []
        for w, c in sorted(out[lvl], key=lambda x: -len(x[0])):
            if w in seen:
                continue
            seen.add(w)
            uniq.append((w, c))
        out[lvl] = uniq

    return out


# =========================================================
# 扫描
# =========================================================

def scan(text: str, words: dict = None, db=None) -> list:
    """扫描违规词。

    返回 [{"word", "level", "level_label", "category", "start", "context", "suggest"}]
    """
    if not text:
        return []
    if words is None:
        words = load_words(db)
    repl = load_replacements(db)

    hits = []
    for lvl in ("high", "medium", "low"):
        for word, cat in words.get(lvl, []):
            if not word:
                continue
            start = 0
            while True:
                idx = text.find(word, start)
                if idx < 0:
                    break
                ctx_l = max(0, idx - 8)
                ctx_r = min(len(text), idx + len(word) + 8)
                hits.append({
                    "word": word,
                    "level": lvl,
                    "level_label": LEVEL_LABELS[lvl],
                    "category": cat,
                    "start": idx,
                    "context": text[ctx_l:ctx_r],
                    "suggest": repl.get(word, ""),
                })
                start = idx + len(word)

    hits.sort(key=lambda h: (h["start"], LEVEL_ORDER[h["level"]]))
    return hits


def summarize(hits: list) -> dict:
    """按级别汇总命中数。"""
    out = {"high": 0, "medium": 0, "low": 0, "total": len(hits), "words": []}
    for h in hits:
        out[h["level"]] += 1
        if h["word"] not in out["words"]:
            out["words"].append(h["word"])
    return out


def scan_typos(text: str) -> list:
    """错别字检查，返回 [{"wrong", "right", "start", "context"}]。"""
    if not text:
        return []

    hits = []
    for wrong, right in sorted(TYPO_MAP.items(), key=lambda x: -len(x[0])):
        start = 0
        while True:
            idx = text.find(wrong, start)
            if idx < 0:
                break
            ctx_l = max(0, idx - 8)
            ctx_r = min(len(text), idx + len(wrong) + 8)
            hits.append({
                "wrong": wrong,
                "right": right,
                "start": idx,
                "context": text[ctx_l:ctx_r],
            })
            start = idx + len(wrong)

    hits.sort(key=lambda h: h["start"])
    return hits


TYPO_SPLIT = re.compile(r"\s*(?:->|→|=>|=|:|：)\s*")


def parse_typo_pairs(items) -> list:
    """把 AI 给的 ["错词->正词", ...] 解析成 [(wrong, right), ...]。"""
    out = []
    if not items:
        return out
    if isinstance(items, str):
        items = [x for x in re.split(r"[\n,，;；]", items) if x.strip()]

    for it in items:
        s = str(it).strip()
        if not s:
            continue
        parts = TYPO_SPLIT.split(s, maxsplit=1)
        if len(parts) == 2:
            w = parts[0].strip()
            r = parts[1].strip()
            if w and r and w != r:
                out.append((w, r))
    return out


def collect_fixes(text: str, local_hits=None, ai_typos=None) -> list:
    """汇总本地词典 + AI 复核的纠正项，只保留文本里真实出现的。"""
    pairs = []
    for h in (local_hits or []):
        pairs.append((h["wrong"], h["right"]))
    pairs += parse_typo_pairs(ai_typos)

    seen, uniq = set(), []
    for w, r in sorted(pairs, key=lambda x: -len(x[0])):
        if w in seen:
            continue
        seen.add(w)
        uniq.append((w, r))

    body = text or ""
    return [(w, r) for w, r in uniq if w in body]


def apply_fixes(text: str, pairs) -> tuple:
    """应用纠正，返回 (纠正后的文本, [{"wrong","right","count"}])。

    不做任何聪明事，就是纯字符串替换，改了什么一目了然。
    """
    if not text or not pairs:
        return text, []

    out = text
    applied = []
    for w, r in pairs:
        n = out.count(w)
        if n:
            out = out.replace(w, r)
            applied.append({"wrong": w, "right": r, "count": n})
    return out, applied


def scan_homophones(text: str) -> list:
    """易混同音字提示（只提醒，不自动改）。"""
    if not text:
        return []
    out = []
    for a, b in HOMOPHONE_PAIRS:
        na = text.count(a)
        nb = text.count(b)
        if na or nb:
            out.append({"pair": (a, b), "counts": (na, nb)})
    return out


# =========================================================
# Prompt 注入
# =========================================================

def build_blocklist(words: dict = None, db=None,
                    levels=("high", "medium"), max_n=120) -> str:
    """给 Prompt 用的禁用词清单。"""
    if words is None:
        words = load_words(db)

    items = []
    for lvl in levels:
        for w, _cat in words.get(lvl, []):
            if w not in items:
                items.append(w)
            if len(items) >= max_n:
                break
        if len(items) >= max_n:
            break

    if not items:
        return "（无）"
    return "、".join(items)


COMPLIANCE_RULE = """合规红线（违反任何一条都不可用）：
1. 禁止使用上面列出的禁用词；对照表里给了推荐替代说法的，优先直接用替代说法改写
2. 不做绝对化承诺，不编造数据和权威背书
3. 不编造配料、赠品、价格、包装形态、产地、认证——资料里没写的宁可整句不提
4. 不出现医疗、疗效、治愈类表述，普通食品和日用品不能讲功效
5. 不引导站外交易或留下联系方式
6. 不用倒计时、最后一天之类的紧迫话术施压
7. 拿不准的表述宁可写得保守，也不要冒险"""

TYPO_RULE = """输出前自查：
1. 检查是否有错别字或同音字误用（例如在/再、做/作、即/既）
2. 标点统一用中文全角
3. 文案要能直接念出来，避免书面语"""


def build_risk_prompt(db=None, levels=("high", "medium")) -> str:
    return (
        f"【禁用词清单】\n{build_blocklist(db=db, levels=levels)}\n\n"
        f"【禁用词 → 推荐替代对照】\n"
        f"{build_replacement_block(db=db, levels=levels)}\n\n"
        f"{COMPLIANCE_RULE}"
    )
