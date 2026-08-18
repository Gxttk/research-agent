"""主图构建：检索子图 → critique 门卫 → 打磨子图，外层循环由主图控制。

三层职责分离：
- 检索子图：拿素材 + 写初稿
- critique（主图门卫）：评信息够不够，决定重搜还是进打磨
- 打磨子图：质量评审 + 重写迭代，缺数据时逃逸回检索
"""
from langgraph.graph import StateGraph, START, END

from .state import ResearchState
from .nodes import critique_node, MAX_SEARCH_LOOPS
from .subgraphs.research import build_research_subgraph
from .subgraphs.polish import build_polish_subgraph


def build_base_graph():
    """构建并编译主图。"""
    builder = StateGraph(ResearchState)

    # 编译子图，作为主图节点
    research_subgraph = build_research_subgraph()
    polish_subgraph = build_polish_subgraph()

    # 注册节点
    builder.add_node("research", research_subgraph)
    builder.add_node("critique", critique_node)
    builder.add_node("polish", polish_subgraph)

    # 主流程：检索 → 信息评审 → 打磨
    builder.add_edge(START, "research")
    builder.add_edge("research", "critique")

    # 条件边1：信息评审——不足回检索重搜，充足进打磨
    def should_continue_info(state: ResearchState):
        if state["is_passed"]:
            return "polish"
        return "research"

    builder.add_conditional_edges("critique", should_continue_info)

    # 条件边2：打磨后——缺数据且未达上限则逃逸回检索，否则结束
    def should_continue_polish(state: ResearchState):
        if state.get("needs_more_info") and state.get("loop_count", 0) < MAX_SEARCH_LOOPS:
            return "research"
        return END

    builder.add_conditional_edges("polish", should_continue_polish)

    return builder.compile()
