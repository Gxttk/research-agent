"""FastAPI 服务化入口：把命令行版 Research Agent 封装成 HTTP / SSE 接口。

接口一览（启动后打开 http://127.0.0.1:8000/docs 可在线调试）：
  POST /research/stream          提交主题，SSE 实时推送节点进度 + write_report 的 token
  GET  /research/state/{tid}     查询是否停在 human_review（前端据此弹审核框）
  POST /research/resume          提交审核意见，Command(resume=) 开新流恢复
  GET  /research/result/{tid}    拉取最终报告与统计

核心机制与 run_async.py 完全一致，只是把 print 改成 SSE 推送、input 改成 HTTP 接口：
  - astream_events 统一事件流，metadata.langgraph_node 只放行 write_report 的 token
  - AsyncPostgresSaver 持久化，靠 thread_id 定位会话、支持中断恢复
  - lifespan 里只建一次图和数据库连接，全局复用，关闭时释放
"""
import asyncio
import json
import os
import selectors
import sys
import uuid

# Windows 控制台强制 UTF-8，避免中文乱码
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from pydantic import BaseModel

from src.graph import build_base_graph

load_dotenv()
DSN = os.getenv("POSTGRES_DSN")

# Windows 上 psycopg 异步连接必须用 SelectorEventLoop；
# 放在模块级可同时覆盖 `python api.py` 与 `uvicorn api:app` 两种启动方式
if os.name == "nt":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


# ------------------------------ Pydantic 请求体模型 ------------------------------
class ResearchRequest(BaseModel):
    topic: str                       # 调研主题


class ReviewRequest(BaseModel):
    thread_id: str                   # 要恢复的会话 id
    review: str                      # "通过" 或具体修改意见


def initial_state(topic: str) -> dict:
    """与 run_async.py 保持一致的初始 State。"""
    return {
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


def _sse(obj: dict) -> str:
    """把 dict 编码成一条 SSE 消息（JSON 承载，避免 token 里的换行截断流）。"""
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


# ------------------------------ lifespan：全局建图/连库 ------------------------------
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 服务启动：建立异步 checkpointer、建表（幂等）、编译一次图，全局复用
    app.state.cp_cm = AsyncPostgresSaver.from_conn_string(DSN)
    app.state.cp = await app.state.cp_cm.__aenter__()
    await app.state.cp.setup()
    app.state.graph = build_base_graph(checkpointer=app.state.cp)
    yield
    # 服务关闭：释放数据库连接
    await app.state.cp_cm.__aexit__(None, None, None)


app = FastAPI(title="Research Agent API", version="1.0", lifespan=lifespan)


# ------------------------------ SSE 事件流（节点进度 + 打字机） ------------------------------
async def sse_stream(graph, thread_id: str, payload):
    """把 astream_events 的事件转成 SSE 文本流。

    payload 为初始 state（首次）或 Command(resume=...)（恢复）。
    """
    config = {"configurable": {"thread_id": thread_id}}
    # 第一条先推 thread_id：前端直接从流里拿，无需读自定义响应头
    # （浏览器 EventSource 无法读取 X-Thread-Id 响应头，这是更通用的做法）
    yield _sse({"type": "thread_id", "data": thread_id})
    try:
        async for event in graph.astream_events(payload, config=config, version="v2"):
            kind = event["event"]
            node = event.get("metadata", {}).get("langgraph_node", "")

            if kind == "on_chain_start" and node:
                yield _sse({"type": "node_start", "node": node})
            elif kind == "on_chain_end" and node:
                yield _sse({"type": "node_end", "node": node})
            elif kind == "on_chat_model_stream" and node == "write_report":
                token = event["data"]["chunk"].content
                if token:
                    yield _sse({"type": "token", "data": token})
    except Exception as e:
        # 异常也通过流推给前端，不静默吞掉
        yield _sse({"type": "error", "data": str(e)})
    yield _sse({"type": "done"})


# ------------------------------ 1) 提交主题，SSE 流式返回 ------------------------------
@app.post("/research/stream")
async def research_stream(req: ResearchRequest, request: Request):
    thread_id = f"session-{uuid.uuid4().hex[:8]}"
    gen = sse_stream(
        request.app.state.graph, thread_id, initial_state(req.topic)
    )
    # 响应头 X-Thread-Id 把会话 id 带给前端，后续查询/恢复都靠它
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={"X-Thread-Id": thread_id, "Cache-Control": "no-cache"},
    )


# ------------------------------ 2) 查询是否停在人工审核 ------------------------------
@app.get("/research/state/{thread_id}")
async def get_state(thread_id: str, request: Request):
    config = {"configurable": {"thread_id": thread_id}}
    state = await request.app.state.graph.aget_state(config)
    interrupted = "human_review" in state.next
    payload = None
    if interrupted and state.tasks:
        payload = state.tasks[0].interrupts[0].value
    return {
        "thread_id": thread_id,
        "next": list(state.next),
        "interrupted": interrupted,
        "review_payload": payload,   # 含 report / question，供前端弹审核框
    }


# ------------------------------ 3) 提交审核意见，开新流恢复 ------------------------------
@app.post("/research/resume")
async def resume(req: ReviewRequest, request: Request):
    config = {"configurable": {"thread_id": req.thread_id}}
    # 兜底：会话不存在 / 已结束 / 没停在人工审核时，直接返回明确错误，
    # 避免 Command(resume) 在空状态上跑进图里报晦涩的 KeyError: 'topic'
    state = await request.app.state.graph.aget_state(config)
    if not state.next or "human_review" not in state.next:
        raise HTTPException(
            status_code=409,
            detail=(
                f"会话 {req.thread_id} 不存在、已结束，或当前并不在等待人工审核，"
                "无法恢复（请确认 thread_id 且先成功发起过 /research/stream）"
            ),
        )
    gen = sse_stream(
        request.app.state.graph, req.thread_id, Command(resume=req.review)
    )
    return StreamingResponse(
        gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


# ------------------------------ 4) 拉取最终报告与统计 ------------------------------
@app.get("/research/result/{thread_id}")
async def get_result(thread_id: str, request: Request):
    config = {"configurable": {"thread_id": thread_id}}
    state = await request.app.state.graph.aget_state(config)
    values = state.values
    return {
        "thread_id": thread_id,
        "next": list(state.next),
        "report": values.get("report", ""),
        "loop_count": values.get("loop_count", 0),
        "material_count": len(values.get("search_results", [])),
    }


@app.get("/")
async def root():
    return {"msg": "Research Agent API 运行中，文档见 /docs"}


if __name__ == "__main__":
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="Research Agent FastAPI 服务")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if os.name == "nt":
        # Windows：手动建 SelectorEventLoop，并令 uvicorn(loop="none") 不要自建
        # ProactorEventLoop（否则 psycopg 异步连接会报 InterfaceError）
        loop = asyncio.SelectorEventLoop(selectors.SelectSelector())
        asyncio.set_event_loop(loop)
        config = uvicorn.Config(
            "api:app", host=args.host, port=args.port, loop="none", log_level="info"
        )
        server = uvicorn.Server(config)
        loop.run_until_complete(server.serve())
    else:
        uvicorn.run("api:app", host=args.host, port=args.port)
