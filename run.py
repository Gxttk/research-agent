"""程序入口：构建主图并执行调研流程，支持 Interrupt 人在回路。

流程：第一次 invoke 会在 human_review 节点中断，等待人工审核；
用户输入审核结果后，用 Command(resume=...) 恢复执行，直到图结束。
"""
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

# Windows 控制台默认 GBK 编码，强制 UTF-8 输出
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from dotenv import load_dotenv
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.types import Command
from loguru import logger

from src.graph import build_base_graph

load_dotenv()

# 配置 loguru：简洁格式，只显示消息内容
logger.remove()
logger.add(sys.stderr, level="INFO", format="{message}")


def _safe_filename(name: str, max_len: int = 40) -> str:
    """把主题转成安全的文件名：去掉 Windows 非法字符，过长则截断。"""
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return name[:max_len] or "report"


def main():
    topic = sys.argv[1] if len(sys.argv) > 1 else "2026年AI Agent行业发展现状与未来趋势"

    # Checkpoint 持久化需要 thread_id 作为会话标识
    thread_id = f"session-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    print(f"会话 ID：{thread_id}\n")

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

    # 用 with 管理 PostgresSaver 连接生命周期：with 内连接保持打开，结束自动关闭
    dsn = os.getenv("POSTGRES_DSN")
    with PostgresSaver.from_conn_string(dsn) as checkpointer:
        checkpointer.setup()  # 首次运行建表，幂等
        graph = build_base_graph(checkpointer=checkpointer)

        print(f"开始调研主题：{topic}\n")

        # 第一次调用：会在 human_review 节点中断
        result = graph.invoke(initial_state, config=config)

        # 循环处理中断：图可能在 human_review 处多次中断（每次重写后都要审核）
        while True:
            state = graph.get_state(config)
            if "human_review" not in state.next:
                break  # 图已执行完毕

            # 中断信息里包含报告和提示
            interrupt_value = state.tasks[0].interrupts[0].value if state.tasks else {}
            print("\n" + "=" * 60)
            print("【人工审核中断】")
            print(f"当前报告：\n{interrupt_value.get('report', '(无)')[:500]}...")
            print(f"\n提示：{interrupt_value.get('question', '')}")
            print("=" * 60)

            user_input = input("\n请输入审核结果（'通过' 结束，或输入修改意见）：").strip()
            if not user_input:
                user_input = "通过"

            # 恢复执行，传入用户审核结果
            result = graph.invoke(Command(resume=user_input), config=config)

    # with 块结束，连接已关闭，但 result 已拿到
    print("\n" + "=" * 60)
    print("【最终报告】")
    print(result["report"])
    print("\n" + "=" * 60)
    print("【评审反馈】")
    print(result["critique"])
    print(f"\n累计检索轮次：{result['loop_count']}")
    print(f"累计素材数量：{len(result['search_results'])}")
    web_count = sum(1 for r in result["search_results"] if r.get("source") == "web")
    rag_count = sum(1 for r in result["search_results"] if r.get("source") == "rag")
    print(f"素材来源：网页 {web_count} 条 / 本地RAG {rag_count} 条")
    print(f"抓取正文数量：{len(result['scraped_contents'])}")

    # 报告落盘
    output_dir = Path("outputs")
    output_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"{_safe_filename(topic)}_{stamp}.md"
    md_path.write_text(result["report"], encoding="utf-8")
    print(f"\n报告已保存：{md_path}")


if __name__ == "__main__":
    main()
