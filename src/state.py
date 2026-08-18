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
    # 评审反馈意见
    critique: str
    # 报告是否通过评审
    is_passed: bool
    # 循环计数，防止死循环
    loop_count: int
