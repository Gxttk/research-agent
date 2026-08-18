"""打磨子图：质量评审 → 重写迭代（内层循环）。

职责：输入报告初稿和素材，从逻辑、结构、表达三维度评审写作质量；
不合格则带反馈重写，直到质量达标、发现缺数据（逃逸）或达到最大重写次数。
入口节点是 quality_review（初稿已由检索子图写好），不是 write_report。
"""
from typing import List, TypedDict

from langgraph.graph import StateGraph, START, END

from ..nodes import write_report_node, quality_review_node


class PolishSubgraphState(TypedDict):
    """打磨子图的独立状态。

    输入字段（主图传入）：topic / search_results / scraped_contents / report
    输出字段（返回主图）：report / needs_more_info / quality_feedback
    内部字段：quality_passed / rewrite_count
    """

    # ---- 输入 ----
    topic: str
    search_results: List[dict]
    scraped_contents: List[str]
    report: str

    # ---- 内部 ----
    quality_feedback: str
    quality_passed: bool
    rewrite_count: int

    # ---- 输出 ----
    needs_more_info: bool


def build_polish_subgraph():
    """构建并编译打磨子图。"""
    builder = StateGraph(PolishSubgraphState)

    # 注册节点
    builder.add_node("quality_review", quality_review_node)
    builder.add_node("write_report", write_report_node)

    # 入口直接进质量评审（初稿已由检索子图写好）
    builder.add_edge(START, "quality_review")

    # 条件边：缺数据直接退出 / 合格退出 / 不合格重写
    def should_rewrite(state):
        # 优先级：缺数据逃逸 > 质量合格 > 重写
        if state.get("needs_more_info"):
            return END
        if state.get("quality_passed"):
            return END
        return "write_report"

    builder.add_conditional_edges("quality_review", should_rewrite)

    # 重写完回到质量评审，形成内层循环
    builder.add_edge("write_report", "quality_review")

    return builder.compile()
