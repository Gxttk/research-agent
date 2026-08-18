"""图构建与编译：规划 → 双路并行检索 → 合并 → 抓取 → 撰写 → 双评审。

两套循环：
- 外层（资料补全）：critique 判信息不足 → 回溯 plan 重搜
- 内层（文本质量）：quality_review 判写得差 → 回溯 write 重写；判缺数据 → 逃逸回 plan 补搜
"""
from langgraph.graph import StateGraph, START, END

from .state import ResearchState
from .nodes import (
    plan_node,
    web_search_node,
    rag_search_node,
    merge_node,
    scrape_node,
    write_report_node,
    critique_node,
    quality_review_node,
)


def build_base_graph():
    """构建并编译图。"""
    builder = StateGraph(ResearchState)

    # 注册所有节点
    builder.add_node("plan", plan_node)
    builder.add_node("web_search", web_search_node)
    builder.add_node("rag_search", rag_search_node)
    builder.add_node("merge", merge_node)
    builder.add_node("scrape", scrape_node)
    builder.add_node("write_report", write_report_node)
    builder.add_node("critique", critique_node)
    builder.add_node("quality_review", quality_review_node)

    # 串行边：START → plan
    builder.add_edge(START, "plan")

    # fan-out：plan 同时触发两个检索节点
    builder.add_edge("plan", "web_search")
    builder.add_edge("plan", "rag_search")

    # fan-in：两个检索节点都完成后 merge 才执行
    builder.add_edge("web_search", "merge")
    builder.add_edge("rag_search", "merge")

    builder.add_edge("merge", "scrape")
    builder.add_edge("scrape", "write_report")
    builder.add_edge("write_report", "critique")

    # 条件边1：信息评审——信息不足回溯 plan，信息充足进入质量评审
    def should_continue_info(state: ResearchState):
        if state["is_passed"]:
            return "quality_review"
        return "plan"

    builder.add_conditional_edges("critique", should_continue_info)

    # 条件边2：质量评审——缺数据逃逸回 plan / 合格结束 / 写作问题重写
    def should_continue_quality(state: ResearchState):
        if state["needs_more_info"]:
            return "plan"
        if state["quality_passed"]:
            return END
        return "write_report"

    builder.add_conditional_edges("quality_review", should_continue_quality)

    return builder.compile()
