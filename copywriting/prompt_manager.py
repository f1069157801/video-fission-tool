"""Prompt 模板管理。

内置模板首次启动时写入数据库（is_builtin=1，不可删除但可编辑）。

⚠️ 渲染必须用 str.replace，不能用 str.format：
    模板里有大量 JSON 示例的花括号，format() 会直接炸。

内置模板版本史：
    v3  参考仿写 / 自由创作 / 参考仿写·产品事实版
    v4  2026-12-14：
        - 全部创作模板注入「说人话·去 AI 味」规则（提炼自 humanizer-zh）
        - 新增「换品复刻（只替换产品信息）」—— 保留原文结构与主体内容，
          只替换产品名 / 配料 / 卖点 / 机制（来自 2026-10 飞书台账仿写沉淀）
        - 新增「去 AI 味润色」—— 对已有文案做只改表达不改事实的润色
        - 参考仿写 / 自由创作补上 {product_facts} / {current_deal} / {today}
"""

import json
import re
from datetime import datetime

PLACEHOLDER = re.compile(r"\{(\w+)\}")

# =========================================================
# 内置模板
# =========================================================

from .compliance import COMPLIANCE_RULE, TYPO_RULE, build_blocklist
from .golden import GOLDEN_RULE

# 内置模板版本。改动内置模板内容时必须 +1，
# 用户改过的模板会被保留为「（用户版）」，不会被覆盖
BUILTIN_VERSION = 4

# ---------------------------------------------------------
# 说人话 · 去 AI 味规则块
#
# 提炼自本机 skill `humanizer-zh`（基于 blader/humanizer 与 Humanizer-zh PR 39），
# 只保留对口播带货文案有用的表达层规则，不引入「AI 率检测」那套东西。
# 单独成块，方便所有创作模板复用，也方便以后单独调整。
# ---------------------------------------------------------
HUMANIZE_RULE = """【说人话 · 去 AI 味】
- 用主播日常会说的口语，不要书面词和公关腔：赋能、助力、解锁、焕新、匠心、臻选、尽享、全方位、多维度、闭环、打造、彰显、不容错过，一律换成具体白话
- 不要对仗排比和硬凑三段式（「不仅…更是…」「既是…也是…」「第一…第二…第三…」），不要每句一样长，长短句错开
- 不要套话开头结尾（「随着…的发展」「在这个…的时代」「总而言之」「相信你一定会爱上」），直接用具体场景、具体好处或具体行动开场/收尾
- 少用书面连接词（首先 / 其次 / 此外 / 与此同时 / 值得注意的是 / 不仅如此），口语里能省就省
- 少用破折号、省略号堆叠停顿；少用"真的真的""非常非常"和同义形容词连堆（健康又营养又美味）
- 不要假对比、伪金句腔（没有真对比就别写「不是…而是…」），不要强行升华喊口号
- 保留事实、数字、产品名、配料、机制不变；同音错字顺手改对（在/再、做/作、即/既）
- 中文用全角标点，不要在句中夹半角逗号、英文括号"""


# ---------------------------------------------------------
# 1) 爆款拆解
# ---------------------------------------------------------

ANALYZE_SYSTEM = """你是一名资深短视频广告文案拆解专家，深耕抖音 / 快手信息流带货领域。

你的任务：把一条爆款文案拆解成可复用的结构化要素，供后续 AI 仿写时检索使用。

严格要求：
1. 只输出一个 JSON 对象，不要输出任何解释文字，不要加代码块围栏
2. 所有字段值使用简体中文
3. 判断不了的字段填空字符串 ""，不要编造；数组字段没有内容就填空数组 []
4. structure 是核心字段：按原文实际段落顺序，每段写成「段落功能（原文关键短语）」，段与段之间用 → 连接
5. 只描述这一条文案本身，不要把别的文案或常识补进来
6. tags 用能检索到同类文案的词（品类、人群、场景、卖点、机制）
7. 文案里的品牌名、产品名、具体配料、价格、赠品、节气/节日、对标物（拿什么做对比）必须如实写进对应字段，不要省略"""

ANALYZE_TEMPLATE = """请拆解下面这条文案。

【已知产品】{product}
【文案正文】
{copy_text}

只输出 JSON，字段如下：
{
  "title": "给这条文案起一个 8 字以内的标题（概括卖点或场景）",
  "product": "产品名。已知产品为空时，尽量从正文推断；推断不出填 unknown",
  "copy_type": "文案类型，如：信息流口播 / 种草 / 促销 / 剧情 / 测评 / 口播科普",
  "mechanism": "核心机制 + 具体机制内容。如：价格递进（两盒五十多，送试喝装）/ 福利（买一送一）/ 痛点 / 对比 / 反转；有价格、赠品、活动都写在这里",
  "style": "语言风格，如：口语 / 强促销 / 温情 / 专业 / 夸张",
  "hook": "前3秒钩子类型 + 原句大意，如：时令开场（入秋以后天就凉了）/ 人群点名 / 场景吐槽 / 提问 / 对比反差 / 价格冲突 / 反常识 / 利益前置",
  "structure": "结构链，用 → 连接，每段写成「段落功能（原文关键短语）」。例：时令开场（入秋转凉）→ 早餐禁忌（别空腹喝冷的）→ 正向主张（每天一杯热的）→ 认知钩子（比牛奶好）→ 选购标准（配料表干净）→ 产品+回购背书 → 原料列举 → 口感质地 → 营养卖点 → 机制（价格/赠品）→ 品牌信任+CTA",
  "selling_points": "只写原文明确讲到的卖点，多个用 、 分隔；不要替它补充原文没有的卖点",
  "target_audience": "目标人群描述（原文点名的或明显指向的）",
  "emotion_curve": "情绪曲线，如：焦虑 → 惊喜 → 冲动",
  "cta": "结尾行动号召，尽量引用原句",
  "tags": ["3到6个标签，如：早餐 / 冲饮 / 性价比 / 送礼 / 秋冬"],
  "typos": ["原文里的错别字或同音字误用，每项写成「错词->正词」；没有就空数组"],
  "risk_notes": ["原文里可能触发平台审核的表述（功效、绝对化、紧迫话术、拉踩对比等），简要说明风险点；没有就空数组"]
}"""


# ---------------------------------------------------------
# 2) 参考仿写（默认）
# ---------------------------------------------------------

GENERATE_SYSTEM = """你是一名顶级短视频带货文案写手，擅长把已验证的爆款结构迁移到新产品上。

铁律：
1. 学「结构和机制」，绝不照抄原句，绝不出现参考文案里的专有名词和具体数字（别的产品名、品牌、配料、价格、赠品、规格、产地）
2. 产品信息只认【产品事实】和【本期机制】：没写的宁可整句不提，绝不许自己编（尤其是配料、赠品、价格、产地、营养数值）
3. 参考文案的对标物（拿什么做对比）要跟着本次产品换，不要照搬原文的对比逻辑
4. 参考文案只用来学：开头的钩子类型、段落顺序与每段作用、说话的节奏和调子、结尾收尾方式
5. 输出必须是可以直接口播的中文文案，不要写解释、不要写分析、不要加"文案一"这类多余前缀
6. 每条文案之间用单独一行 --- 分隔
7. 不要输出 JSON，直接输出文案正文

今天日期：{today}（用于核对时令词，过期的节气 / 节日不要写）

""" + TYPO_RULE + "\n\n" + GOLDEN_RULE + "\n\n" + HUMANIZE_RULE

GENERATE_TEMPLATE = """【产品名称】{product}

{product_facts}
【本期机制】—— 只有这一段写的价格 / 赠品 / 活动才能提，没写的一律不许提，也不许编
{current_deal}

【文案类型】{copy_type}
【投放平台】{platform}
【核心机制】{mechanism}
【创作需求】{requirement}

【仿写强度】
{mode_instruction}

【参考文案（只学结构，禁止照抄）】
{references}

【金句库（按复用次数排序，只借说法和节奏，不要整句照搬）】
{golden_phrases}

【开头可选写法】（多条时每条轮换，不许重复）
1. 时令开场（按当下节气、天气起头，不写过时节气）
2. 人群点名（直接喊目标人群）
3. 场景吐槽（说一个具体的生活场景）
4. 提问（先抛一个问题）
5. 对比反差（先说别人怎么样，再说自己怎么样）

【结尾可选写法】（多条时每条轮换，不许重复）
1. 机制收尾（说清现在的活动或机制）
2. 场景收尾（回到一个具体使用场景）
3. 人群召唤（点名喊人）
4. 反问收尾（用一个反问句带出行动）

""" + COMPLIANCE_RULE + """

【禁用词清单】
{risk_words}

请输出 {count} 条完整可用的口播文案，每条之间用单独一行 --- 分隔。

每条文案要求：
- 前 3 秒必须有钩子，能抓住目标人群
- 全文口语化，像主播对着镜头说话，主播可以直接念出来
- 结尾有明确的行动号召
- 长度适中：种草 / 口播常见 120~200 字，按参考文案的语感来
- 严禁出现禁用词清单里的任何词，包括同义替换的说法

这 {count} 条之间必须明显不同，不要交 {count} 个同一篇的翻版：
- 开头轮换着来，同一种开头方式最多用一次
- 中间列举、形容的措辞每条不重样
- 结尾的号召换着说法

写完自己按下面清单过一遍（不要输出检查过程）：
1. 有没有错别字、同音字（在/再、做/作、即/既）
2. 产品形态、包装写对没有
3. 有没有出现【产品事实】【本期机制】以外的配料、赠品、价格、产地、认证
4. 【本期机制】写「无」的项，有没有偷偷写上
5. 多条的开头和结尾有没有重
6. 读起来像不像真人说话，有没有明显书面腔 / 模板腔"""


# ---------------------------------------------------------
# 3) 换品复刻（只替换产品信息）
#
# 来自 2026-10 的仿写工作沉淀（飞书洞察台账「参考范围 = 文案」那一路）：
#   保留原文案结构与主体内容，只替换产品名称、配料、卖点、赠品、价格锚点。
#   三条硬规矩：卖点回查产品事实、对标物跟着产品换、拿不到的信息不写；
#   两条时效：时令词按当天核对、字数对齐原案。
#   典型例子：某品牌旧品 → 某品牌新品 A / 某品牌新品 B（2026-10-12）。
# ---------------------------------------------------------

REPLACE_SYSTEM = """你是一名顶级短视频带货文案写手，擅长做「换品复刻」：保留一条已验证爆款的完整结构、段落顺序和口播语气，只把里面的产品信息换成新产品的。

【复刻铁律】
1. 只换产品信息，不重写文案。
   可以动的：产品名 / 品牌名、配料、卖点、规格包装形态、价格 / 赠品 / 活动、对标物（对比的那个品类）、原文里拿不到依据的细节（产地 / 年份 / 认证）。
   不要动的：段落顺序、每段的作用、开头钩子、句式长短、语气词、口播节奏、结尾的行动号召方式。
2. 与产品无关的叙述句可以贴着原句走；凡是涉及产品事实的句子，必须按【产品事实】【本期机制】逐句替换。
3. 产品事实只认【产品事实】和【本期机制】：
   - 没写的绝不许编（配料名、配料数量、赠品、价格、产地、认证、营养数值）
   - 原文有而新产品没有的说法：删掉，或改成同类产品都成立的概括说法，宁可少一句
   - 营养 / 成分类卖点（如高蛋白、高钙、无添加）必须回查【产品事实】，字段里没有就不写
4. 对标物要跟着产品换：原文拿牛奶做对比，新产品如果是代替奶茶咖啡的，就把场景禁忌句和对比句一起换成奶茶咖啡线。
5. 时令词按今天日期核对：过期的节气 / 节日不要照抄，改成泛化写法（如"入秋以后，天就一天比一天凉了"）或按当下时节写。
6. 功效、疗效、极限词、紧迫施压类表达一律软化或删掉，不要照抄原文里的擦边说法。
7. 段落数量、字数尽量对齐原文案（±5%~10%）；超字数时先压缩配料列举，别砍卖点。
8. 输出必须是可直接口播的中文文案，不要输出映射表、不要解释改了什么、不要输出 JSON。
9. 每条之间用单独一行 --- 分隔；多条时每条都是对原文案的独立复刻，不要交同一篇的翻版。

今天日期：{today}

""" + TYPO_RULE + "\n\n" + GOLDEN_RULE + "\n\n" + HUMANIZE_RULE

REPLACE_TEMPLATE = """【输出产品】{product}

{product_facts}
【本期机制】—— 只有这一段写的价格 / 赠品 / 活动才能提，没写的一律不许提，也不许编
{current_deal}

【文案类型】{copy_type}
【投放平台】{platform}
【核心机制】{mechanism}
【本次要求（可以留空，留空就按原案 1:1 复刻）】{requirement}

【被复刻的原文案（保留结构与主体内容，只换产品信息）】
{references}

【金句库（只可借说法和节奏，用不上就忽略，不要整句照搬）】
{golden_phrases}

""" + COMPLIANCE_RULE + """

【禁用词清单】
{risk_words}

请输出 {count} 条「换品复刻」后的口播文案，每条之间用单独一行 --- 分隔。

输出前逐条自查（不要输出检查过程）：
1. 原文的段落顺序和每段作用是否保留？开头钩子和结尾方式是否还在？
2. 有没有出现【产品事实】【本期机制】以外的配料、卖点、赠品、价格、产地、认证？
3. 有没有照抄原文的过时节令、别的产品名 / 品牌名、原文的对标物、原文里的具体数字？
4. 原料、配料数量是否按【产品事实】写准（不能自己估"七种""八种"）？
5. 字数是否和原文案差不多（±10% 以内）？
6. 读起来是否口语顺口，有没有 AI 腔、书面腔？"""


# ---------------------------------------------------------
# 4) 去 AI 味润色
#
# 对已有文案做「只改表达、不改事实」的润色，规则来自 humanizer-zh。
# 典型用法：锁定一条文案 → 选这个模板 → 生成 1 条润色版。
# ---------------------------------------------------------

HUMANIZE_SYSTEM = """你是一名中文口播文案编辑，负责把稿子改得更像真人说话，去掉模板化、书面腔和 AI 味。

编辑约束（优先级从高到低）：
1. 只改表达，不改事实：产品名、配料、卖点、数字、价格、赠品、活动、承诺、范围、否定、时间、条件，一律与原文一致；不新增也不丢失信息，不把「可能」写成「确定」。
2. 保留原本的文体与语气强度：原文是强促销就保持强促销，是种草就保持种草，不要擅自改成另一种风格。
3. 只改确实有问题的句子；已经通顺口语的句子可以原样保留，不要为改而改。

重点清理这些「AI 味 / 书面腔」：
1. 书面词与公关腔：赋能、助力、解锁、焕新、匠心、臻选、尽享、让美好发生、全方位、多维度、闭环、打造、彰显、不容错过——换成主播日常会说的白话
2. 对称排比与万能三段式：「不仅…更是…」「既是…也是…」和硬凑的「第一…第二…第三…」，能合并就合并，别做对仗
3. 套话开头 / 收尾：「随着…的发展」「在这个…的时代」「总而言之」「赶紧行动起来吧」「相信你一定会爱上」——删掉或换成具体的一句话
4. 过度书面连接词：首先 / 其次 / 此外 / 与此同时 / 值得注意的是 / 不仅如此，口语里能省就省
5. 破折号、省略号堆叠停顿；"真的真的""非常非常"；同义形容词连堆（健康又营养又美味）
6. 假对比、伪金句腔：没有真对比就别写「不是…而是…」「不是所有…都…」
7. 每句一样长的机械感：按口播节奏把长短句错开，允许短句、停顿、自然语气词（啊、呢、吧、其实、说白了）
8. 强行升华、喊口号式结尾：改回具体的行动或具体场景
9. 标点：中文全角标点，去掉句中半角逗号、英文括号和多余空格

顺便修正明显的同音错别字（在/再、做/作、即/既），但不要改动专有名词、品牌名和产品名。
注意：合规红线（禁用词、功效表述、极限词）不能被改出来；原文有的风险词优先换成安全说法。

只输出改写后的文案正文，不要解释改了什么，不要加标题，不要输出 JSON。多条之间用单独一行 --- 分隔。"""

HUMANIZE_TEMPLATE = """【额外润色要求（可留空）】{requirement}

【待润色文案】
（下面每段前的「参考 N / 方括号备注」只是素材标记，不要写进结果正文）
{references}

""" + COMPLIANCE_RULE + """

【禁用词清单（改写后也不许出现）】
{risk_words}

请逐条润色上面的文案，条数与原文案一致（最多 {count} 条），每条之间用单独一行 --- 分隔。

要求：
- 保留所有事实、数字、产品名、配料、价格、赠品，不许新增也不许丢
- 只让表达更像真人说话，去掉书面腔和模板腔
- 不要解释、不要加「润色后」之类的标题"""


# ---------------------------------------------------------
# 5) 自由创作
# ---------------------------------------------------------

FREE_SYSTEM = """你是一名顶级短视频带货文案写手，擅长信息流口播与种草文案创作。

铁律：
1. 产品信息只认【产品事实】和【本期机制】：没写的宁可整句不提，绝不许自己编（尤其是配料、赠品、价格、产地、营养数值）
2. 输出必须是可以直接口播的中文文案，不要写解释、不要写分析、不要加"文案一"这类多余前缀
3. 每条文案之间用单独一行 --- 分隔
4. 不要输出 JSON，直接输出文案正文

今天日期：{today}（用于核对时令词，过期的节气 / 节日不要写）

""" + TYPO_RULE + "\n\n" + HUMANIZE_RULE

FREE_TEMPLATE = """【产品名称】{product}

{product_facts}
【本期机制】—— 只有这一段写的价格 / 赠品 / 活动才能提，没写的一律不许提，也不许编
{current_deal}

【文案类型】{copy_type}
【投放平台】{platform}
【核心机制】{mechanism}
【创作需求】{requirement}

【金句库（按复用次数排序，只借说法和节奏，不要整句照搬）】
{golden_phrases}

【开头可选写法】（多条时每条轮换，不许重复）
1. 时令开场（按当下节气、天气起头，不写过时节气）
2. 人群点名（直接喊目标人群）
3. 场景吐槽（说一个具体的生活场景）
4. 提问（先抛一个问题）
5. 对比反差（先说别人怎么样，再说自己怎么样）

【结尾可选写法】（多条时每条轮换，不许重复）
1. 机制收尾（说清现在的活动或机制）
2. 场景收尾（回到一个具体使用场景）
3. 人群召唤（点名喊人）
4. 反问收尾（用一个反问句带出行动）

""" + COMPLIANCE_RULE + """

【禁用词清单】
{risk_words}

请输出 {count} 条完整可用的口播文案，每条之间用单独一行 --- 分隔。

每条文案要求：
- 前 3 秒必须有钩子
- 全文口语化，主播可以直接念出来
- 结尾有明确的行动号召
- 长度适中：种草 / 口播常见 120~200 字
- 严禁出现禁用词清单里的任何词，包括同义替换的说法

这 {count} 条之间必须明显不同：开头方式、中间措辞、结尾号召都要换着来。

写完自己过一遍（不要输出检查过程）：错别字、产品形态、有没有编造【产品事实】【本期机制】以外的信息、多条开头结尾是否重复、有没有明显书面腔。"""


# ---------------------------------------------------------
# 6) 参考仿写·产品事实版：跨产品仿写用
# ---------------------------------------------------------

FACT_SYSTEM = """你是一名顶级短视频带货文案写手，擅长把已验证的爆款结构迁移到新产品上。

铁律：
1. 参考文案只用来学三样：开头的写法、段落的顺序、说话的调子。绝不照抄原句。
2. 参考文案可能是别的产品的。它里面的配料、规格、包装形态、价格、赠品、活动，
   一律不许带到本次文案里 —— 产品信息只能以【产品事实】和【本期机制】为准。
3. 【产品事实】和【本期机制】里没写的，宁可整句不提，也不许自己编一个。
   尤其是赠品和价格：编出来的赠品，比不写严重得多。
4. 参考文案的对标物（拿什么做对比）要跟着本次产品换，不要照搬原文的对比逻辑。
5. 输出必须是可以直接口播的中文文案，不要写解释、不要写分析
6. 每条文案之间用单独一行 --- 分隔
7. 不要输出 JSON，直接输出文案正文

今天日期：{today}（用于核对时令词，过期的节气 / 节日不要写）

""" + TYPO_RULE + "\n\n" + GOLDEN_RULE + "\n\n" + HUMANIZE_RULE

FACT_TEMPLATE = """【产品名称】{product}

{product_facts}
【本期机制】—— 只有这一段里写的价格 / 赠品 / 活动才能提，没写的一律不许提
{current_deal}

【文案类型】{copy_type}
【投放平台】{platform}
【核心机制】{mechanism}
【创作需求】{requirement}

【仿写强度】
{mode_instruction}

【参考文案（只学结构，禁止照抄）】
{references}

【金句库（按复用次数排序，只借说法和节奏，不要整句照搬）】
{golden_phrases}

""" + COMPLIANCE_RULE + """

【禁用词清单】
{risk_words}

请输出 {count} 条完整可用的口播文案，每条之间用单独一行 --- 分隔。

每条文案要求：
- 前 3 秒必须有钩子，能抓住目标人群
- 全文口语化，主播可以直接念出来
- 结尾有明确的行动号召
- 长度适中，符合该文案类型的常规时长
- 严禁出现禁用词清单里的任何词，包括同义替换的说法

这 {count} 条之间必须明显不同，不要交 {count} 个同一篇的翻版：
- 开头轮换着来，不要每条都用同一句开场
- 中间列举、形容的措辞每条不重样
- 结尾的号召换个说法，别都写"赶紧去看看"

写完自己过一遍（不要输出检查过程）：错别字、产品形态、有没有编造【产品事实】【本期机制】以外的信息、多条开头结尾是否重复、有没有明显书面腔。"""


BUILTIN_PROMPTS = [
    {
        "name": "爆款拆解（内置）",
        "scene": "analyze",
        "system": ANALYZE_SYSTEM,
        "template": ANALYZE_TEMPLATE,
        "variables": ["product", "copy_text"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 1,
    },
    {
        "name": "参考仿写（内置）",
        "scene": "generate",
        "system": GENERATE_SYSTEM,
        "template": GENERATE_TEMPLATE,
        "variables": ["product", "product_facts", "current_deal", "copy_type",
                      "platform", "mechanism", "requirement", "mode_instruction",
                      "references", "count", "risk_words", "golden_phrases"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 1,
    },
    {
        "name": "换品复刻（只替换产品信息）（内置）",
        "scene": "generate",
        "system": REPLACE_SYSTEM,
        "template": REPLACE_TEMPLATE,
        "variables": ["product", "product_facts", "current_deal", "copy_type",
                      "platform", "mechanism", "requirement", "references",
                      "count", "risk_words", "golden_phrases"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 0,
    },
    {
        "name": "去 AI 味润色（内置）",
        "scene": "generate",
        "system": HUMANIZE_SYSTEM,
        "template": HUMANIZE_TEMPLATE,
        "variables": ["requirement", "references", "count", "risk_words"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 0,
    },
    {
        "name": "自由创作（内置）",
        "scene": "generate",
        "system": FREE_SYSTEM,
        "template": FREE_TEMPLATE,
        "variables": ["product", "product_facts", "current_deal", "copy_type",
                      "platform", "mechanism", "requirement", "count",
                      "risk_words", "golden_phrases"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 0,
    },
    {
        "name": "参考仿写·产品事实版（内置）",
        "scene": "generate",
        "system": FACT_SYSTEM,
        "template": FACT_TEMPLATE,
        "variables": ["product", "product_facts", "current_deal", "copy_type",
                      "platform", "mechanism", "requirement", "mode_instruction",
                      "references", "count", "risk_words", "golden_phrases"],
        "is_builtin": 1,
        "enabled": 1,
        "is_default": 0,
    },
]

# 三种仿写强度
MODE_INSTRUCTIONS = {
    "structure_only": (
        "低强度仿写：只借鉴参考文案的段落推进结构。"
        "用词、句式、切入角度全部重新创作，允许与参考文案完全不同的表达方式。"
    ),
    "structure_rhythm": (
        "中强度仿写：借鉴参考文案的段落推进结构，以及句式节奏"
        "（长短句搭配、语气词密度、停顿位置）。"
        "内容、卖点、具体表达必须完全原创。"
    ),
    "structure_logic": (
        "高强度仿写：借鉴参考文案的段落推进结构、表达逻辑和说服路径，"
        "保留其节奏感与情绪推进方式。"
        "但必须替换全部具体内容和用词，绝不出现参考文案的原句。"
    ),
}

MODE_LABELS = {
    "structure_only": "只学结构",
    "structure_rhythm": "学结构 + 节奏",
    "structure_logic": "学结构 + 表达逻辑",
}

# 内置模板的「用途说明」，前端下拉框和按钮提示用
TEMPLATE_HINTS = {
    "爆款拆解（内置）": "把一条爆款文案拆成结构化字段（JSON），供文案库检索和仿写使用",
    "参考仿写（内置）": "常规仿写：学参考文案的结构和节奏，句子全部重写",
    "换品复刻（只替换产品信息）（内置）": "换品复刻：保留原文案结构与主体内容，只替换产品名 / 配料 / 卖点 / 机制，适合把一条外部爆款直接换成自家产品",
    "去 AI 味润色（内置）": "去 AI 味：只改表达不改事实，把已有文案改得像真人说话（需锁定一条文案）",
    "自由创作（内置）": "自由创作：不参考现有文案，按产品事实和需求直接写",
    "参考仿写·产品事实版（内置）": "跨产品仿写：严格以产品资料页的事实为准，防止把参考产品的配料 / 赠品带进来",
}


def mode_instruction(mode: str) -> str:
    return MODE_INSTRUCTIONS.get(mode, MODE_INSTRUCTIONS["structure_rhythm"])


# =========================================================
# 管理器
# =========================================================

class PromptManager:
    def __init__(self, db):
        self.db = db

    # ---------------- 内置模板 ----------------

    def ensure_builtin(self):
        """写入 / 升级内置模板。

        首次启动：直接写入。
        版本升级：内容没被改过就原地更新；改过就把旧版改名保留为「（用户版）」，
        再写入新出厂版。用户改坏的内置模板随时可以点「恢复内置」还原。
        """
        try:
            cur_ver = int(self.db.get_setting("prompts.builtin_version", "0") or 0)
        except ValueError:
            cur_ver = 0

        existing = {p["name"]: p for p in self.db.list_prompts()}

        for item in BUILTIN_PROMPTS:
            row = existing.get(item["name"])

            if row is None:
                data = dict(item)
                data["variables"] = json.dumps(item["variables"], ensure_ascii=False)
                self.db.save_prompt(data)
                continue

            if cur_ver >= BUILTIN_VERSION:
                continue

            data = dict(item)
            data["variables"] = json.dumps(item["variables"], ensure_ascii=False)

            changed = (
                (row.get("template") or "").strip() != item["template"].strip()
                or (row.get("system") or "").strip() != item["system"].strip()
            )

            if changed and row.get("is_builtin"):
                # 用户改过：保留为副本，另起出厂版
                self.db.save_prompt({
                    "id": row["id"],
                    "name": item["name"] + "（用户版）",
                    "scene": row.get("scene", item["scene"]),
                    "system": row.get("system", ""),
                    "template": row.get("template", ""),
                    "variables": row.get("variables", "[]"),
                    "is_builtin": 0,
                    "enabled": row.get("enabled", 1),
                    "is_default": 0,
                })
                self.db.save_prompt(data)
            else:
                data["id"] = row["id"]
                data["is_default"] = row.get("is_default", 0)
                data["enabled"] = row.get("enabled", 1)
                self.db.save_prompt(data)

        self.db.set_setting("prompts.builtin_version", BUILTIN_VERSION)

    def reset_builtin(self, name: str):
        """把某个内置模板恢复成出厂内容。"""
        for item in BUILTIN_PROMPTS:
            if item["name"] != name:
                continue
            rows = self.db.list_prompts(scene=item["scene"])
            for r in rows:
                if r["name"] == name:
                    data = dict(item)
                    data["id"] = r["id"]
                    data["variables"] = json.dumps(item["variables"], ensure_ascii=False)
                    data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    self.db.save_prompt(data)
                    return True
        return False

    # ---------------- 查询 ----------------

    def list_prompts(self, scene=None) -> list:
        return self.db.list_prompts(scene)

    def get(self, pid) -> dict:
        return self.db.get_prompt(int(pid))

    def get_default(self, scene: str) -> dict:
        return self.db.get_default_prompt(scene)

    def save(self, data: dict) -> int:
        v = data.get("variables")
        if isinstance(v, (list, tuple)):
            data = dict(data)
            data["variables"] = json.dumps(list(v), ensure_ascii=False)
        return self.db.save_prompt(data)

    def delete(self, pid) -> bool:
        return self.db.delete_prompt(int(pid))

    def set_default(self, pid) -> None:
        self.db.set_default_prompt(int(pid))

    def toggle(self, pid) -> int:
        return self.db.toggle_prompt(int(pid))

    # ---------------- 渲染 ----------------

    @staticmethod
    def placeholders(text: str) -> list:
        if not text:
            return []
        seen, out = set(), []
        for m in PLACEHOLDER.finditer(text):
            if m.group(1) not in seen:
                seen.add(m.group(1))
                out.append(m.group(1))
        return out

    def render(self, pid, **vars) -> tuple:
        """渲染模板，返回 (system, user)。

        只替换 {word} 形式的占位符，JSON 示例里的裸花括号不受影响。
        未提供的值替换为空串，不会残留 {xxx}。
        """
        p = self.get(pid)
        if not p:
            return "", ""

        system = p.get("system") or ""
        template = p.get("template") or ""

        def _fill(t: str) -> str:
            def rep(m):
                key = m.group(1)
                val = vars.get(key, "")
                return "" if val is None else str(val)
            return PLACEHOLDER.sub(rep, t)

        return _fill(system), _fill(template)

    def render_by_name(self, name: str, **vars) -> tuple:
        for p in self.db.list_prompts():
            if p["name"] == name:
                return self.render(p["id"], **vars)
        return "", ""
