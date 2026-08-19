"""流式入口：astream_events 统一处理节点进度 + LLM 打字机 + 中断恢复。

用法：python run_async.py "调研主题"
效果：节点开始/完成实时打印，write_report 生成报告时逐字输出，
      human_review 处中断等待人工审核，输入后开启新流继续。
"""
import asyncio
import os
import re
import selectors
import sys
import uuid
from datetime import datetime
from pathlib import Path

# Windows 控制台默认 GBK，强制 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from dotenv import load_dotenv
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from loguru import logger

from src.graph import build_base_graph

load_dotenv()

# 配置 loguru：简洁格式，只显示消息内容
logger.remove()
logger.add(sys.stderr, level="INFO", format="{message}")


def _safe_filename(name: str, max_len: int = 40) -> str:
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return name[:max_len] or "report"


async def main():
    topic = sys.argv[1] if len(sys.argv) > 1 else "2026年AI Agent行业发展现状与未来趋势"

    thread_id = f"session-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    print(f"会话 ID：{thread_id}")
    print(f"调研主题：{topic}\n")

    initial_state = {
        "topic": topic,
        "search_results": [],
        "scraped_contents": [],
        "report": "",
        "critique": "",
        "is_passed": False,
        "needs_more_info": False,
        "quality_feedback": "",
        "loop_count": 0,
    }

    dsn = os.getenv("POSTGRES_DSN")
    async with AsyncPostgresSaver.from_conn_string(dsn) as checkpointer:
        await checkpointer.setup()
        graph = build_base_graph(checkpointer=checkpointer)

        # 统一事件处理：节点进度 + 打字机效果
        async def stream_events(input_value):
            async for event in graph.astream_events(
                input_value, config=config, version="v2"
            ):
                kind = event["event"]
                node = event.get("metadata", {}).get("langgraph_node", "")

                if kind == "on_chain_start" and node:
                    print(f"\n▶ 节点开始: {node}", flush=True)

                elif kind == "on_chain_end" and node:
                    print(f"\n✅ 节点完成: {node}", flush=True)

                elif kind == "on_chat_model_stream" and node == "write_report":
                    token = event["data"]["chunk"].content
                    if token:
                        print(token, end="", flush=True)

        # 第一次流
        await stream_events(initial_state)

        # 中断恢复循环：human_review 处中断，用户输入后开启新流
        state = await graph.aget_state(config)
        while "human_review" in state.next:
            interrupt_value = (
                state.tasks[0].interrupts[0].value if state.tasks else {}
            )
            print("\n" + "=" * 60)
            print("📝 人工审核中断")
            print("-" * 60)
            report_text = interrupt_value.get("report", "(无)")
            preview = report_text[:2000] + ("\n\n...（报告较长，仅显示前2000字，完整报告将在通过后保存到 outputs/）" if len(report_text) > 2000 else "")
            print("当前报告（摘要）：")
            print(preview)
            print("-" * 60)
            print(f"提示：{interrupt_value.get('question', '')}")
            print("=" * 60)

            user_input = input("\n请输入审核结果（'通过' 结束，或输入修改意见）：").strip()
            if not user_input:
                user_input = "通过"

            await stream_events(Command(resume=user_input))
            state = await graph.aget_state(config)

        # with 结束前拿到最终状态（连接还在）
        final_state = (await graph.aget_state(config)).values
        report = final_state.get("report", "")

    print("\n" + "=" * 60)
    print("【最终报告】")
    print(report)
    print("\n" + "=" * 60)
    print(f"累计检索轮次：{final_state.get('loop_count', 0)}")
    print(f"累计素材数量：{len(final_state.get('search_results', []))}")

    # 报告落盘
    output_dir = Path("outputs")
    output_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"{_safe_filename(topic)}_{stamp}.md"
    md_path.write_text(report, encoding="utf-8")
    print(f"\n报告已保存：{md_path}")


if __name__ == "__main__":
    # Windows 上 psycopg 异步连接需要 SelectorEventLoop
    asyncio.run(
        main(),
        loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()),
    )
