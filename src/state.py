"""主图状态定义：只保留跨子图流转的字段。

子图内部字段（search_queries / web_results / rag_results / scraped_urls /
quality_passed / rewrite_count）定义在各自子图的 State 中，
不会泄漏到主图，实现状态隔离。
"""
from typing import List, TypedDict


class ResearchState(TypedDict):
    """主图全局状态（子图之间通过同名字段传递数据）。"""

    # 用户输入的调研主题（全程不变）
    topic: str

    # ---- 子图中转字段（检索子图写 → 打磨子图读）----
    # 合并后的统一素材池（元素含 source 字段："web" | "rag"）
    search_results: List[dict]
    # 抓取到的网页正文
    scraped_contents: List[str]
    # 报告正文（检索子图写初稿，打磨子图覆盖终稿）
    report: str

    # ---- 外层循环控制字段 ----
    # 信息评审反馈（critique 节点写，检索子图读）
    critique: str
    # 信息是否充分（critique 节点写，主图条件边读）
    is_passed: bool
    # 质量差是否因为缺信息（打磨子图写，主图条件边 + 检索子图读）
    needs_more_info: bool
    # 质量评审反馈（打磨子图写，检索子图逃逸时读）
    quality_feedback: str
    # 检索轮次计数，防死循环（检索子图写，critique 节点读）
    loop_count: int
