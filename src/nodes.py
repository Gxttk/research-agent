"""核心业务节点：规划 → 双路检索 → 合并 → 抓取 → 撰写 → 信息评审 → 质量评审 → 人工审核。"""
import json
import re
from typing import Any, Dict, List

from langchain_core.prompts import ChatPromptTemplate
from langgraph.types import interrupt
from loguru import logger

from .utils.llm import get_llm, get_search_tool, get_extract_tool
from .utils.rag import retrieve as rag_retrieve

# 单条摘要最大截断长度
MAX_SNIPPET_LEN = 800
# 每轮抓取正文的 URL 数量上限
MAX_SCRAPE_URLS = 4
# 单篇正文最大保留长度
MAX_SCRAPED_LEN = 2500
# 撰写节点拼接上下文的总长度上限
MAX_CONTEXT_LEN = 12000
# 每轮拆解的查询词数量
NUM_QUERIES = 4
# 内层循环最大重写次数（防死循环）
MAX_REWRITES = 2
# 外层循环最大检索轮次（防死循环）
MAX_SEARCH_LOOPS = 3
# 素材池最大条数（状态裁剪，防 token 爆炸）
MAX_SEARCH_RESULTS = 20


def _clean_text(text: str) -> str:
    """去掉 markdown 代码块包裹等多余符号。"""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    return text


def _extract_json(text: str) -> dict:
    """从 LLM 输出中稳健地解析 JSON 对象。"""
    text = _clean_text(text)
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def _parse_queries(text: str, fallback: List[str]) -> List[str]:
    """从 LLM 输出中解析查询词列表，失败则回退到默认值。"""
    text = _clean_text(text)
    start, end = text.find("["), text.rfind("]")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return [str(q) for q in data if str(q).strip()]
    except Exception:
        pass
    return fallback


# ------------------------------
# 节点1：查询规划（把主题拆成多个搜索词）
# ------------------------------
def plan_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """把主题（结合上轮评审反馈）拆解成多个互补的搜索查询词。"""
    logger.info("[plan] 规划搜索词...")
    topic = state["topic"]

    # 反馈有两个来源：信息评审（critique）说信息不足，质量评审（quality_feedback）说缺数据
    feedback_parts = []
    if not state.get("is_passed", True) and state.get("critique", "").strip():
        feedback_parts.append(f"信息缺口：{state['critique']}")
    if state.get("needs_more_info") and state.get("quality_feedback", "").strip():
        feedback_parts.append(f"需补充的数据：{state['quality_feedback']}")

    feedback = ""
    if feedback_parts:
        feedback = (
            "\n上一轮评审指出以下缺口，请针对性地生成新的查询词：\n"
            + "\n".join(feedback_parts)
        )

    prompt = ChatPromptTemplate.from_template(
        """你是一名资深调研规划师。请围绕主题「{topic}」拆解出 {n} 个角度互补的搜索查询词。{feedback}

要求：
- 每个查询词独立、具体，覆盖不同维度（如数据、评价、竞品对比、趋势等）
- 直接输出 JSON 数组字符串，形如 ["查询词1", "查询词2"]

请输出："""
    )

    try:
        result = (prompt | get_llm()).invoke(
            {"topic": topic, "n": NUM_QUERIES, "feedback": feedback}
        )
        queries = _parse_queries(result.content, fallback=[topic])
    except Exception as e:
        logger.warning(f"[plan] LLM 调用失败，回退到主题本身作为查询词: {e}")
        queries = [topic]
    return {"search_queries": queries}


# ------------------------------
# 节点2：网页检索（只读 search_queries，写 web_results）
# ------------------------------
def web_search_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """遍历查询词调用 Tavily，结果按 URL 去重后写入 web_results。"""
    logger.info("[web_search] 网页检索中...")
    queries = state.get("search_queries") or [state["topic"]]

    seen_urls = set()
    results = []
    for i, q in enumerate(queries, 1):
        logger.info(f"  web_search ({i}/{len(queries)}): {q[:30]}...")
        try:
            raw = get_search_tool().invoke(q)
            fetched = raw.get("results", []) if isinstance(raw, dict) else []
        except Exception as e:
            logger.warning(f"  web_search 查询失败（已跳过）: {q[:30]}... 错误: {e}")
            continue
        for item in fetched:
            url = item.get("url", "")
            if url and url not in seen_urls:
                seen_urls.add(url)
                results.append(
                    {
                        "title": item.get("title", ""),
                        "url": url,
                        "content": (item.get("content") or "")[:MAX_SNIPPET_LEN],
                    }
                )

    logger.info(f"  web_search 搜到 {len(results)} 条结果")
    return {"web_results": results}


# ------------------------------
# 节点3：本地 RAG 检索（只读 search_queries，写 rag_results）
# ------------------------------
def rag_search_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """遍历查询词检索本地知识库，结果去重后写入 rag_results。"""
    logger.info("[rag_search] 本地知识库检索中...")
    queries = state.get("search_queries") or [state["topic"]]

    seen = set()
    results = []
    for i, q in enumerate(queries, 1):
        logger.info(f"  rag_search ({i}/{len(queries)}): {q[:30]}...")
        try:
            hits = rag_retrieve(q, top_k=3)
        except Exception as e:
            logger.warning(f"  rag_search 检索失败（已跳过，可能是 Milvus 未启动）: {e}")
            hits = []
        for h in hits:
            key = h["url"]
            if key not in seen:
                seen.add(key)
                results.append(h)

    logger.info(f"  rag_search 搜到 {len(results)} 条结果")
    return {"rag_results": results}


# ------------------------------
# 节点4：合并（fan-in，统一格式 + 去重 + 状态裁剪）
# ------------------------------
def merge_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """合并两路结果：打 source 标签、按 url 去重、状态裁剪、写入统一素材池。"""
    logger.info("[merge] 合并两路素材...")
    existing = state.get("search_results", [])
    existing_urls = {r["url"] for r in existing}

    merged = []
    for r in state.get("web_results", []):
        if r["url"] not in existing_urls:
            merged.append({**r, "source": "web"})
    for r in state.get("rag_results", []):
        if r["url"] not in existing_urls:
            merged.append({**r, "source": "rag"})

    all_results = existing + merged

    # 状态裁剪：超过上限时，优先保留已抓取正文的素材，新素材次之
    if len(all_results) > MAX_SEARCH_RESULTS:
        scraped_set = set(state.get("scraped_urls", []))
        scraped = [r for r in all_results if r["url"] in scraped_set]
        unscraped = [r for r in all_results if r["url"] not in scraped_set]
        keep_unscraped = MAX_SEARCH_RESULTS - len(scraped)
        if keep_unscraped > 0:
            all_results = scraped + unscraped[-keep_unscraped:]
        else:
            all_results = scraped[-MAX_SEARCH_RESULTS:]
        logger.info(
            f"[merge] 素材裁剪: {len(existing) + len(merged)} → {len(all_results)} 条"
        )

    return {
        "search_results": all_results,
        "loop_count": state.get("loop_count", 0) + 1,
        # 重置内层循环状态：新素材来了，质量闭环从头开始
        "rewrite_count": 0,
        "quality_feedback": "",
        "quality_passed": False,
        "needs_more_info": False,
    }


# ------------------------------
# 节点5：网页正文抓取（只抓 web 来源，RAG 片段已含完整内容）
# ------------------------------
def scrape_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """只对网页来源（source == web）的 URL 抓取正文，RAG 片段跳过。"""
    logger.info("[scrape] 抓取网页正文...")
    results = state.get("search_results", [])
    scraped_urls = set(state.get("scraped_urls", []))
    scraped_contents = list(state.get("scraped_contents", []))

    new_urls = [
        r["url"]
        for r in results
        if r.get("source") == "web"
        and r.get("url")
        and r["url"] not in scraped_urls
    ][:MAX_SCRAPE_URLS]

    if new_urls:
        try:
            raw = get_extract_tool().invoke({"urls": new_urls})
            extracted = raw.get("results", []) if isinstance(raw, dict) else []
            for item in extracted:
                content = (item.get("raw_content") or item.get("content") or "").strip()
                if content:
                    scraped_contents.append(content[:MAX_SCRAPED_LEN])
            logger.info(f"  scrape 成功抓取 {len(scraped_contents)} 篇正文")
        except Exception as e:
            logger.warning(f"  scrape 抓取失败（将回退使用摘要）: {e}")

    scraped_urls.update(new_urls)
    return {
        "scraped_urls": list(scraped_urls),
        "scraped_contents": scraped_contents,
    }


# ------------------------------
# 节点6：撰写调研报告
# ------------------------------
def write_report_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """基于网页正文 + 本地知识片段生成调研报告；带 quality_feedback 时为重写。"""
    is_rewrite = bool(state.get("quality_feedback", "").strip())
    logger.info(f"[write_report] {'重写报告' if is_rewrite else '撰写初稿'}...")
    topic = state["topic"]
    scraped_contents = state.get("scraped_contents", [])
    search_results = state.get("search_results", [])
    quality_feedback = state.get("quality_feedback", "")
    rewrite_count = state.get("rewrite_count", 0)

    parts = []
    for i, c in enumerate(scraped_contents):
        parts.append(f"【网页正文 {i + 1}】\n{c}")
    rag_chunks = [r["content"] for r in search_results if r.get("source") == "rag"]
    for i, c in enumerate(rag_chunks):
        parts.append(f"【本地知识库片段 {i + 1}】\n{c}")

    context = "\n\n".join(parts)
    if not context:
        # 回退：用网页摘要
        context = "\n\n".join(
            f"来源{i + 1}: {r['title']}\n内容摘要: {r['content']}\n链接: {r['url']}"
            for i, r in enumerate(search_results)
        )
    if len(context) > MAX_CONTEXT_LEN:
        context = context[-MAX_CONTEXT_LEN:]

    # 判断是否重写（有质量反馈即视为重写）
    is_rewrite = bool(quality_feedback.strip())
    if is_rewrite:
        rewrite_instruction = (
            f"\n\n本次为重写。请根据以下评审改进意见，针对性优化报告：\n{quality_feedback}"
        )
    else:
        rewrite_instruction = ""

    prompt = ChatPromptTemplate.from_template(
        """你是专业行业研究员，请基于以下检索资料，围绕主题「{topic}」撰写结构清晰的调研报告。
要求：结构完整、逻辑严谨，所有信息必须来自给定资料，禁止编造。{rewrite_instruction}

检索资料：
{context}

请直接输出完整的调研报告正文。"""
    )

    try:
        report = (prompt | get_llm()).invoke(
            {"topic": topic, "context": context, "rewrite_instruction": rewrite_instruction}
        ).content
    except Exception as e:
        logger.error(f"[write_report] LLM 调用失败: {e}")
        report = f"报告生成失败（LLM 调用异常: {e}），请稍后重试。"

    # 重写时才累加 rewrite_count，第一次撰写不算
    new_rewrite_count = rewrite_count + 1 if is_rewrite else rewrite_count
    return {"report": report, "rewrite_count": new_rewrite_count}


# ------------------------------
# 节点7：报告评审（判断是否回溯重搜）
# ------------------------------
def critique_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """评审报告信息完整性，给出是否通过结论。"""
    logger.info("[critique] 信息完整性评审...")
    topic = state["topic"]
    report = state["report"]
    loop_count = state.get("loop_count", 0)

    prompt = ChatPromptTemplate.from_template(
        """你是严格的报告评审专家，请评审以下报告是否充分覆盖主题「{topic}」。
严格按 JSON 格式输出，仅包含两个字段：
- is_passed: bool，信息充足为 true，有明显缺口为 false
- critique: string，具体的缺失信息点和改进方向

调研报告内容：
{report}"""
    )

    try:
        result = (prompt | get_llm()).invoke({"topic": topic, "report": report})
        parsed = _extract_json(result.content)
        is_passed = bool(parsed.get("is_passed", True))
        critique = parsed.get("critique", "")
    except Exception as e:
        logger.warning(f"[critique] 评审失败，默认通过: {e}")
        is_passed = True
        critique = "评审解析异常，默认通过"

    if loop_count >= MAX_SEARCH_LOOPS:
        is_passed = True
        critique += "（已达最大检索次数，强制结束）"

    return {"is_passed": is_passed, "critique": critique}


# ------------------------------
# 节点8：文本质量评审（内层循环的评估器）
# ------------------------------
def quality_review_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """围绕主题从逻辑、结构、表达三维度评审写作质量，并判断质量差是否因缺信息。"""
    logger.info("[quality_review] 文本质量评审...")
    topic = state["topic"]
    report = state["report"]
    rewrite_count = state.get("rewrite_count", 0)

    prompt = ChatPromptTemplate.from_template(
        """你是严格的报告质量评审专家。请围绕调研主题「{topic}」，从「逻辑严谨性、结构清晰度、表达专业性」三个维度评审以下调研报告。

请严格按 JSON 格式输出，仅包含三个字段：
- quality_passed: bool，质量合格为 true，有明显写作问题为 false
- needs_more_info: bool，若质量差的主要原因是检索素材里缺少关键信息（而非写作水平）为 true
- quality_feedback: string，具体改进意见（若缺信息，说明缺什么信息）

调研报告内容：
{report}"""
    )

    try:
        result = (prompt | get_llm()).invoke({"topic": topic, "report": report})
        parsed = _extract_json(result.content)
        quality_passed = bool(parsed.get("quality_passed", True))
        needs_more_info = bool(parsed.get("needs_more_info", False))
        quality_feedback = parsed.get("quality_feedback", "")
    except Exception as e:
        logger.warning(f"[quality_review] 评审失败，默认通过: {e}")
        quality_passed = True
        needs_more_info = False
        quality_feedback = "质量评审解析异常，默认通过"

    # 内层防死循环：达到最大重写次数强制通过
    if rewrite_count >= MAX_REWRITES:
        quality_passed = True
        needs_more_info = False
        quality_feedback += "（已达最大重写次数，强制通过）"

    return {
        "quality_passed": quality_passed,
        "needs_more_info": needs_more_info,
        "quality_feedback": quality_feedback,
    }


# ------------------------------
# 节点9：人工审核（人在回路，Interrupt 中断）
# ------------------------------
def human_review_node(state: Dict[str, Any]) -> Dict[str, Any]:
    """报告最终输出前暂停，等待人工审核；通过则结束，补充意见则回打磨子图重写。"""
    logger.info("[human_review] 等待人工审核...")
    review = interrupt({
        "report": state["report"],
        "question": "请审核报告：回复'通过'结束，或输入具体修改意见",
    })
    # 恢复执行后，review 是用户传入的字符串
    if isinstance(review, str) and review.strip() == "通过":
        logger.info("[human_review] 审核通过")
        return {"quality_feedback": ""}  # 显式清空，避免条件边误判回打磨子图
    logger.info("[human_review] 收到修改意见，返回打磨子图重写")
    return {"quality_feedback": str(review)}
