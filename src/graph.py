"""图构建与编译：规划 → 双路并行检索 → 合并 → 抓取 → 撰写 → 评审。

fan-out/fan-in 模式：plan 扇出到 web_search 与 rag_search 两个互不依赖的节点，
两者都完成后 merge 才执行；回溯边回到 plan，使评审反馈驱动下一轮重新拆解查询词。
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

    # 串行边：START → plan
    builder.add_edge(START, "plan")

    # fan-out：plan 同时触发两个检索节点（它们互不依赖，只读 search_queries）
    builder.add_edge("plan", "web_search")
    builder.add_edge("plan", "rag_search")

    # fan-in：两个检索节点都完成后，merge 才执行
    builder.add_edge("web_search", "merge")
    builder.add_edge("rag_search", "merge")

    builder.add_edge("merge", "scrape")
    builder.add_edge("scrape", "write_report")
    builder.add_edge("write_report", "critique")

    # 条件边：通过则结束，不通过则回溯到规划节点重新拆解查询词
    def should_continue(state: ResearchState):
        if state["is_passed"]:
            return END
        return "plan"

    builder.add_conditional_edges("critique", should_continue)

    return builder.compile()
