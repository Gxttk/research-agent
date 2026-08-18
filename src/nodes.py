"""核心业务节点：规划 → 双路检索 → 合并 → 抓取 → 撰写 → 评审。"""
import json
import re
from typing import Any, Dict, List

from langchain_core.prompts import ChatPromptTemplate

from .state import ResearchState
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
def plan_node(state: ResearchState) -> Dict[str, Any]:
    """把主题（结合上轮评审反馈）拆解成多个互补的搜索查询词。"""
    topic = state["topic"]
    critique = state.get("critique", "")

    feedback = ""
    if critique:
        feedback = (
            f"\n上一轮评审指出以下信息缺口，请针对性地补充新的查询词：{critique}"
        )

    prompt = ChatPromptTemplate.from_template(
        """你是一名资深调研规划师。请围绕主题「{topic}」拆解出 {n} 个角度互补的搜索查询词。{feedback}

要求：
- 每个查询词独立、具体，覆盖不同维度（如数据、评价、竞品对比、趋势等）
- 直接输出 JSON 数组字符串，形如 ["查询词1", "查询词2"]

请输出："""
    )

    result = (prompt | get_llm()).invoke(
        {"topic": topic, "n": NUM_QUERIES, "feedback": feedback}
    )
    queries = _parse_queries(result.content, fallback=[topic])
    return {"search_queries": queries}


# ------------------------------
# 节点2：网页检索（只读 search_queries，写 web_results）
# ------------------------------
def web_search_node(state: ResearchState) -> Dict[str, Any]:
    """遍历查询词调用 Tavily，结果按 URL 去重后写入 web_results。"""
    queries = state.get("search_queries") or [state["topic"]]

    seen_urls = set()
    results = []
    for q in queries:
        raw = get_search_tool().invoke(q)
        fetched = raw.get("results", []) if isinstance(raw, dict) else []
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

    return {"web_results": results}


# ------------------------------
# 节点3：本地 RAG 检索（只读 search_queries，写 rag_results）
# ------------------------------
def rag_search_node(state: ResearchState) -> Dict[str, Any]:
    """遍历查询词检索本地知识库，结果去重后写入 rag_results。"""
    queries = state.get("search_queries") or [state["topic"]]

    seen = set()
    results = []
    for q in queries:
        try:
            hits = rag_retrieve(q, top_k=3)
        except Exception:
            # RAG 检索失败不阻断流程（可能是 Milvus 未启动等）
            hits = []
        for h in hits:
            key = h["url"]
            if key not in seen:
                seen.add(key)
                results.append(h)

    return {"rag_results": results}


# ------------------------------
# 节点4：合并（fan-in，统一格式 + 去重）
# ------------------------------
def merge_node(state: ResearchState) -> Dict[str, Any]:
    """合并两路结果：打 source 标签、按 url 去重、写入统一素材池。"""
    existing = state.get("search_results", [])
    existing_urls = {r["url"] for r in existing}

    merged = []
    for r in state.get("web_results", []):
        if r["url"] not in existing_urls:
            merged.append({**r, "source": "web"})
    for r in state.get("rag_results", []):
        if r["url"] not in existing_urls:
            merged.append({**r, "source": "rag"})

    return {
        "search_results": existing + merged,
        "loop_count": state.get("loop_count", 0) + 1,
    }


# ------------------------------
# 节点5：网页正文抓取（只抓 web 来源，RAG 片段已含完整内容）
# ------------------------------
def scrape_node(state: ResearchState) -> Dict[str, Any]:
    """只对网页来源（source == web）的 URL 抓取正文，RAG 片段跳过。"""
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
        except Exception:
            # 抓取失败不阻断流程，撰写节点会回退使用摘要
            pass

    scraped_urls.update(new_urls)
    return {
        "scraped_urls": list(scraped_urls),
        "scraped_contents": scraped_contents,
    }


# ------------------------------
# 节点6：撰写调研报告
# ------------------------------
def write_report_node(state: ResearchState) -> Dict[str, Any]:
    """基于网页正文 + 本地知识片段生成调研报告。"""
    topic = state["topic"]
    scraped_contents = state.get("scraped_contents", [])
    search_results = state.get("search_results", [])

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

    prompt = ChatPromptTemplate.from_template(
        """你是专业行业研究员，请基于以下检索资料，围绕主题「{topic}」撰写结构清晰的调研报告。
要求：结构完整、逻辑严谨，所有信息必须来自给定资料，禁止编造。

检索资料：
{context}

请直接输出完整的调研报告正文。"""
    )

    report = (prompt | get_llm()).invoke({"topic": topic, "context": context}).content
    return {"report": report}


# ------------------------------
# 节点7：报告评审（判断是否回溯重搜）
# ------------------------------
def critique_node(state: ResearchState) -> Dict[str, Any]:
    """评审报告信息完整性，给出是否通过结论。"""
    topic = state["topic"]
    report = state["report"]
    loop_count = state.get("loop_count", 0)
    max_loop = 3  # 最大循环次数，防止死循环

    prompt = ChatPromptTemplate.from_template(
        """你是严格的报告评审专家，请评审以下报告是否充分覆盖主题「{topic}」。
严格按 JSON 格式输出，仅包含两个字段：
- is_passed: bool，信息充足为 true，有明显缺口为 false
- critique: string，具体的缺失信息点和改进方向

调研报告内容：
{report}"""
    )

    result = (prompt | get_llm()).invoke({"topic": topic, "report": report})

    try:
        parsed = _extract_json(result.content)
        is_passed = bool(parsed.get("is_passed", True))
        critique = parsed.get("critique", "")
    except Exception:
        is_passed = True
        critique = "评审解析异常，默认通过"

    if loop_count >= max_loop:
        is_passed = True
        critique += "（已达最大检索次数，强制结束）"

    return {"is_passed": is_passed, "critique": critique}
