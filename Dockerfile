# 底座：精简版 Python 3.13（与本地 conda 环境大版本一致）
FROM python:3.13-slim

# 容器内工作目录，后续相对路径都基于它
WORKDIR /app

# psycopg 运行时依赖 libpq；这层基本不变，放前面吃缓存
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

# ① 先只拷依赖清单
COPY requirements.txt .

# ② 第一轮：装主体依赖。langchain-tavily 会经 langchain 拉入一个兼容版 langgraph(1.1.x)
RUN pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

# ③ 第二轮：把 langgraph 覆盖锁定为本地验证过的 1.2.11（分步安装，
#    绕开 langchain 声明的 langgraph<1.2.0 保守上限，运行时已验证兼容）
RUN pip install --no-cache-dir langgraph==1.2.11 langgraph-checkpoint-postgres==3.0.5 \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

# ④ 最后才拷全部业务代码（改动最频繁，放最下面）
COPY . .

# 声明容器监听端口（真正对外暴露靠 run 的 -p 或 compose 的 ports）
EXPOSE 8000

# 启动：容器内必须绑 0.0.0.0（绑 127.0.0.1 宿主机访问不到）
# Linux 容器里 uvicorn 默认事件循环即兼容 psycopg 异步，无需 Windows 的 SelectorEventLoop
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
