"""大模型与搜索工具的统一初始化入口。

所有节点通过 get_llm() / get_search_tool() 复用同一实例，
后续阶段扩展（并行检索、RAG 分支）时，只需在此处增加新的工厂函数。
"""
import os

from dotenv import load_dotenv
from langchain_deepseek import ChatDeepSeek
from langchain_tavily import TavilyExtract, TavilySearch

# 显式指定 UTF-8 读取 .env，避免 Windows 中文系统默认 GBK 解码报错
load_dotenv(encoding="utf-8")

_llm = None
_search_tool = None
_extract_tool = None


def get_llm() -> ChatDeepSeek:
    """初始化 DeepSeek 大模型（默认 deepseek-chat，可替换为其他服务商）。

    使用懒加载：首次调用时才实例化，避免 import 阶段因缺密钥直接崩溃。
    """
    global _llm
    if _llm is None:
        _llm = ChatDeepSeek(
            model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
            api_key=os.getenv("DEEPSEEK_API_KEY"),
            temperature=0.3,
        )
    return _llm


def get_search_tool(max_results: int = 5) -> TavilySearch:
    """初始化 Tavily 联网搜索工具。

    API Key 从环境变量 TAVILY_API_KEY 读取（langchain-tavily 0.2.x 的新版约定）。
    """
    global _search_tool
    if _search_tool is None:
        if not os.getenv("TAVILY_API_KEY"):
            raise RuntimeError(
                "未检测到 TAVILY_API_KEY，请先到 https://tavily.com 注册并在 .env 中填写后再运行。"
            )
        _search_tool = TavilySearch(
            max_results=max_results,
            search_depth="basic",
        )
    return _search_tool


def get_extract_tool() -> TavilyExtract:
    """初始化 Tavily 网页正文抓取工具（复用 TAVILY_API_KEY）。"""
    global _extract_tool
    if _extract_tool is None:
        if not os.getenv("TAVILY_API_KEY"):
            raise RuntimeError(
                "未检测到 TAVILY_API_KEY，请先到 https://tavily.com 注册并在 .env 中填写后再运行。"
            )
        _extract_tool = TavilyExtract(extract_depth="basic")
    return _extract_tool
