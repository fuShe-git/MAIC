"""主管（supervisor）：图的唯一决策节点。

职责：
1. validate_state：开始前做最小状态校验（cascade 清空残留 / 不合法字段剔除）；
2. LLM 智能路由：读状态摘要与 registry 职责，自主选择派发哪个子 agent；
   选择非法/为空 → 确定性兜底路由（按意图与阶段完成度推导）；
3. dispatch loop 保护：同一 stage 对同一 agent 派发超过 2 次判走不通 → fail 短路；
4. 事实冲突 / 输出违规 → 改派 outline_agent 重生成（级联清空下游产物），
   次数同样计入 dispatchCounts；
5. 人工确认分支：大纲产出后 autoConfirm=False 时 interrupt() 暂停，
   恢复执行时接受用户编辑后的 catalogList，只重走 page/audio。
fail 覆盖：RAG 持续不可用、事实冲突超限、输出违规且超限、派发超限。

图拓扑（星形）：START → safety_input → supervisor ⇄ 各子 agent → END，
页/音频并行由 supervisor 一次返回两个 Send 实现，全部回收后唤醒主管。
"""

import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import interrupt

from app.agent.agent import get_llm
from app.agent.agents import AGENT_REGISTRY
from app.agent.nodes import (
    DEFAULT_GREETING,
    _clean_script,
    _emit,
    _ensure_new_module_content,
    _invoke_text,
    _parse_json,
    _split_oversized_modules,
    localized,
)
from app.agent.state import CLEAR_MARKER

logger = logging.getLogger(__name__)

# 同一 stage 对同一 agent 的派发上限：超过即判「这条路走不通」
MAX_DISPATCH = 2

# supervisor 自身发起重派的计数键后缀（stage:supervisor）
_SUPERVISOR_KEY = "supervisor"

SUPERVISOR_PROMPT = """你是 MAIC 多智能体课堂的主管，负责决定下一步派发哪个子 agent。

可选子 agent（名字 → 职责）：
{registry}

当前状态摘要：
{summary}

决策规则：
1. 每轮只输出下一步要派发的 1~2 个子 agent；可以并行的一起派（页面生成与音频合成可并行）；
2. 只能从可选子 agent 里选，名字必须与列表完全一致；
3. 按流水线顺序推进：意图分析 → 查询改写 → 检索 → 大纲 → （页面 ∥ 音频）→ 事实核查 → 练习 → 组装 → 输出审核；
4. 已完成的阶段不要重派，除非状态摘要里说明要重生成；
5. 没有可派发的 agent 时输出空数组，表示可以收尾。

输出要求：只输出 JSON，不要解释文字，不要代码块围栏。
示例：{{"next": ["page_agent", "audio_agent"]}}"""

# 流程页判定：由主管统一决定，大纲阶段不再自行打标，避免几乎每页都被标成流程图。
# 判定为「需要」时，主管给出完整流程节点列表，作为额外的一页插在「把这条流程
# 完整讲清楚的那个原模块」之后（该知识点的下方），不删除、不合并任何原页。
DIAGRAM_DECISION_PROMPT = """你是 MAIC 多智能体课堂的主管，负责判断这套课件是否真的需要一张「交互式流程图」。

判断标准（必须全部满足，缺一不可）：
1. 课程里存在一条明确的、按先后顺序推进的流程或状态流转（例如订单从下单到送达、请求从发起到响应、回合按阶段推进）；
2. 这条流程至少有 3 个关键节点，且节点之间有明确的先后依赖或状态变化；
3. 用图展示明显比普通的要点页面更清楚（例如有分支、有责任交接、有状态跃迁）；
4. 大纲里确实有「专门把这条流程完整讲清楚的那一页知识」，流程图能紧接在它下方作为图解补充。

以下情况一律判定为「不需要」：
- 只是并列罗列概念、分类、特点、性质，没有先后顺序；
- 历史分期、时间线、朝代更替、事件年表等按时间排列的知识点，即使有先后，也只是并列讲述，并非有依赖与状态流转的流程；
- 只是讲解一个定义、公式、原理、背景；
- 节点少于 3 个，或者只是简单的操作清单，没有分支或状态变化；
- 课程里虽然出现「流程」二字，但内容其实是可并列的知识点；
- 大纲里没有专门讲这条流程的模块，只是零散提到，找不到可以紧接其后的合适位置。

拿不准时一律判定为 needDiagram=false；宁可少出一张流程图，也不要把普通课件误判成流程。

整套课件最多只允许一张流程图。流程图是额外的独立一页，插在「完整讲完这条流程的那个原模块」之后，作为该知识点的图解，不删除或合并整体大纲的原有页面，也绝不插在整套课件的第一页之前。如果需要，把这条流程提炼成一个完整的节点列表，按先后顺序排列，不要遗漏关键节点。

当前课件大纲（模块序号 | 简介 | 知识点）：
{catalog}

输出要求：只输出 JSON，不要解释文字，不要代码块围栏。
不需要时：{{"needDiagram": false}}
需要时：{{"needDiagram": true, "mergeInds": [模块序号], "title": "完整流程标题（8字内）", "summary": "一句话说明这条流程（25~45字）", "nodes": [{{"label": "节点标题（8字内）", "detail": "该节点的角色/动作/输出，用换行分隔成2~4行"}}]}}
mergeInds 只填 1 个序号：把这条流程的各个阶段/节点逐一讲清楚的那个原模块的序号（例如专门讲「回合流程」「五个阶段」的那一页），流程图会插在它下方；不要填课程开篇的定位、入门、总览页，也不要填只讲流程里某一个单独节点的页（例如只讲「判定阶段」的页）；没有这样的模块就输出 needDiagram=false。不会删除这些原页；nodes 必须覆盖整条流程的全部关键节点（至少 3 个），按先后顺序排列；不要用课程里已有的模块标题原样堆砌，要提炼成流程节点。
{hint}"""


# 流程页口播稿与前后页衔接：流程页是后插入的独立页，其读白不能只用节点说明文案，
# 否则前后页会像没见过它一样直接相连。此 prompt 一次性产出逐节点口播稿与邻页衔接改写。
DIAGRAM_NARRATION_PROMPT = """你是 MAIC 的课件讲稿撰写助手，负责给一张「交互式流程图」补写逐节点口播讲稿，并把它与前后两页自然衔接起来。

输入：整套课件主题、流程图所在页码、流程节点列表（标题与说明）、上一页的标题与末尾讲稿、下一页的标题与开头讲稿。
要求：
1. 为每一个流程节点各写一条口播讲稿，条数与节点数完全一致、顺序一一对应，每条 130~200 字，讲清该节点的角色、动作与状态变化，可配一个小例子或常见误区，帮助听众顺着图一步步听懂；
2. 第 1 条要顺着上一页的语境自然引出这张流程图（点明为什么在这里用一张图串起来看，而不是生硬复述上一页标题），之后每条都先接住上一条再讲本节点；最后一条自然收束，并为下一页做好铺垫，但不要提前把下一页的内容讲掉；
3. 同时给出 prevTail 与 nextHead：
   - prevTail：以上一页末尾讲稿为基础，只调整最后一句，让它自然引出紧接着的这张流程图，其余内容尽量保持原意与篇幅；若没有上一页则给空字符串；
   - nextHead：以下一页开头讲稿为基础，只调整开头一句，让它自然接住刚看过的流程图，其余内容尽量保持原意与篇幅；若没有下一页则给空字符串；
4. 过渡方式要结合上下文且丰富多样：可用顺承上一页结论、回扣上一页的例子或误区、因果推进、场景延续、对比转折、先点明本页定位再展开等手法；严禁反复套用「上一页我们讲到」「上一页讲了」「接下来我们看」这类千篇一律的开场白；
5. 只用口语和自然标点（跟随本次语言要求）：不要 markdown 符号、括号注释、编号前缀、项目符号，不要出现提问式互动（例如中文的「你有没有想过」「大家想一想」）；本页最多出现一次类似的口头提醒；
6. 不要输出 HTML 或解释文字。

输出要求：只输出 JSON，不要代码块围栏。
示例：{"prevTail": "……", "narration": ["……", "……", "……"], "nextHead": "……"}"""


# ── 状态校验 ────────────────────────────────────────────────────────────────
def _validate_state(state: dict) -> dict:
    """最小状态校验：剔除不合法字段，返回需要修补的更新（无修补返回空）。"""
    updates: dict = {}

    catalog = state.get("catalogList") or []
    if not isinstance(catalog, list):
        updates["catalogList"] = []

    for key in ("pageList", "audioList"):
        value = state.get(key)
        if value is not None and not isinstance(value, list):
            updates[key] = []

    intent = str(state.get("intent") or "")
    if intent and intent not in {
        "new_lecture", "continue", "revise_page", "quiz_only", "chat",
    }:
        updates["intent"] = "new_lecture"

    return updates


# ── 确定性兜底路由 ──────────────────────────────────────────────────────────
def _pipeline_order(state: dict) -> list[tuple[str, str]]:
    """按 intent 推导剩余阶段 [(stage, agent_name), ...]（pages/audio 并列同组）。"""
    intent = str(state.get("intent") or "new_lecture")
    if intent == "quiz_only":
        return [("quiz", "quiz_agent"), ("assemble", "assemble_agent")]
    if intent == "revise_page":
        return [
            ("pages", "page_agent"),
            ("audio", "audio_agent"),
            ("assemble", "assemble_agent"),
        ]
    # new_lecture / continue：全流水线
    return [
        ("query", "query_rewrite_agent"),
        ("research", "research_agent"),
        ("outline", "outline_agent"),
        ("pages", "page_agent"),
        ("audio", "audio_agent"),
        ("factcheck", "fact_check_agent"),
        ("quiz", "quiz_agent"),
        ("assemble", "assemble_agent"),
        ("safety_output", "safety_output"),
    ]


def _default_next(state: dict) -> list[str]:
    """确定性兜底：返回当前应该派发的 agent 名（可能两个并行）。"""
    done = state.get("stageDone") or {}
    intent = str(state.get("intent") or "new_lecture")

    if intent == "chat" or state.get("failMessage") or not state.get("needLecture", True):
        return []

    order = _pipeline_order(state)
    next_pairs = [(stage, agent) for stage, agent in order if not done.get(stage)]
    if not next_pairs:
        return []

    stage, agent = next_pairs[0]
    # pages 与 audio 同组并行（都未完成时一起派）
    if stage == "pages" and not done.get("audio"):
        return ["page_agent", "audio_agent"]
    return [agent]


# ── LLM 智能路由（确定性兜底之上的优化层）────────────────────────────────
def _state_summary(state: dict) -> str:
    """给路由 LLM 看的状态摘要。"""
    done = state.get("stageDone") or {}
    counts = state.get("dispatchCounts") or {}
    failed = state.get("failedPages") or []
    conflicts = state.get("conflicts") or []
    catalog = state.get("catalogList") or []
    lines = [
        f"主题：{state.get('topic') or '（无）'}",
        f"意图：{state.get('intent') or 'new_lecture'}",
        f"已完成阶段：{', '.join(sorted(done)) or '无'}",
        f"大纲模块数：{len(catalog)}",
        f"失败清单：{len(failed)} 条",
        f"事实冲突：{len(conflicts)} 条",
        f"派发计数：{json.dumps(counts, ensure_ascii=False) if counts else '无'}",
    ]
    return "\n".join(lines)


async def _harmonize_diagram_narration(
    topic: str, modules: list[dict], diagram_pos: int
) -> list[dict]:
    """为流程图页补写逐节点口播稿，并理顺它与前后页的衔接。

    流程图页的 context[] 是节点说明文案（供生成流程图 HTML 使用），不能直接当读白；
    这里另写 narration[] 供音频合成与笔记面板使用，同时微调上一页末句与下一页首句，
    让三页读白首尾相接，不出现「上下页像没见过这张流程页」的断裂。
    任何异常都只保留原讲稿兜底，不影响生成链路。
    """
    diagram = modules[diagram_pos]
    titles = [str(t).strip() for t in (diagram.get("title") or []) if str(t).strip()]
    contexts = [str(c).strip() for c in (diagram.get("context") or []) if str(c).strip()]
    count = min(len(titles), len(contexts))
    if count < 3:
        return modules

    prev_module = modules[diagram_pos - 1] if diagram_pos > 0 else None
    next_module = modules[diagram_pos + 1] if diagram_pos + 1 < len(modules) else None
    if prev_module is None and next_module is None:
        diagram["narration"] = contexts[:count]
        return modules

    prev_hint = ""
    if prev_module:
        prev_titles = "、".join(
            str(t).strip() for t in (prev_module.get("title") or []) if str(t).strip()
        )
        prev_context = [str(c).strip() for c in (prev_module.get("context") or []) if str(c).strip()]
        prev_hint = (
            f"上一页（第 {prev_module.get('ind', diagram_pos)} 页）标题：{prev_titles or '（无）'}\n"
            f"上一页末尾讲稿：…{prev_context[-1][-160:] if prev_context else ''}\n"
        )
    next_hint = ""
    if next_module:
        next_titles = "、".join(
            str(t).strip() for t in (next_module.get("title") or []) if str(t).strip()
        )
        next_context = [str(c).strip() for c in (next_module.get("context") or []) if str(c).strip()]
        next_hint = (
            f"下一页（第 {next_module.get('ind', diagram_pos + 2)} 页）标题：{next_titles or '（无）'}\n"
            f"下一页开头讲稿：{next_context[0][:120] if next_context else ''}\n"
        )

    nodes = "\n".join(
        f"{i}. {titles[i - 1]}：{contexts[i - 1]}" for i in range(1, count + 1)
    )
    diagram_title = str(diagram.get("diagramTitle") or "").strip()
    user_prompt = (
        f"整套课件主题（必须逐字围绕）：{topic}\n"
        f"流程图是第 {diagram.get('ind', diagram_pos + 1)} 页，流程标题：{diagram_title or '（见节点列表）'}\n"
        f"流程节点（共 {count} 个，按顺序逐条写讲稿）：\n{nodes}\n\n"
        f"{prev_hint}{next_hint}"
        f"请为上面 {count} 个节点各写一条口播讲稿（narration 数组长度必须等于 {count}），"
        "并给出 prevTail 与 nextHead。"
    )
    try:
        raw = await _invoke_text(
            DIAGRAM_NARRATION_PROMPT, user_prompt, temperature=0.5, json_mode=True
        )
        data = _parse_json(raw)
        if not isinstance(data, dict):
            raise ValueError("流程页讲稿未返回合法 JSON")
        narration = [
            _clean_script(text)
            for text in (data.get("narration") or [])
            if isinstance(text, str)
        ]
        narration = [text for text in narration if text]
        if len(narration) < count:
            raise ValueError(f"节点口播稿条数不足：{len(narration)} < {count}")
        diagram["narration"] = narration[:count]

        prev_tail = _clean_script(str(data.get("prevTail") or ""))
        if prev_module and 30 <= len(prev_tail) <= 400:
            prev_context = list(prev_module.get("context") or [])
            if prev_context:
                prev_context[-1] = prev_tail
                prev_module["context"] = prev_context

        next_head = _clean_script(str(data.get("nextHead") or ""))
        if next_module and 30 <= len(next_head) <= 400:
            next_context = list(next_module.get("context") or [])
            if next_context:
                next_context[0] = next_head
                next_module["context"] = next_context
    except Exception as exc:
        logger.warning("流程页口播稿/衔接重写失败，沿用节点说明兜底：%s", exc)
        diagram["narration"] = contexts[:count]
    return modules


async def _decide_diagram_catalog(topic: str, catalog: list) -> tuple[list, bool]:
    """主管判定流程页：严格触发；需要时按流程图大纲额外新增一张流程图页。

    整体大纲的每个模块各自照常生成一页，流程图页只作为额外一页插入在「把这条流程
    完整讲清楚的那个原模块」下方，不删除、不合并任何原有页。返回 (新大纲, 是否含
    流程图页)。任何异常都按「不需要流程图」兜底，保证普通课件不受影响；大模型
    漏标/多标也由这里统一纠正。
    """
    modules = [dict(m) for m in (catalog or []) if isinstance(m, dict)]
    if not modules:
        return catalog or [], False

    # 用户已在确认页手动把某页标为「流程图」：该页自身即流程图页，
    # 不再额外新增，也不合并其他页；但仍需补写逐节点口播稿与前后页衔接。
    marked_pos = next(
        (
            i for i, m in enumerate(modules)
            if str(m.get("pageKind") or "").strip().lower() == "diagram"
        ),
        None,
    )
    if marked_pos is not None:
        logger.info("用户已手动指定流程图页，跳过主管自动判定与新增")
        return await _harmonize_diagram_narration(topic, modules, marked_pos), True

    lines = []
    for module in modules:
        titles = "、".join(
            str(t).strip() for t in (module.get("title") or []) if str(t).strip()
        )
        lines.append(
            f"{module.get('ind')} | {str(module.get('summary') or '').strip()} | 知识点：{titles}"
        )
    hint = "若没有满足全部条件的流程，请直接输出 needDiagram=false。"
    try:
        prompt = DIAGRAM_DECISION_PROMPT.format(
            catalog="\n".join(lines) or "（无大纲）", hint=hint
        )
        llm = get_llm().bind(temperature=0)
        result = await llm.ainvoke(
            [SystemMessage(content="你是 MAIC 的决策主管。"), HumanMessage(content=prompt)]
        )
        content = result.content
        data = _parse_json(content if isinstance(content, str) else str(content))
    except Exception as exc:
        logger.warning("主管流程页判定失败，本次不生成流程图：%s", exc)
        data = {}

    def _clear_marks() -> None:
        # 只清模型自动打的标记（modules 已是浅拷贝，不污染 state 里的对象）
        for module in modules:
            module["pageKind"] = ""

    if not isinstance(data, dict) or data.get("needDiagram") is not True:
        _clear_marks()
        return modules, False

    nodes = data.get("nodes") or []
    if not isinstance(nodes, list) or len(nodes) < 3:
        logger.warning("主管判定需要流程图但节点不足 3 个，跳过流程图")
        _clear_marks()
        return modules, False

    clean_nodes = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        label = str(node.get("label") or "").strip()[:20]
        if not label:
            continue
        clean_nodes.append(
            {
                "label": label,
                "detail": str(node.get("detail") or "").strip()[:600],
            }
        )
    if len(clean_nodes) < 3:
        _clear_marks()
        return modules, False

    # mergeInds 定位「把这条流程完整讲清楚的那个原模块」，流程图插在它下方（之后）；
    # 找不到明确对应模块时按用户要求本次课件不要流程页，不追加到末尾凑数。
    merge_inds = {
        int(ind) for ind in (data.get("mergeInds") or []) if str(ind).strip().isdigit()
    }
    positions = [
        i for i, m in enumerate(modules) if int(m.get("ind") or 0) in merge_inds
    ]
    if not positions:
        logger.info("主管判定需要流程图，但找不到对应知识模块，本次不生成流程图")
        _clear_marks()
        return modules, False
    insert_at = max(positions) + 1

    diagram_module = {
        "ind": 0,  # 下方统一重排
        "title": [node["label"] for node in clean_nodes],
        "context": [node["detail"] for node in clean_nodes],
        "summary": str(data.get("summary") or "").strip()[:120]
        or f"用一张流程图串起{str(data.get('title') or topic).strip()}的完整步骤与状态变化。",
        "pageKind": "diagram",
        "diagramTitle": str(data.get("title") or "").strip()[:30],
        # 流程图页不参与页面主题相关性过滤，避免被误跳过
        "topicRelevant": True,
    }
    decided = list(modules)
    decided.insert(insert_at, diagram_module)
    for ind, module in enumerate(decided, 1):
        module["ind"] = ind
    decided = await _harmonize_diagram_narration(topic, decided, insert_at)
    logger.info(
        "主管新增流程图页：原大纲 %s 页 → %s 页，插入位置第 %s 页，节点 %s 个",
        len(modules),
        len(decided),
        insert_at + 1,
        len(clean_nodes),
    )
    _emit(
        "outline",
        "progress",
        message=f"主管判定需要流程图，已新增流程图页（{len(clean_nodes)} 个节点）",
    )
    return decided, True


async def _llm_choose(state: dict, candidates: list[str]) -> list[str]:
    """LLM 路由：返回候选内的合法选择；任何异常/非法输出返回空（走确定性兜底）。"""
    if not candidates:
        return []
    registry_text = "\n".join(
        f"- {name}：{AGENT_REGISTRY[name]['desc']}"
        for name in candidates
        if name in AGENT_REGISTRY
    )
    prompt = SUPERVISOR_PROMPT.format(
        registry=registry_text or "（无可派发 agent）",
        summary=_state_summary(state),
    )
    try:
        llm = get_llm().bind(temperature=0)
        result = await llm.ainvoke(
            [SystemMessage(content="你是 MAIC 的调度主管。"), HumanMessage(content=prompt)]
        )
        content = result.content
        text = content if isinstance(content, str) else str(content)
        data = _parse_json(text)
        chosen = [
            name for name in (data.get("next") or [])
            if isinstance(name, str) and name in candidates
        ]
        return chosen[:2]
    except Exception as exc:
        logger.warning("主管 LLM 路由失败，走确定性兜底：%s", exc)
        return []


# ── 循环保护与失败短路 ──────────────────────────────────────────────────────
def _over_limit(state: dict, keys: list[str]) -> bool:
    """任一计数键达到派发上限即判走不通。"""
    counts = state.get("dispatchCounts") or {}
    return any(int(counts.get(key, 0)) >= MAX_DISPATCH for key in keys)


def _fail(message: str) -> dict:
    """失败短路：推 error 事件并返回空派发（路由 → END）。"""
    logger.error("主管判定生成失败：%s", message)
    _emit("error", "done", message=message)
    return {"dispatch": [], "failMessage": message}


def _count_updates(state: dict, dispatch: list[str], stage_of: dict) -> dict:
    """为本轮派发累加计数（stage:agent），写回 state 的 dispatchCounts 字段。"""
    counts = dict(state.get("dispatchCounts") or {})
    for name in dispatch:
        key = f"{stage_of.get(name, name)}:{name}"
        counts[key] = int(counts.get(key, 0)) + 1
    return {"dispatchCounts": counts}


# ── 主管节点 ────────────────────────────────────────────────────────────────
async def supervisor_node(state: dict) -> dict:
    """校验状态 → （可能 interrupt 等待人工确认）→ 决策本轮派发的子 agent。"""
    updates: dict = _validate_state(state)
    topic_text = (state.get("topic") or state.get("userIssue") or "").strip()

    # ── 人工确认分支：大纲产出后暂停，恢复执行时接受用户编辑的大纲 ──
    done = state.get("stageDone") or {}
    intent = str(state.get("intent") or "new_lecture")
    need_lecture = state.get("needLecture", True)
    confirmable = intent in ("new_lecture", "continue", "revise_page")

    if (
        need_lecture
        and confirmable
        and done.get("outline")
        and not state.get("outlineConfirmed")
        and not state.get("autoConfirm", True)
    ):
        catalog = list(updates.get("catalogList") or state.get("catalogList") or [])
        _emit("confirm", "start", catalogList=catalog, threadId=state.get("threadId") or "")
        # interrupt() 首次调用抛出中断、图暂停；用户 resume 后返回 {confirmed, catalogList}
        answer = interrupt({"catalogList": catalog, "threadId": state.get("threadId") or ""})
        if not (isinstance(answer, dict) and answer.get("confirmed")):
            # 用户取消：不视为失败，返回闲聊式收尾
            _emit("confirm", "done", message="已取消本次生成")
            return {
                **updates,
                "dispatch": [],
                "needLecture": False,
                "reply": "已取消本次生成，有需要随时找我。",
                "outlineConfirmed": True,
            }
        # 用户确认（可能编辑过大纲）：采纳编辑后的 catalogList，级联清空下游产物
        edited = answer.get("catalogList")
        updates.update(_cascade_clear())
        if isinstance(edited, list) and edited:
            enriched = await _ensure_new_module_content(topic_text, edited)
            # 用户编辑后内容可能塞得过多；下游已级联清空，可安全拆页并重编号
            split = await _split_oversized_modules(enriched or edited)
            # 流程页由主管统一判定并作为额外一页插入，整体大纲的原有页不删不并
            decided, _ = await _decide_diagram_catalog(topic_text, split)
            updates["catalogList"] = decided
            updates["diagramDecided"] = True
        # 用户选定的 PPT 样式随确认一起恢复，后续 page_agent 会按它生成每页视觉。
        if isinstance(answer.get("theme"), dict) and answer.get("theme"):
            updates["selectedTheme"] = answer["theme"]
        updates["outlineConfirmed"] = True

        # 确认后直接重走 page/audio（保留既有快照不动）
        stage_of = {name: spec["stage"] for name, spec in AGENT_REGISTRY.items()}
        dispatch = [
            name for name in ("page_agent", "audio_agent")
            if not _over_limit(state, [f"{stage_of[name]}:{name}"])
        ]
        if not dispatch:
            return {**updates, **_fail("页面/音频生成超限")}
        updates.update(_count_updates(state, dispatch, stage_of))
        return {**updates, "dispatch": dispatch}

    # ── 失败短路优先：failMessage 已置 → END ──
    if state.get("failMessage"):
        return {**updates, "dispatch": []}

    # 闲聊 / 不需要讲解：直接收尾（reply 由流式接口按最终状态推送）
    if not need_lecture or intent == "chat":
        if not state.get("reply"):
            updates["reply"] = localized(
                DEFAULT_GREETING, "Hello, I am MAIC. What would you like to learn today?"
            )
        return {**updates, "dispatch": []}

    # ── 冲突处理：事实冲突 → 改派大纲重生成（级联清空下游）──────────────
    conflicts = state.get("conflicts") or []
    if conflicts and done.get("factcheck") and not done.get("quiz"):
        stage_key = f"outline:{_SUPERVISOR_KEY}"
        if _over_limit(state, [stage_key, "outline:outline_agent"]):
            return {**updates, **_fail("事实冲突超限，无法确认课件内容准确性")}
        _emit("outline", "start", message="检测到事实冲突，正在重新生成大纲…")
        updates.update(_cascade_clear())
        updates.update(_count_updates(state, ["outline_agent"], {"outline_agent": "outline"}))
        counts = dict(updates.get("dispatchCounts") or {})
        counts[stage_key] = int(counts.get(stage_key, 0)) + 1
        updates["dispatchCounts"] = counts
        return {**updates, "dispatch": ["outline_agent"]}

    # ── 输出违规处理：改派大纲重生成（级联清空下游）──────────────────────
    if state.get("outputUnsafe") and done.get("assemble"):
        stage_key = f"outline:{_SUPERVISOR_KEY}"
        if _over_limit(state, [stage_key, "outline:outline_agent"]):
            return {**updates, **_fail("课件内容违规且重生成超限")}
        _emit("outline", "start", message="课件内容未过审，正在重新生成…")
        updates.update(_cascade_clear())
        updates["outputUnsafe"] = False
        updates.update(_count_updates(state, ["outline_agent"], {"outline_agent": "outline"}))
        counts = dict(updates.get("dispatchCounts") or {})
        counts[stage_key] = int(counts.get(stage_key, 0)) + 1
        updates["dispatchCounts"] = counts
        return {**updates, "dispatch": ["outline_agent"]}

    # ── 失败页自动重试（受派发上限约束）────────────────────────────────────
    failed = [
        row for row in (state.get("failedPages") or [])
        if isinstance(row, dict) and row.get("ind") is not None
    ]
    pages_ready = done.get("pages") and done.get("audio")
    if failed and pages_ready:
        retry_agents = []
        retry_inds = []
        for row in failed:
            stage = str(row.get("stage") or "pages")
            agent = "audio_agent" if stage == "audio" else "page_agent"
            if not _over_limit(state, [f"{stage}:{agent}"]):
                if agent not in retry_agents:
                    retry_agents.append(agent)
                retry_inds.append(int(row.get("ind")))
        if retry_agents:
            _emit("pages", "start", message="正在重试失败的页面…")
            updates["pageTargets"] = sorted(set(retry_inds))
            updates.update(
                _count_updates(state, retry_agents, {"page_agent": "pages", "audio_agent": "audio"})
            )
            return {**updates, "dispatch": retry_agents}
        # 重试次数用尽：标记失败清单继续组装（终态 partial + failedPages）

    # ── 常规推进：候选 = 确定性推导 ∩ 派发上限内 ───────────────────────────
    # /chat/generate 直接带着用户大纲进入此分支，补写讲稿必须在 page/audio 并发派发前完成
    catalog = updates.get("catalogList") or state.get("catalogList") or []
    enriched = await _ensure_new_module_content(topic_text, catalog)
    if enriched is not None:
        catalog = enriched
        updates["catalogList"] = enriched
    # /chat/generate 直接带用户大纲进入；页面尚未生成时按内容量拆页并重编号，
    # 避免把过多内容挤进一页。已有页面时不拆，防止 ind 与既有产物错位。
    if not (done.get("pages") or (state.get("pageList") or [])):
        split = await _split_oversized_modules(catalog)
        if not state.get("diagramDecided"):
            # 主管统一判定：只有确实存在完整流程才额外新增一页流程图，整体大纲页不删不并
            decided, _ = await _decide_diagram_catalog(topic_text, split)
            updates["catalogList"] = decided
            updates["diagramDecided"] = True
        elif split != catalog:
            updates["catalogList"] = split

    default_agents = _default_next(state)
    stage_of = {name: spec["stage"] for name, spec in AGENT_REGISTRY.items()}
    candidates = [
        name for name in default_agents
        if not _over_limit(state, [f"{stage_of.get(name, name)}:{name}"])
    ]

    if not candidates:
        # 全部阶段完成（或无可派发）→ 收尾
        if not state.get("courseHtml") and state.get("needLecture", True):
            logger.warning("主管收尾时没有课件产物，可能生成链路不完整")
        return {**updates, "dispatch": []}

    dispatch = await _llm_choose(state, candidates) or candidates

    # 重试/定向改页时给 pageTargets 置目标 ind；常规派发清空
    if "page_agent" in dispatch or "audio_agent" in dispatch:
        if state.get("intent") == "revise_page" and state.get("reviseInds"):
            updates["pageTargets"] = [int(ind) for ind in state["reviseInds"]]
        elif "pageTargets" not in updates:
            updates["pageTargets"] = []

    updates.update(_count_updates(state, dispatch, stage_of))
    return {**updates, "dispatch": dispatch}


def _cascade_clear() -> dict:
    """改派 outline 时级联清空下游过期产物（R4）：同一次更新内显式清空。

    reducer 合并语义下写空列表不会清空旧值，因此用 CLEAR_MARKER 标记重置；
    stageDone 里的 None 值表示删除阶段标记（强制相关阶段重走）。
    """
    return {
        "pageList": [],
        "audioList": [],
        "quizList": [CLEAR_MARKER],
        "failedPages": [{CLEAR_MARKER: True}],
        "conflicts": [CLEAR_MARKER],
        "stageDone": {
            "pages": None,
            "audio": None,
            "factcheck": None,
            "quiz": None,
            "assemble": None,
            "safety_output": None,
        },
        "pageTargets": [],
        "outputUnsafe": False,
        # 大纲变了必须重新判定流程页，避免沿用旧决策
        "diagramDecided": False,
        # 停止后恢复旧线程时，不能把上一次的课件产物当成新结果返回
        "courseHtml": "",
        "videoUrl": "",
    }
