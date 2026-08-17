"""图构建与编译：串联节点、定义条件边，形成「规划→检索→抓取→撰写→评审」的单循环工作流。

对齐官方模板：先规划查询词（plan），再抓取正文（scrape）；
回溯边回到 plan，使评审反馈能驱动下一轮重新拆解查询词。
"""
from langgraph.graph import StateGraph, START, END

from .state import ResearchState
from .nodes import plan_node, search_node, scrape_node, write_report_node, critique_node


def build_base_graph():
    """构建并编译基准图。"""
    builder = StateGraph(ResearchState)

    # 注册所有节点
    builder.add_node("plan", plan_node)
    builder.add_node("search", search_node)
    builder.add_node("scrape", scrape_node)
    builder.add_node("write_report", write_report_node)
    builder.add_node("critique", critique_node)

    # 定义串行边
    builder.add_edge(START, "plan")
    builder.add_edge("plan", "search")
    builder.add_edge("search", "scrape")
    builder.add_edge("scrape", "write_report")
    builder.add_edge("write_report", "critique")

    # 定义条件边：通过则结束，不通过则回溯到规划节点重新拆解查询词
    def should_continue(state: ResearchState):
        if state["is_passed"]:
            return END
        return "plan"

    builder.add_conditional_edges("critique", should_continue)

    # 编译生成可执行图
    return builder.compile()
