"""主图构建：检索子图 → critique 门卫 → 打磨子图 → 人工审核，外层循环由主图控制。

三层职责分离：
- 检索子图：拿素材 + 写初稿
- critique（主图门卫）：评信息够不够，决定重搜还是进打磨
- 打磨子图：质量评审 + 重写迭代，缺数据时逃逸回检索
- human_review：人在回路，报告最终输出前人工审核
"""
from langgraph.graph import StateGraph, START, END

from .state import ResearchState
from .nodes import critique_node, human_review_node, MAX_SEARCH_LOOPS
from .subgraphs.research import build_research_subgraph
from .subgraphs.polish import build_polish_subgraph


def build_base_graph(checkpointer=None):
    """构建并编译主图。

    Args:
        checkpointer: 持久化存储器（PostgresSaver / MemorySaver 等），
                      由调用方管理连接生命周期，传入 None 则不持久化。
    """
    builder = StateGraph(ResearchState)

    # 编译子图，作为主图节点
    research_subgraph = build_research_subgraph()
    polish_subgraph = build_polish_subgraph()

    # 注册节点
    builder.add_node("research", research_subgraph)
    builder.add_node("critique", critique_node)
    builder.add_node("polish", polish_subgraph)
    builder.add_node("human_review", human_review_node)

    # 主流程：检索 → 信息评审 → 打磨 → 人工审核
    builder.add_edge(START, "research")
    builder.add_edge("research", "critique")

    # 条件边1：信息评审——不足回检索重搜，充足进打磨
    def should_continue_info(state: ResearchState):
        if state["is_passed"]:
            return "polish"
        return "research"

    builder.add_conditional_edges("critique", should_continue_info)

    # 条件边2：打磨完成后——缺数据逃逸回检索补搜，正常进人工审核
    def after_polish(state: ResearchState):
        if state.get("needs_more_info"):
            return "research"
        return "human_review"

    builder.add_conditional_edges("polish", after_polish)

    # 条件边3：人工审核——有修改意见回打磨子图重写，通过则结束
    def after_human_review(state: ResearchState):
        if state.get("quality_feedback", "").strip():
            return "polish"
        return END

    builder.add_conditional_edges("human_review", after_human_review)

    return builder.compile(checkpointer=checkpointer)
