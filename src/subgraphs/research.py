"""检索子图：查询规划 → 双路并行检索 → 合并 → 正文抓取 → 初稿撰写。

职责：输入主题和评审反馈，输出检索素材、网页正文和报告初稿。
本图为一次性 DAG（无内部循环），外层循环由主图控制。
"""
from typing import List, TypedDict

from langgraph.graph import StateGraph, START, END

from ..nodes import (
    plan_node,
    web_search_node,
    rag_search_node,
    merge_node,
    scrape_node,
    write_report_node,
)


class ResearchSubgraphState(TypedDict):
    """检索子图的独立状态。

    输入字段（主图传入）：topic / is_passed / critique / needs_more_info / quality_feedback
    输出字段（返回主图）：search_results / scraped_contents / report / loop_count
    内部字段：search_queries / web_results / rag_results / scraped_urls / rewrite_count / quality_passed
    """

    # ---- 输入 ----
    topic: str
    is_passed: bool
    critique: str
    needs_more_info: bool
    quality_feedback: str

    # ---- 内部 ----
    search_queries: List[str]
    web_results: List[dict]
    rag_results: List[dict]
    scraped_urls: List[str]
    rewrite_count: int
    quality_passed: bool

    # ---- 输出 ----
    search_results: List[dict]
    scraped_contents: List[str]
    report: str
    loop_count: int


def build_research_subgraph():
    """构建并编译检索子图。"""
    builder = StateGraph(ResearchSubgraphState)

    # 注册节点
    builder.add_node("plan", plan_node)
    builder.add_node("web_search", web_search_node)
    builder.add_node("rag_search", rag_search_node)
    builder.add_node("merge", merge_node)
    builder.add_node("scrape", scrape_node)
    builder.add_node("write_report", write_report_node)

    # 串行边
    builder.add_edge(START, "plan")

    # fan-out：plan 同时触发两路检索
    builder.add_edge("plan", "web_search")
    builder.add_edge("plan", "rag_search")

    # fan-in：两路都完成后 merge
    builder.add_edge("web_search", "merge")
    builder.add_edge("rag_search", "merge")

    # 合并后抓正文，再写初稿
    builder.add_edge("merge", "scrape")
    builder.add_edge("scrape", "write_report")
    builder.add_edge("write_report", END)

    return builder.compile()
