# Research Agent — 基于 LangGraph 的多路检索调研 Agent

一个基于 **LangGraph** 构建的智能调研 Agent：输入一个主题，自动完成「查询规划 → 双路并行检索（网页 + 本地知识库）→ 正文抓取 → 报告撰写 → 双评审（信息完整性 + 文本质量）」的完整闭环，通过内外两套循环——信息不足自动补搜、写得不好自动重写——直到报告达标。

本项目是对 LangGraph 官方 research-agent 模板的深度扩展，作为简历项目按阶段迭代开发。

---

## 一、核心特性

- **查询规划（plan）**：用 LLM 把调研主题拆解成多个角度互补的搜索查询词。
- **并行双路检索（fan-out/fan-in）**：网页搜索（实时信息）与本地 RAG（私有/深度知识）同时执行，合并去重后统一进入下游。
- **正文抓取（scrape）**：对网页结果抓取全文，弥补搜索摘要信息量不足的问题。
- **双循环评审**：外层信息评审（信息不足→补搜）+ 内层质量评审（写得差→带反馈重写），并支持「缺数据逃逸」从内层升级到外层补搜。

## 二、技术架构

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	plan(plan)
	web_search(web_search)
	rag_search(rag_search)
	merge(merge)
	scrape(scrape)
	write_report(write_report)
	critique(critique)
	quality_review(quality_review)
	__end__([<p>__end__</p>]):::last
	__start__ --> plan;
	plan --> rag_search;
	plan --> web_search;
	rag_search --> merge;
	web_search --> merge;
	merge --> scrape;
	scrape --> write_report;
	write_report --> critique;
	critique -->|is_passed=true| quality_review;
	critique -->|is_passed=false| plan;
	quality_review -->|needs_more_info=true| plan;
	quality_review -->|quality_passed=true| __end__;
	quality_review -->|quality_passed=false| write_report;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```

> 节点结构来自 `build_base_graph().get_graph().draw_mermaid()`，条件边（`critique` 与 `quality_review` 的分支）为手动补上——LangGraph 的 mermaid 导出不渲染条件边。

数据流转（State 是唯一共享状态，节点返回的字典自动合并回 State）：

| 阶段 | 说明 |
|------|------|
| plan | `topic` + 评审反馈（信息缺口 / 缺数据）→ 生成 `search_queries` |
| web_search / rag_search | 都只读 `search_queries`，分别写 `web_results` / `rag_results`（互不依赖，可并行） |
| merge | 合并两路结果 → 打 `source` 标签、去重 → 写入 `search_results`，并重置内层循环状态 |
| scrape | 只抓 `source=="web"` 的 URL → `scraped_contents`（RAG 片段已含完整内容，跳过） |
| write_report | 融合「网页正文 + 本地知识片段」→ 生成 `report`；带 `quality_feedback` 时为重写 |
| critique | 信息评审 → `is_passed` + `critique`：信息不足回 plan，充足进质量评审 |
| quality_review | 质量评审 → `quality_passed` / `needs_more_info` / `quality_feedback`：决定结束 / 重写 / 补搜 |

## 三、技术栈

| 模块 | 选型 | 说明 |
|------|------|------|
| 编排框架 | LangGraph | 图状态机、fan-out/fan-in、条件回溯 |
| 大模型 | DeepSeek `deepseek-chat` | 规划 / 撰写 / 评审 |
| 网页搜索 | Tavily | 实时联网检索 |
| 正文抓取 | TavilyExtract | 抓取网页全文 |
| 向量化 | 阿里云 DashScope `text-embedding-v3`（dim=512） | 语义检索 |
| 向量库 | Milvus standalone（Docker） | 本地知识库存储与相似度检索 |

## 四、项目结构

```
research_agent/
├── run.py               # 入口：跑完整调研流程 + 报告落盘 outputs/
├── docker-compose.yml   # Milvus standalone 部署（etcd + minio + standalone）
├── .env                 # 密钥配置（已 gitignore）
├── .env.example         # 配置模板
├── data/                # 本地知识库文档（md/txt，RAG 的数据源）
└── src/
    ├── state.py         # ResearchState 图状态定义
    ├── nodes.py         # 8 个业务节点实现
    ├── graph.py         # 图构建与编译（fan-out/fan-in + 双循环）
    └── utils/
        ├── llm.py       # LLM / 搜索 / 抓取工具的懒加载工厂
        └── rag.py       # RAG：文档加载→分块→向量化→Milvus 建库→检索
```

## 五、快速开始

```bash
# 1. 配置密钥（复制 .env.example 为 .env 并填入）
#    DEEPSEEK_API_KEY / TAVILY_API_KEY / DASHSCOPE_API_KEY

# 2. 启动 Milvus 向量库（首次会拉取镜像，需几分钟）
docker compose up -d

# 3. 准备本地知识库（把文档放进 data/，首次运行会自动建库）

# 4. 运行调研
python run.py "欢迎来龙餐馆的评价与票房预测"

# 5.（可选）停止 Milvus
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
- 注意：pymilvus 2.6.x 已**废弃嵌入式 Milvus Lite**，本地只能用 Docker 起 standalone

**② 新增 RAG 模块**（`src/utils/rag.py`）
- `get_milvus_client()`：懒加载连接 Milvus
- `build_knowledge_base()`：加载 `data/` 文档 → 按字符分块（500 字、80 字重叠）→ DashScope 批量向量化 → 写入 Milvus（幂等，只建一次）
- `retrieve(query, top_k)`：query 向量化 → Milvus 余弦检索 → 返回片段
- 关键细节：VARCHAR 主键建 collection 必须用完整 schema（带 `max_length`）+ 显式 `create_index`（AUTOINDEX + COSINE）后才能 `load_collection`

**③ State 改动**（`src/state.py`）
- 新增 `web_results`、`rag_results`（每轮独立的两路结果）
- `search_results` 保留为「合并后的统一素材池」，每条带 `source: "web" | "rag"` 标签

**④ 节点拆分与合并**（`src/nodes.py`）
- `search_node` 拆成 `web_search_node`（Tavily）与 `rag_search_node`（本地 RAG），两者都只读 `search_queries`、互不依赖 → 满足并行边界约束
- 新增 `merge_node`：打 source 标签、按 url 去重、`loop_count + 1`
- `scrape_node` 增加 source 过滤：**只抓 `source=="web"`**（RAG 片段已含完整内容，且其 `local://` 标识不是真实 URL，抓了会报错/浪费额度）
- `write_report_node` 融合「网页正文 + 本地知识片段」作为上下文

**⑤ Graph 改造**（`src/graph.py`）
- `plan` 扇出到 `web_search` 与 `rag_search` 两条边（fan-out）
- 两节点都连到 `merge`（fan-in，等两者都完成才执行）
- 回溯边仍回到 `plan`，评审反馈驱动下一轮重新拆词

**关键设计决策（面试讲点）**：
1. **并行边界约束**：并行节点间不能有数据依赖，输入只能来自并行前的 state（两节点都只读 `search_queries`）
2. **fan-out/fan-in 模式**：plan 扇出、merge 扇入，是 DAG 级并行
3. **统一素材格式的意义**：下游节点只认 `search_results`，不关心素材来自网页还是本地，解耦
4. **source 字段的必要性**：RAG 结果无真实 URL，必须用 source 区分，否则 scrape 会误把文件路径当网页抓取
5. **「并行」的执行语义**：同步节点 + `invoke()` 下，同一 superstep 的两个节点是顺序执行的（结构上是并行）；要真·时间重叠（网络 IO 与 RAG 同时跑），需用 `async def` 节点 + `ainvoke()`

### 阶段2：双循环拆分（资料补全 + 文本质量闭环）

**改动目标**：把「单层循环（只判断信息够不够）」升级为两套独立循环，区分「素材问题」和「写作问题」分别处理。

**① 双循环设计**
- **外层循环（资料补全）**：`critique` 判信息不足 → 回溯 `plan` 重搜，`loop_count >= 3` 强制通过
- **内层循环（文本质量）**：`quality_review` 判写得差 → 回溯 `write_report` 带反馈重写，`rewrite_count >= 2` 强制通过
- **逃逸机制**：质量评审发现「写不好是因为缺数据」→ `needs_more_info=True` → 升级到外层补搜

**② State 改动**（`src/state.py`）
- 新增 4 个字段：`quality_feedback`（质量反馈）、`quality_passed`（质量是否通过）、`needs_more_info`（逃逸开关）、`rewrite_count`（重写计数）

**③ 节点改动**（`src/nodes.py`）
- 新增 `quality_review_node`：围绕调研主题，从「逻辑严谨性、结构清晰度、表达专业性」三维度评写作质量，同时判断质量差是否因缺信息
- 改造 `write_report_node`：读 `quality_feedback`，非空时为重写（prompt 注入改进意见 + `rewrite_count + 1`）
- 改造 `merge_node`：合并后重置内层循环 4 个状态字段（新素材来了，质量闭环从头开始）
- 改造 `plan_node`：按条件读两个反馈源——`is_passed=False` 用 `critique`（信息缺口）、`needs_more_info=True` 用 `quality_feedback`（缺数据）

**④ Graph 改造**（`src/graph.py`）
- 新增 `quality_review` 节点
- `critique` 条件边改为二分支：`is_passed=False → plan` / `is_passed=True → quality_review`
- 新增 `quality_review` 条件边（三分支）：`needs_more_info → plan` / `quality_passed → END` / 否则 `write_report`

**关键设计决策（面试讲点）**：
1. **Evaluator-Optimizer 模式**：quality_review 是评估器、write_report 是优化器，评估不合格驱动优化器迭代，是 Agent 系统经典模式
2. **两套循环的本质差异**：资料补全优化「输入」（素材覆盖），文本质量优化「输出」（写作质量）
3. **内层逃逸机制**：发现写不好是因为缺数据时不盲目重写，升级到外层补搜，体现对循环边界的把控
4. **两层防死循环**：外层 `loop_count>=3`、内层 `rewrite_count>=2` 各自独立兜底
5. **状态重置时机**：每次重搜后（merge）重置内层计数与反馈，新素材来了重新评估
6. **重写后必过信息评审**：重写可能引入新内容或暴露新缺口，critique 作为安全门不跳过
7. **反馈来源分流**：plan_node 按 `is_passed` / `needs_more_info` 两个开关决定用哪份反馈（逃逸场景下 `critique` 是「信息充分」，真正的缺口在 `quality_feedback`，只读 critique 会补错方向）

## 七、待办 / 后续阶段

- [ ] 阶段3（待规划）
- [ ] 真并发（async 节点 + ainvoke）
- [ ] LangSmith 可观测性接入
- [ ] checkpointer 持久化 / 人工介入
