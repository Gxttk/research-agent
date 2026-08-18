"""本地 RAG 检索：文档加载 → 分块 → DashScope 向量化 → Milvus 存储与检索。

把「向量化」和「向量库」都封装成独立函数，后续可无缝替换 embedding 服务或向量库。
"""
import os
from pathlib import Path
from typing import Any, Dict, List

import dashscope
from dotenv import load_dotenv
from pymilvus import DataType, MilvusClient

load_dotenv(encoding="utf-8")

dashscope.api_key = os.getenv("DASHSCOPE_API_KEY")

EMBEDDING_MODEL = "text-embedding-v3"
EMBEDDING_DIM = 512
COLLECTION_NAME = "research_kb"
# data 目录位于项目根目录（research_agent/data）
DATA_DIR = Path(__file__).resolve().parent.parent.parent / "data"

_client: MilvusClient | None = None


def get_milvus_client() -> MilvusClient:
    """懒加载 Milvus 客户端（连接 Docker 里的 standalone 服务）。"""
    global _client
    if _client is None:
        host = os.getenv("MILVUS_HOST", "localhost")
        port = os.getenv("MILVUS_PORT", "19530")
        _client = MilvusClient(uri=f"http://{host}:{port}")
    return _client


def _embed(texts: List[str]) -> List[List[float]]:
    """用 DashScope text-embedding-v3 批量向量化（分批，避免单次请求过大）。"""
    if not texts:
        return []
    vectors: List[List[float]] = []
    batch = 10
    for i in range(0, len(texts), batch):
        chunk = texts[i : i + batch]
        resp = dashscope.TextEmbedding.call(
            model=EMBEDDING_MODEL,
            input=chunk,
            dimension=EMBEDDING_DIM,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"DashScope embedding 失败: {resp.status_code} {resp.message}"
            )
        vectors.extend(item["embedding"] for item in resp.output["embeddings"])
    return vectors


def _chunk_text(text: str, chunk_size: int = 500, overlap: int = 80) -> List[str]:
    """按字符数切分，带重叠，避免切断语义。"""
    text = text.strip()
    if not text:
        return []
    chunks = []
    start = 0
    while start < len(text):
        end = min(start + chunk_size, len(text))
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap
    return chunks


def _load_docs() -> List[Dict[str, str]]:
    """加载 data/ 下所有 md/txt 文档。"""
    docs = []
    for path in sorted(list(DATA_DIR.glob("*.md")) + list(DATA_DIR.glob("*.txt"))):
        docs.append({"title": path.stem, "content": path.read_text(encoding="utf-8")})
    return docs


def build_knowledge_base(force: bool = False) -> MilvusClient:
    """构建本地知识库：加载、分块、向量化、写入 Milvus（幂等，默认只建一次）。"""
    client = get_milvus_client()

    if client.has_collection(COLLECTION_NAME) and not force:
        return client

    if client.has_collection(COLLECTION_NAME):
        client.drop_collection(COLLECTION_NAME)

    # 定义 schema（VARCHAR 字段必须显式指定 max_length）
    schema = MilvusClient.create_schema(auto_id=False)
    schema.add_field(
        field_name="id", datatype=DataType.VARCHAR, is_primary=True, max_length=256
    )
    schema.add_field(field_name="title", datatype=DataType.VARCHAR, max_length=256)
    schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=2000)
    schema.add_field(
        field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=EMBEDDING_DIM
    )

    client.create_collection(
        collection_name=COLLECTION_NAME,
        schema=schema,
    )

    docs = _load_docs()
    records: List[Dict[str, Any]] = []
    for doc in docs:
        for i, chunk in enumerate(_chunk_text(doc["content"])):
            records.append(
                {"id": f"{doc['title']}#{i}", "title": doc["title"], "text": chunk}
            )

    if records:
        vectors = _embed([r["text"] for r in records])
        for r, vec in zip(records, vectors):
            r["vector"] = vec
        client.insert(COLLECTION_NAME, records)

    # 创建向量索引（load 之前必须先建索引，否则无法检索）
    index_params = client.prepare_index_params()
    index_params.add_index(
        field_name="vector", index_type="AUTOINDEX", metric_type="COSINE"
    )
    client.create_index(collection_name=COLLECTION_NAME, index_params=index_params)

    client.load_collection(COLLECTION_NAME)
    return client


def retrieve(query: str, top_k: int = 4) -> List[Dict[str, Any]]:
    """检索与 query 最相关的本地知识片段，返回统一格式 {title, url, content}。"""
    client = build_knowledge_base()
    vec = _embed([query])[0]
    res = client.search(
        collection_name=COLLECTION_NAME,
        data=[vec],
        limit=top_k,
        output_fields=["title", "text"],
    )
    hits = res[0] if res else []
    results = []
    for hit in hits:
        entity = hit.get("entity", {})
        results.append(
            {
                "title": entity.get("title", ""),
                "url": f"local://{hit.get('id', '')}",  # 本地来源唯一标识（非网页 URL）
                "content": entity.get("text", ""),
            }
        )
    return results
