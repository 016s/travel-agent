# 后端镜像。构建上下文是仓库根目录(docker-compose.yml 里设好了)。
#
# 依赖从 backend/environment.yml 来(deploy/pip_requirements.py 取出 pip 一节),不另外维护一份清单。
# backend/.env 不会进镜像:Key 在运行时由 docker-compose 的 env_file 传进来,镜像本身不含任何密钥。
ARG PYTHON_IMAGE=python:3.12-slim

FROM ${PYTHON_IMAGE} AS deps
# 国内服务器直连 PyPI 常常很慢,默认用阿里云镜像;在国外构建可以改回 https://pypi.org/simple
ARG PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/
WORKDIR /w
COPY backend/environment.yml deploy/pip_requirements.py ./
RUN python pip_requirements.py environment.yml > requirements.txt \
 && pip install --no-cache-dir --prefix=/install --index-url "${PIP_INDEX_URL}" -r requirements.txt

FROM ${PYTHON_IMAGE}
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # 聊天内容不能发给第三方:LangSmith 追踪永远关着(见 ADR-0002)
    LANGSMITH_TRACING=false \
    LANGCHAIN_TRACING_V2=false \
    TRAVEL_DB_PATH=/data/travel.db
# 不用 root 跑:只有 /data(数据库所在)可写
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir /data && chown app:app /data
COPY --from=deps /install /usr/local
WORKDIR /app
COPY backend/app ./app
USER app
EXPOSE 8000
# 只跑一个进程:限流计数和路线图缓存都在进程内存里,多进程会各算各的。
# --proxy-headers:真实的访问者 IP 来自 nginx 传来的 X-Forwarded-For,限流要用它。
# --forwarded-allow-ips '*' 只在后端端口不对外开放时才安全(docker-compose 里它只在内部网络里)。
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
