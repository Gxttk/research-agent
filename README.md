# Research Agent — 基于 LangGraph 的双循环子图架构调研 Agent（含持久化与人在环）

一个基于 **LangGraph** 构建的智能调研 Agent：输入一个主题，自动完成「查询规划 → 双路并行检索（网页 + 本地知识库）→ 正文抓取 → 初稿撰写 → 信息评审 → 质量评审与重写迭代 → 人工审核」的完整闭环。信息不足自动回溯补搜，写作质量不达标自动重写，缺数据时从内层循环逃逸到外层补搜，最终报告输出前支持人工审核与反馈重写。基于 PostgreSQL Checkpoint 实现状态持久化，支持中断恢复。

本项目是对 LangGraph 官方 research-agent 模板的深度扩展，按阶段迭代开发，作为简历项目。

---

## 一、核心特性

- **查询规划（plan）**：用 LLM 把调研主题拆解成多个角度互补的搜索查询词，支持信息评审和质量评审的反馈分流。
- **并行双路检索（fan-out/fan-in）**：网页搜索（实时信息）与本地 RAG（私有/深度知识）同时执行，合并去重后统一进入下游。
- **正文抓取（scrape）**：对网页结果抓取全文，弥补搜索摘要信息量不足的问题。
- **双循环架构**：
  - **外层（资料补全循环）**：信息评审不通过 → 回溯规划节点重新拆词补搜
  - **内层（文本质量闭环）**：质量评审不通过 → 带反馈重写报告，不浪费搜索额度
  - **逃逸机制**：质量评审发现"写不好是因为缺数据"时，内层升级到外层补搜
- **子图封装**：检索与打磨分别封装为独立子图，状态隔离、可独立调用、per-invocation 持久化。
- **PostgreSQL Checkpoint 持久化**：每步状态快照存入 PostgreSQL，支持进程重启后断点恢复、多会话隔离（thread_id）。
- **人在环（Interrupt）**：报告最终输出前暂停等待人工审核，通过则结束，补充意见则自动回打磨子图重写。
- **FastAPI 服务化**：把命令行 Agent 封装为 HTTP/SSE 后端——POST 提交任务并以 SSE 实时推送节点进度与报告 token、GET 查询中断状态、POST 提交审核意见恢复、GET 拉取最终结果，自带 `/docs` 在线调试。

## 二、技术架构

![系统架构图](images/architecture.png)

## 三、技术栈

| 模块 | 选型 | 说明 |
|------|------|------|
| 编排框架 | LangGraph | 图状态机、子图封装、fan-out/fan-in、条件回溯 |
| 大模型 | DeepSeek `deepseek-chat` | 规划 / 撰写 / 评审 |
| 网页搜索 | Tavily | 实时联网检索 |
| 正文抓取 | TavilyExtract | 抓取网页全文 |
| 向量化 | 阿里云 DashScope `text-embedding-v3`（dim=512） | 语义检索 |
| 向量库 | Milvus standalone（Docker） | 本地知识库存储与相似度检索 |
| 状态持久化 | PostgreSQL（LangGraph Checkpointer） | 快照存储、断点恢复、多会话隔离 |
| 服务化 | FastAPI + Uvicorn | HTTP 接口、SSE 流式推送、Swagger 文档 |
| 可观测 | LangSmith | 链路追踪、token 与耗时统计 |

## 四、项目结构

```
research_agent/
├── run.py               # 同步入口：跑完整调研流程 + 报告落盘 outputs/
├── run_async.py         # 异步流式入口：astream_events 进度 + 打字机 + 中断恢复
├── api.py               # FastAPI 服务化入口：HTTP/SSE 接口（启动后访问 /docs）
├── docker-compose.yml   # Milvus standalone 部署（etcd + minio + standalone）
├── .env                 # 密钥配置（已 gitignore）
├── .env.example         # 配置模板
├── data/                # 本地知识库文档（md/txt，RAG 的数据源）
└── src/
    ├── state.py         # 主图 ResearchState（只保留跨子图字段）
    ├── nodes.py         # 8 个业务节点实现（节点函数零改动，被子图引用）
    ├── graph.py         # 主图构建：检索子图 → critique → 打磨子图
    ├── utils/
    │   ├── llm.py       # LLM / 搜索 / 抓取工具的懒加载工厂
    │   └── rag.py       # RAG：文档加载→分块→向量化→Milvus 建库→检索
    └── subgraphs/
        ├── research.py  # 检索子图：规划→并行检索→合并→抓取→初稿
        └── polish.py    # 打磨子图：质量评审→重写迭代（内层循环）
```

## 五、快速开始

```bash
# 1. 配置密钥（复制 .env.example 为 .env 并填入）
#    DEEPSEEK_API_KEY / TAVILY_API_KEY / DASHSCOPE_API_KEY

# 2. 启动 Milvus 向量库（首次会拉取镜像，需几分钟）
docker compose up -d

# 3. 准备本地知识库（把文档放进 data/，首次运行会自动建库）

# 4. 运行调研（命令行）
python run.py "主题"                 # 同步
python run_async.py "主题"           # 异步流式：进度 + 打字机 + 中断恢复

# 5.（可选）启动 FastAPI 服务，浏览器开 http://127.0.0.1:8000/docs 在线调试
python api.py                        # 默认 127.0.0.1:8000，可用 --host/--port 指定

# 6.（可选）停止 Milvus
docker compose down
```

## 六、改造记录（阶段演进）

### 阶段0：基准原生版（单循环扁平 Agent）

对齐官方模板的原始形态，实现 `plan → search → scrape → write → critique` 单路串行流程。

**已落地**：
- `ResearchState` 状态定义，节点返回字典自动合并
- `plan_node`（拆查询词）、`search_node`（搜索）、`scrape_node`（抓正文）、`write_report_node`、`critique_node`
- 条件回溯边 `critique → plan`，配合 `loop_count` 防止死循环
- 报告落盘 `outputs/`

### 阶段1：并行多路检索 + 本地 RAG 分支

**改动目标**：把「单路串行网页搜索」改造成「网页搜索 + 本地 RAG 并行执行」，两路素材统一汇总。

**① 新增 Docker Milvus 向量库**（`docker-compose.yml`）
- Milvus standalone 需要 etcd（元数据）+ minio（向量文件存储）三个服务配合
- 映射端口 `19530`（gRPC API）与 `9091`（健康检查）

**② 新增 RAG 模块**（`src/utils/rag.py`）
- `get_milvus_client()`：懒加载连接 Milvus
- `build_knowledge_base()`：加载 `data/` 文档 → 按字符分块（500 字、80 字重叠）→ DashScope 批量向量化 → 写入 Milvus（幂等，只建一次）
- `retrieve(query, top_k)`：query 向量化 → Milvus 余弦检索 → 返回片段

**③ State 改动**
- 新增 `web_results`、`rag_results`（每轮独立的两路结果）
- `search_results` 保留为「合并后的统一素材池」，每条带 `source: "web" | "rag"` 标签

**④ 节点拆分与合并**
- `search_node` 拆成 `web_search_node`（Tavily）与 `rag_search_node`（本地 RAG），两者都只读 `search_queries`、互不依赖 → 满足并行边界约束
- 新增 `merge_node`：打 source 标签、按 url 去重、`loop_count + 1`
- `scrape_node` 增加 source 过滤：**只抓 `source=="web"`**（RAG 片段已含完整内容，且其 `local://` 标识不是真实 URL）
- `write_report_node` 融合「网页正文 + 本地知识片段」作为上下文

**⑤ Graph 改造**
- `plan` 扇出到 `web_search` 与 `rag_search` 两条边（fan-out）
- 两节点都连到 `merge`（fan-in，等两者都完成才执行）
- 回溯边仍回到 `plan`，评审反馈驱动下一轮重新拆词

**关键设计决策（面试讲点）**：
1. **并行边界约束**：并行节点间不能有数据依赖，输入只能来自并行前的 state（两节点都只读 `search_queries`）
2. **fan-out/fan-in 模式**：plan 扇出、merge 扇入，是 DAG 级并行
3. **统一素材格式的意义**：下游节点只认 `search_results`，不关心素材来自网页还是本地，解耦
4. **source 字段的必要性**：RAG 结果无真实 URL，必须用 source 区分，否则 scrape 会误把文件路径当网页抓取
5. **「并行」的执行语义**：同步节点 + `invoke()` 下，同一 superstep 的两个节点是顺序执行的（结构上是并行）；要真·时间重叠需用 `async def` 节点 + `ainvoke()`

### 阶段2：双循环拆分（资料补全 + 文本质量闭环）

**改动目标**：把单层「信息补全循环」拆成两套独立循环，区分"素材问题"和"写作问题"分别处理。

**① State 新增 4 字段**
- `quality_feedback`：质量评审反馈（写作改进意见 / 缺什么数据）
- `quality_passed`：质量是否合格
- `needs_more_info`：质量差是否因为缺信息（逃逸开关）
- `rewrite_count`：重写次数（仅重写时 +1，第一次撰写不算）

**② 新增 `quality_review_node`**
- 从逻辑严谨性、结构清晰度、表达专业性三个维度评审写作质量
- 输出三字段：`quality_passed` / `needs_more_info` / `quality_feedback`
- `rewrite_count >= MAX_REWRITES(2)` 时强制通过，同时关闭逃逸防死循环

**③ 改造 `write_report_node`**
- 有 `quality_feedback` 时为重写模式：prompt 加入改进意见，`rewrite_count + 1`
- 无反馈时为正常撰写：不 +1

**④ 改造 `merge_node`**
- 合并素材后重置内层 4 个状态字段（`rewrite_count` / `quality_feedback` / `quality_passed` / `needs_more_info`），新素材来了质量闭环从头开始

**⑤ 改造 `plan_node`（反馈分流）**
- `is_passed=False` 时读 `critique`（信息缺口）
- `needs_more_info=True` 时读 `quality_feedback`（缺什么数据）
- 两种反馈拼入 prompt，针对性拆词

**⑥ Graph 改造**
- `critique` 条件边改为二分支：信息不足→plan，信息充足→quality_review
- `quality_review` 条件边三分支：缺数据→plan（逃逸）、合格→END、写作问题→write_report（内层重写）
- 每次重写后必过 critique（安全门，重写可能暴露新的信息缺口）

**关键设计决策（面试讲点）**：
1. **两套循环的本质差异**：外层优化输入（素材覆盖面），内层优化输出（写作质量）
2. **评估-优化器模式**：quality_review 是评估器，write_report 是优化器
3. **内层逃逸机制**：质量差是因为缺数据时不做无效重写，升级到外层补搜
4. **反馈分流**：plan_node 根据触发来源读取不同反馈字段
5. **两层独立防死循环**：外层 loop_count>=3，内层 rewrite_count>=2
6. **计数语义统一**：都是"重试次数"，第一次执行不算
7. **重写后必过信息评审**：critique 作为安全门不能跳过

### 阶段3：子图封装（检索子图 + 打磨子图 + critique 主图门卫）

**改动目标**：把全扁平大图拆成两个独立子图 + 主图调度，实现状态隔离、可复用、per-invocation 持久化。

**① 新增 `src/subgraphs/` 模块**
- `research.py`：检索子图，独立 `ResearchSubgraphState`，封装 plan→并行检索→merge→scrape→write_report（初稿）
- `polish.py`：打磨子图，独立 `PolishSubgraphState`，封装 quality_review→write_report（重写）内层循环

**② 主图 State 精简**
- `src/state.py` 的 `ResearchState` 从 13 字段精简为 9 个跨子图字段
- 子图内部字段（`search_queries` / `web_results` / `rag_results` / `scraped_urls` / `quality_passed` / `rewrite_count`）定义在各自子图 State 中，不泄漏到主图

**③ critique 移到主图作为门卫**
- 检索子图末尾写初稿，主图 critique 评信息够不够（顺序正确：先有报告才能评）
- 信息不足→回检索子图重搜；信息充足→进打磨子图
- 打磨子图入口是 quality_review（初稿已写好），专注质量优化

**④ 主图条件边**
- 条件边1（critique后）：`is_passed` 控制重搜/打磨
- 条件边2（打磨后）：`needs_more_info` 控制逃逸补搜/结束

**⑤ 节点函数零改动**
- `nodes.py` 的 8 个节点函数一行不改，只是从"注册到主图"变成"注册到对应子图"

**关键设计决策（面试讲点）**：
1. **三层职责分离**：检索子图管素材+初稿、critique 主图门卫管信息判断、打磨子图管质量优化
2. **子图拆分原则**：只有独立闭环业务才抽子图，主调度保持扁平
3. **状态隔离机制**：子图独立 State，内部字段不外传，主图只看到输入输出
4. **per-invocation 持久化**：子图继承父图 checkpointer，每次调用分配新 checkpoint_ns，运行中可断点恢复，调用间状态不共享
5. **critique 为什么放主图**：critique 的输出同时控制外层循环，放子图里会让子图边界模糊；放主图后打磨子图专心做质量优化
6. **初稿在检索子图、重写在打磨子图**：write_report 靠 quality_feedback 空/非空区分初稿和重写，天然适配两个子图
7. **可复用性**：检索子图可独立 invoke 调用、独立测试

### 阶段4：PostgreSQL Checkpoint 持久化 + Interrupt 人在回路

**改动目标**：给主图挂载 PostgreSQL 持久化存储器，实现状态可恢复；在报告最终输出前插入人工审核中断，支持"暂停→人工审核→补充意见→重写"的人在回路流程。

**① PostgreSQL Checkpoint 持久化**
- `graph.py` 编译时传入 `PostgresSaver`，从 `POSTGRES_DSN` 环境变量读取连接串
- 首次运行调用 `checkpointer.setup()` 自动建表（checkpoints / checkpoint_blobs / checkpoint_writes），幂等
- 调用时必须传 `config={"configurable": {"thread_id": "..."}}`，thread_id 隔离不同会话
- 子图不单独配 checkpointer，默认继承父图，遵循 per-invocation 语义（每次调用新 checkpoint_ns）

**② Interrupt 人在回路**
- 新增 `human_review_node`：调用 `interrupt()` 暂停图执行，把当前报告传给用户
- 用户恢复时传入审核结果："通过"则走向 END，补充意见则写入 `quality_feedback` 回打磨子图重写
- 重写后再次进入 human_review，可多轮审核直到通过

**③ 主图条件边调整**
- 打磨子图结束后不再直接 END，而是进入 `human_review`
- 条件边2（human_review后）：`quality_feedback` 非空→回打磨子图，否则→END
- 原条件边2（打磨后逃逸补搜）保留在打磨子图内部，由 `needs_more_info` 控制

**④ run.py 中断恢复演示**
- 自动生成 thread_id，第一次 invoke 会在 human_review 处中断
- 检测 `graph.get_state(config).next` 判断是否中断，中断时提示用户输入
- 用 `Command(resume=用户输入)` 恢复执行，循环直到图结束

**关键设计决策（面试讲点）**：
1. **为什么选 PostgreSQL 不选 Sqlite**：生产级持久化，支持并发访问、多实例部署；Sqlite 仅适合单机开发
2. **PostgresSaver 连接管理**：不能用 `with` 上下文（会提前关连接），需持有对象保持连接存活
3. **Interrupt 基于 Checkpoint 的原理**：interrupt 时状态写入 PostgreSQL，进程重启后同一 thread_id 可从断点恢复
4. **thread_id 与会话隔离**：不同 thread_id 状态互不干扰，Postgres 按 thread_id + checkpoint_ns 索引
5. **人在回路的业务价值**：关键决策点引入人工审核，降低纯自动化错误风险，适合报告生成、合同审核等场景
6. **per-invocation 与 checkpoint_ns**：子图每次调用分配独立命名空间，子图快照与父图隔离，调用间不共享

### 阶段5：流式输出（astream_events 统一事件流）

**改动目标**：实现节点进度实时展示 + LLM 报告逐字输出（打字机效果），提升长流程任务的用户体验。

**① 新增 `run_async.py` 异步入口**
- 用 `astream_events(version="v2")` 一个方法统一处理所有事件
- `on_chain_start` / `on_chain_end`：节点开始/完成，打印进度
- `on_chat_model_stream`：LLM token 流，过滤 `metadata.langgraph_node == "write_report"` 只显示报告正文的打字机效果
- 中断时显示报告前2000字摘要，等待人工输入

**② 中断与流式的关系**
- interrupt 触发时当前流正常结束，恢复是另一次 `astream_events(Command(resume=...))` 调用
- 用 `while "human_review" in state.next` 循环处理多轮审核

**③ 异步持久化适配**
- 用 `AsyncPostgresSaver`（`langgraph.checkpoint.postgres.aio`）替代同步 `PostgresSaver`
- 异步上下文里用 `await graph.aget_state()` 替代 `graph.get_state()`
- Windows 需指定 `SelectorEventLoop`（psycopg 异步连接不兼容默认的 ProactorEventLoop）

**关键设计决策（面试讲点）**：
1. **astream vs astream_events**：前者是图状态级（节点完成推送一次状态），后者是事件级（节点开始/结束、LLM token、工具调用）；生产环境推荐 astream_events
2. **为什么不用 astream(subgraphs=True)**：返回 `(namespace, chunk)` 元组格式处理麻烦，astream_events 天然包含子图事件且格式统一
3. **metadata.langgraph_node 过滤**：事件元数据里的节点名是注册名（如 "write_report"）不是函数名（如 "write_report_node"），用于过滤只显示报告正文的 token 流
4. **中断=流结束，恢复=新流**：不能在一个 async for 里既处理中断又继续流，必须用 while 循环多次调用
5. **同步节点与 astream 兼容**：LangGraph 在线程池跑同步节点，不阻塞事件循环；真并发 IO 建议改 async def

### 阶段6：工程化加固（异常兜底 + 状态裁剪 + 日志规范 + LangSmith）

**改动目标**：补齐工业级 Agent 必备的异常处理、状态管控和可观测能力，拉开与学生 demo 的差距。

**① 异常兜底（所有外部调用节点）**
- `plan_node`：LLM 调用失败 → 回退到 `[topic]`，不阻断流程
- `web_search_node`：单个查询词 Tavily 失败 → 跳过该词继续下一个，不影响其他查询
- `rag_search_node`：Milvus 检索失败 → 跳过，记录 warning（已有 try-catch，补充日志）
- `scrape_node`：正文抓取失败 → 回退使用摘要（已有 try-catch，补充日志，不再裸吞）
- `write_report_node`：LLM 调用失败 → 返回降级提示，不抛异常崩溃
- `critique_node` / `quality_review_node`：LLM 调用或 JSON 解析失败 → 默认通过，记录 warning

**② 状态裁剪（merge_node）**
- 新增 `MAX_SEARCH_RESULTS = 20` 常量，素材池超过上限时自动裁剪
- 裁剪策略：优先保留已抓取正文的素材（scraped_urls 中的 URL），新素材次之
- 防止多轮检索后 search_results 无限膨胀导致 token 爆炸

**③ 日志规范化（loguru）**
- 所有节点的 `print` 替换为 `loguru.logger`，支持级别控制（info/warning/error）
- 入口脚本配置 `logger.remove() + logger.add(sys.stderr, format="{message}")`，保持简洁输出
- 异常不再裸吞，统一用 `logger.warning` 记录错误原因，便于排查

**④ LangSmith 可观测**
- `.env` 开启 `LANGCHAIN_TRACING_V2=true`，零代码改动
- 自动追踪每个节点的执行耗时、token 消耗、LLM 输入输出、错误堆栈
- 支持子图嵌套调用链可视化

**关键设计决策（面试讲点）**：
1. **异常降级而非崩溃**：Agent 流程长、外部依赖多，单个节点失败不应导致整个流程中断；每个节点都有明确的降级策略
2. **状态裁剪策略**：已抓取正文的素材优先保留（信息密度高），新素材次之（时效性强），避免多轮循环后 context 无限膨胀
3. **loguru vs print**：分级日志支持生产环境按需过滤（如只看 warning），异常可追溯；print 无法做到
4. **LangSmith 零侵入**：通过环境变量开启，不需要改业务代码，是 LangChain 生态的标准可观测方案

### 阶段7：FastAPI 服务化（HTTP/SSE 后端 + 中断恢复接口）

**改动目标**：把只能在命令行跑的 Agent 封装成可被前端/其他服务调用的 HTTP 后端，体现"Agent 工程落地"能力。图结构与节点零改动，只在最外层加一层服务。

**① 接口设计（异步长任务 + 人在回路的标准四件套）**

| 方法 | 路径 | 作用 |
|------|------|------|
| POST | `/research/stream` | 提交主题启动调研，以 SSE 流式返回进度与正文 |
| GET | `/research/state/{thread_id}` | 查询中断状态与待审报告 |
| POST | `/research/resume` | 提交审核意见（"通过"/修改意见），开新流恢复 |
| GET | `/research/result/{thread_id}` | 拉取最终报告与统计（轮次、素材数） |
| GET | `/` | 健康检查 |

**② SSE 统一事件流**
- 用 `text/event-stream` 按 `data: {json}\n\n` 逐条推送，事件类型：`thread_id`（首条，前端免读响应头即可拿会话 id）/ `node_start` / `node_end` / `token`（仅 write_report 正文）/ `error` / `done`
- 复用阶段5的 `astream_events(version="v2")`，通过 `metadata.langgraph_node` 过滤只输出报告正文 token
- **中断=本次流结束，恢复=另开一条新流**：流结束后用 `get_state` 判断是否停在 human_review，再调 resume

**③ lifespan 全局资源管理**
- 应用启动时建一次 `AsyncPostgresSaver` 与编译后的图，挂到 `app.state`，所有请求复用，避免每请求重复建连/建图

**④ 异步持久化与 Windows 适配**
- 异步服务用 `AsyncPostgresSaver`；Windows 下 psycopg 异步不兼容默认 ProactorEventLoop，需手动指定 `SelectorEventLoop`（`python api.py` 启动；命令行 `uvicorn` 会绕过该设置）

**⑤ 健壮性兜底**
- `/research/resume` 恢复前先 `aget_state` 校验：会话不存在、已结束或没停在 human_review 时返回 409 明确报错，而不是跑进图里抛 `KeyError: 'topic'`
- SSE 流内部捕获异常并以 `error` 事件推给前端，不静默吞掉

**关键设计决策（面试讲点）**：
1. **接口数量由业务决定，不是固定模板**：因为是耗时几分钟的长任务 + 人在回路中断，才拆成"提交/查状态/恢复/取结果"；秒回的简单问答一个 POST /chat 即可
2. **GET 与 POST 的取舍**：纯读取（state/result）用 GET、参数在 URL、幂等；触发动作（stream/resume）用 POST、参数在 body
3. **为什么用 SSE 而不是一次性返回**：长任务需要实时进度与打字机效果，SSE 单向服务端推送最契合，且比 WebSocket 轻量
4. **thread_id 为什么放进首条事件**：浏览器原生 EventSource 读不到自定义响应头，放流体内最通用
5. **服务层与图逻辑解耦**：图、节点、子图一行不改，FastAPI 只是把 `astream_events`/`aget_state`/`Command(resume)` 包成 HTTP，体现分层设计

## 七、待办 / 后续阶段

- [x] 阶段4：Checkpoint 持久化（PostgreSQL）+ Interrupt 人在回路
- [x] 阶段5：流式输出（astream_events 统一事件流）
- [x] 阶段6：工程化加固（异常兜底 + 状态裁剪 + 日志规范 + LangSmith）
- [x] 阶段7：FastAPI 服务化（HTTP/SSE 后端 + 中断恢复接口）
- [ ] 真并发（async 节点 + ainvoke）
