"""图共享状态定义：所有节点输入输出的统一数据契约。"""
from typing import List, TypedDict


class ResearchState(TypedDict):
    """调研 Agent 的全局状态。

    每个节点返回的字典会自动合并回该状态（只更新返回中出现的键），
    这是 LangGraph 数据流转的核心机制。
    """

    # 用户输入的调研主题
    topic: str
    # 规划节点拆解出的搜索查询词
    search_queries: List[str]
    # 网页检索结果（每轮独立，merge 后并入 search_results）
    web_results: List[dict]
    # 本地 RAG 检索结果（每轮独立，merge 后并入 search_results）
    rag_results: List[dict]
    # 合并后的统一素材池（元素含 source 字段："web" | "rag"）
    search_results: List[dict]
    # 已抓取正文的 url，避免重复抓取
    scraped_urls: List[str]
    # 抓取到的网页正文
    scraped_contents: List[str]
    # 生成的报告正文
    report: str

    # ---- 外层循环：资料补全 ----
    # 信息评审反馈（缺什么信息）
    critique: str
    # 信息是否充分
    is_passed: bool
    # 检索轮次计数，防死循环
    loop_count: int

    # ---- 内层循环：文本质量闭环 ----
    # 质量评审反馈（写作改进意见 / 缺什么数据）
    quality_feedback: str
    # 质量是否合格
    quality_passed: bool
    # 质量差是否因为缺信息（逃逸开关）
    needs_more_info: bool
    # 重写次数计数，防死循环
    rewrite_count: int
