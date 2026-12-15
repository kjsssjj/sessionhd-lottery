# 复刻站运行时镜像 —— 只装“代码 + 解释器”，静态内容与状态用卷挂载。
#
#   docker build -f deploy/Dockerfile -t sessionhd-replica:local .
#
# 为什么不把 output/ 打进镜像：
#   · output/ 约 3.2G（admin 2.8G），进镜像会让每次构建多传 3G 上下文；
#   · 它是**内容包**（采集产物），可独立打包/校验/替换，不必跟代码同版本；
#   · data/ 是**状态卷**（state.db + 暂存 json），必须持久化且不得烘焙进镜像。
# 运行必需的只有 server/（生成物 + 手写模块）和 sxhd/（crypto 等运行时依赖）。
FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    SESSIONHD_PORT=18437 \
    TZ=Asia/Shanghai

WORKDIR /app

# 运行依赖只有这两个（采集/判据脚本另需 playwright 等，不进运行镜像）
RUN pip install --no-cache-dir "flask>=3.0,<4" "eventlet>=0.36,<0.42"

COPY server/ /app/server/
COPY sxhd/ /app/sxhd/

EXPOSE 18437

# 判据同 F1：/m/setup 是明文配置入口（加密会让 promise 永不 resolve）
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:18437/m/setup', timeout=4).status==200 else 1)"

# 不用 root 跑：镜像内建 uid 10001；data 卷在宿主要么 chown 10001，要么
# 在 compose 里用 user: 覆盖（见 docs/DEPLOY.md「卷权限」）。
RUN useradd -u 10001 -m app && mkdir -p /app/data /app/output && chown -R app:app /app
USER app

CMD ["python", "-u", "server/run.py"]
