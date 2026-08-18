"""程序入口：构建基准图并同步执行一次完整调研流程。"""
import re
import sys
from datetime import datetime
from pathlib import Path

# Windows 控制台默认 GBK 编码，强制 UTF-8 输出，避免打印中文/特殊字符时崩溃
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

from src.graph import build_base_graph


def _safe_filename(name: str, max_len: int = 40) -> str:
    """把主题转成安全的文件名：去掉 Windows 非法字符，过长则截断。"""
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("_")
    return name[:max_len] or "report"


def main():
    # 支持命令行传入主题，默认使用课程示例主题
    topic = sys.argv[1] if len(sys.argv) > 1 else "2026年AI Agent行业发展现状与未来趋势"

    graph = build_base_graph()

    initial_state = {
        "topic": topic,
        "search_queries": [],
        "web_results": [],
        "rag_results": [],
        "search_results": [],
        "scraped_urls": [],
        "scraped_contents": [],
        "loop_count": 0,
        "quality_feedback": "",
        "quality_passed": False,
        "needs_more_info": False,
        "rewrite_count": 0,
    }

    print(f"开始调研主题：{topic}\n")
    result = graph.invoke(initial_state)

    print("=" * 60)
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
    print(f"报告重写次数：{result['rewrite_count']}")

    # 报告落盘：写入 outputs 目录下的 markdown 文件
    output_dir = Path("outputs")
    output_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    md_path = output_dir / f"{_safe_filename(topic)}_{stamp}.md"
    md_path.write_text(result["report"], encoding="utf-8")
    print(f"\n报告已保存：{md_path}")


if __name__ == "__main__":
    main()

    

