# ============================================================================
# Design Agent Platform — 多阶段 Dockerfile（最小化镜像体积）
# ============================================================================
# 阶段 1 (builder)：编译 whisper.cpp + 安装 pip/npm 包 + 下载模型
# 阶段 2 (runtime)：仅保留运行时依赖，COPY 产物
# 节省：build-essential / cmake / git clone 产物 ~300MB+
# ============================================================================
ARG PYTHON_VERSION=3.11

# ════════════════════════════════════════════════════════════════════════
# 阶段 1：构建器（编译 + 安装 + 下载，产物 COPY 到 runtime）
# ════════════════════════════════════════════════════════════════════════
FROM python:${PYTHON_VERSION}-slim AS builder

# 国内镜像源（deb.debian.org 走 Fastly CDN，网络不稳定易中断）
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple \
    UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    npm_config_registry=https://registry.npmmirror.com

# UV 包管理器
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

# 一次性安装全部构建依赖（build-essential 仅此阶段，不进最终镜像）
# apt 源换清华镜像（deb822 格式）+ 失败自动重试 5 次
RUN sed -i 's|http://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update -o Acquire::Retries=5 \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=5 \
        build-essential cmake git curl unzip ca-certificates \
        libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
        libcups2 libdrm2 libxkbcommon0 libxcomposite1 \
        libxdamage1 libxfixes3 libxrandr2 libgbm1 \
        libpango-1.0-0 libcairo2 libasound2 \
    && rm -rf /var/lib/apt/lists/*

# ── Node.js 22（hyperframes 0.8.20 的依赖 puppeteer-core@25.10.0 要求 node >= 22.12.0；
#    Debian trixie 官方源仅提供 Node 20，故改用 NodeSource 源）──
# 注意：NodeSource 的 npm 默认 prefix=/usr，须固定为 /usr/local 才能与 runtime 阶段
# `COPY --from=builder /usr/local/lib/node_modules/` 对齐；否则容器内 `npm ls -g`
# 看不到 hyperframes、`npx hyperframes` 会转而联网下载最新版。
# prefix 由下方 `ENV npm_config_prefix=/usr/local` 设置（多阶段 ENV 不继承，
# runtime 阶段必须另行声明，见 runtime 的 ENV 块）。
RUN curl -fsSL --retry 5 --retry-delay 3 https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=5 nodejs \
    && node -v \
    && rm -rf /var/lib/apt/lists/*

# ── NodeSource 的 nodejs 包全局 prefix 为 /usr（Debian 布局），显式固定为 /usr/local，
#    保证 npm install -g 落点与 runtime 阶段 COPY /usr/local/lib/node_modules 对齐 ──
ENV npm_config_prefix=/usr/local

# ── Python 包安装（venv 隔离，COPY 到 runtime，命名冲突由 wrapper 脚本处理）──
# 技能解析依赖也在此：read-document（PPT→MD 解析）、drawio-skill（图表导入/导出）
# openharness 从本地源码安装（构建上下文 OpenHarness/ 与 /home/zhenggong/OpenHarness 同步），
# 依赖（anthropic/openai/rich 等）由 uv 一并解析安装。
COPY OpenHarness /opt/openharness-src
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && uv pip install --python /opt/venv/bin/python \
        /opt/openharness-src \
        kokoro-onnx soundfile \
        "fastapi>=0.115.0,<0.116" "uvicorn[standard]>=0.32.0,<0.33" \
        "sqlalchemy[asyncio]>=2.0.0,<3" "asyncpg>=0.30.0,<1" \
        "pydantic-settings>=2.6.0,<3" "python-multipart>=0.0.9" \
        "websockets>=13.0,<14" \
        "boto3>=1.34.0,<2" "botocore>=1.34.0,<2" \
        "minio>=7.2.0,<8" "aiodocker>=0.22,<1" \
        "prometheus-client>=0.20.0,<1" "structlog>=24.0.0,<25" "psutil>=6.0.0,<7" \
        "opentelemetry-api>=1.27.0,<1.28" "opentelemetry-sdk>=1.27.0,<1.28" \
        "opentelemetry-exporter-otlp>=1.27.0,<1.28" \
        "opentelemetry-instrumentation-fastapi==0.48b0" \
        "opentelemetry-instrumentation-sqlalchemy==0.48b0" \
        "httpx>=0.27.0,<0.28" \
        librosa numpy \
        "pymupdf>=1.24.0,<2" "mammoth>=1.8.0,<2" "markdownify>=0.13.0,<1" "beautifulsoup4>=4.12.0,<5" \
        "python-pptx>=1.0.0,<2" "Pillow>=10.0.0,<12" "PyYAML>=6.0,<7" \
    && uv cache clean

# ── Node.js 全局包：hyperframes 引擎锁定 0.8.20（与 skills/hyperframes 技能集合版本对齐）──
# 禁止 CLI 自更新：0.8.x 的 CLI 内置 AUTO_UPDATE 逻辑，builder 阶段随后的
# `npx hyperframes browser ensure` 会把锁定版就地升级到最新（曾观察到 0.8.20 → 0.8.30）。
ENV HYPERFRAMES_AUTO_UPDATE=false \
    HYPERFRAMES_NO_UPDATE_CHECK=1 \
    HYPERFRAMES_SKIP_SKILLS=1
RUN npm install -g hyperframes@0.8.20 \
    && npm cache clean --force

# ── oh TUI 前端依赖预装（关键！缺 node_modules 时运行时联网 npm install 会卡死）──
# openharness 完整 TUI 模式在 node_modules 缺失时执行 `npm install`（现象：
# `idealTree:_frontend` 无限挂起，容器内 oh 起不来）。构建时预装 bake 进镜像，
# 运行时零联网。参照 ppt_agent/Dockerfile 的 `RUN oh`，此处直接 npm install 更可控。
RUN npm install --no-audit --no-fund \
        --prefix /opt/venv/lib/python3.11/site-packages/openharness/_frontend \
    && npm cache clean --force

# ── design-taste-frontend 前端模板预装（内网离线：技能构建零联网）──
# 模板含 Vite + React + TS + Tailwind v4 + Motion + @fontsource 自托管字体。
# 运行时技能 cp /opt/frontend-template 到工作区即可 npm run build，
# 无需 npm install（内网/离线场景 npm registry 不可达）。
COPY skills/design-taste-frontend/template /opt/frontend-template
RUN npm install --no-audit --no-fund --prefix /opt/frontend-template \
    && npm cache clean --force

# ── Hyperframes bundled Chrome（ensure 触发下载，约 150MB）──
ENV HYPERFRAMES_NO_AUTO_INSTALL=0
RUN npx hyperframes browser ensure
ENV HYPERFRAMES_NO_AUTO_INSTALL=1

# ── whisper.cpp 编译（产物约 5MB）──
RUN mkdir -p /tmp/whisper \
    && cd /tmp/whisper \
    && git clone --depth 1 https://github.com/ggml-org/whisper.cpp.git \
    && cd whisper.cpp \
    && cmake -B build \
    && cmake --build build --config Release -j$(nproc) \
    && cp build/bin/whisper-cli /usr/local/bin/whisper-cli \
    && rm -rf /tmp/whisper

# ── Kokoro TTS 模型（~338MB，直连 GitHub release，本机已验证可达）──
RUN mkdir -p /opt/models/tts \
    && curl -fsSL --retry 5 --retry-delay 3 -o /opt/models/tts/kokoro-v1.0.onnx \
       "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx" \
    && curl -fsSL --retry 5 --retry-delay 3 -o /opt/models/tts/voices-v1.0.bin \
       "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin"

# ── Whisper 语音模型（~466MB，hf-mirror 国内镜像）──
RUN mkdir -p /opt/models/whisper \
    && curl -fsSL --retry 5 --retry-delay 3 -o /opt/models/whisper/ggml-small.en.bin \
       "https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/ggml-small.en.bin"

# ── 清理构建器缓存 ──
RUN apt-get clean && rm -rf /var/lib/apt/lists/* /tmp/*


# ════════════════════════════════════════════════════════════════════════
# 阶段 2：运行时（最小化镜像）
# ════════════════════════════════════════════════════════════════════════
FROM python:${PYTHON_VERSION}-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Asia/Shanghai

# 系统时区固定为北京（由上面的 TZ 环境变量控制，无需 COPY 时区文件）
# 仅运行时依赖（无 build-essential / cmake）
# apt 源换清华镜像 + 失败自动重试（多阶段构建中 builder 的源修改不会继承）
RUN sed -i 's|http://deb.debian.org|https://mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources \
    && apt-get update -o Acquire::Retries=5 \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=5 \
        ca-certificates curl git bash \
        tzdata \
        libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 \
        libcups2 libdrm2 libxkbcommon0 libxcomposite1 \
        libxdamage1 libxfixes3 libxrandr2 libgbm1 \
        libpango-1.0-0 libcairo2 libasound2 \
        fonts-noto-cjk ripgrep \
        ffmpeg unzip \
        espeak-ng libsndfile1 \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# ── Node.js 22（同 builder 阶段：hyperframes 0.8.20 要求 node >= 22.12.0）──
# prefix 由下方 ENV 块的 `npm_config_prefix=/usr/local` 设置（多阶段 ENV 不继承 builder，
# 此处必须单独声明），与 COPY --from=builder /usr/local/lib/node_modules/ 对齐，
# 保证 `npx hyperframes` 命中镜像内锁定版而非联网下载。
RUN curl -fsSL --retry 5 --retry-delay 3 https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends -o Acquire::Retries=5 nodejs \
    && node -v \
    && npm -v \
    && rm -rf /var/lib/apt/lists/*

# ── 从 builder 复制产物 ──

# Python 虚拟环境（含 openharness-ai 本地源码 + FastAPI + Kokoro 等）
COPY --from=builder /opt/venv /opt/venv

# whisper-cli 二进制
COPY --from=builder /usr/local/bin/whisper-cli /usr/local/bin/whisper-cli

# Node.js 全局包
COPY --from=builder /usr/local/lib/node_modules/ /usr/local/lib/node_modules/

# design-taste-frontend 前端构建模板（含 node_modules）
COPY --from=builder /opt/frontend-template /opt/frontend-template

# AI 模型
COPY --from=builder /opt/models/ /opt/models/

# Hyperframes bundled Chrome 缓存
COPY --from=builder /root/.cache/hyperframes/ /root/.cache/hyperframes/

# Chrome Headless Shell（从 docker/chrome/ 本地安装，需先下载 zip）
COPY docker/chrome/chrome-headless-shell-linux64.zip /tmp/chrome-headless-shell-linux64.zip
RUN unzip -q /tmp/chrome-headless-shell-linux64.zip -d /opt/ \
    && ln -s /opt/chrome-headless-shell-linux64/chrome-headless-shell /usr/local/bin/chrome-headless-shell \
    && rm /tmp/chrome-headless-shell-linux64.zip 2>/dev/null || true

# ── drawio CLI（drawio-skill 核心依赖：--export 导出 PNG/SVG/PDF）──
# Electron 应用，复用上方 Chrome 同源系统库；xvfb 提供无头 X 服务器，
# graphviz 供 autolayout.py 可选布局。直连 GitHub（本机已验证可达）。
# 注意：上方 RUN 末尾已清空 apt lists，此处必须先 update 才能定位 graphviz/xvfb。
RUN apt-get update -o Acquire::Retries=5 \
    && curl -fsSL --retry 5 --retry-delay 3 -o /tmp/drawio.deb \
       "https://github.com/jgraph/drawio-desktop/releases/download/v31.1.8/drawio-amd64-31.1.8.deb" \
    && apt-get install -y --no-install-recommends /tmp/drawio.deb graphviz xvfb \
    && rm /tmp/drawio.deb \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# ── 环境变量 ──
# PATH: /root/.local/bin 最优先（包装脚本 oh/ohmo/openharness 在此，拦截调用）
#       /opt/venv/bin 其次（真实 openharness-ai / uvicorn 等）
# PYTHONPATH: 仅设计后端源码路径；venv 二进制自动解析自身 site-packages
ENV PATH="/root/.local/bin:/opt/venv/bin:/usr/local/bin:${PATH}" \
    PYTHONPATH=/opt/design-agent-backend \
    CHROME_HEADLESS_BIN=/opt/chrome-headless-shell-linux64/chrome-headless-shell \
    PRODUCER_HEADLESS_SHELL_PATH=/opt/chrome-headless-shell-linux64/chrome-headless-shell \
    OPENHARNESS_PERMISSION_MODE=full_auto \
    ELECTRON_DISABLE_SANDBOX=1 \
    HYPERFRAMES_AUTO_UPDATE=false \
    HYPERFRAMES_NO_AUTO_INSTALL=1 \
    HYPERFRAMES_NO_UPDATE_CHECK=1 \
    HYPERFRAMES_SKIP_SKILLS=1 \
    npm_config_prefix=/usr/local

WORKDIR /app
# 产物走 MinIO，不预建视频目录（local 模式自动创建）
RUN mkdir -p /root/.openharness/skills /root/.openharness/plugins \
    /root/.local/bin /workspaces

# ── 技能（不 bake，运行时挂载 /skills）──

# ── 模型路径映射（从 /opt/models 链接到 oh/hyperframes 预期路径）──
RUN mkdir -p /root/.cache/hyperframes/tts/models /root/.cache/hyperframes/tts/voices \
             /root/.cache/hyperframes/whisper/models \
    && ln -sf /opt/models/tts/kokoro-v1.0.onnx /root/.cache/hyperframes/tts/models/kokoro-v1.0.onnx \
    && ln -sf /opt/models/tts/voices-v1.0.bin /root/.cache/hyperframes/tts/voices/voices-v1.0.bin \
    && ln -sf /opt/models/whisper/ggml-small.en.bin /root/.cache/hyperframes/whisper/models/ggml-small.en.bin

# ── oh CLI 命令 ──
# 技能由 backend 打包经 put_archive 注入容器技能目录（pool.skills），
# oh 二进制直接运行；symlink 保证 ENTRYPOINT ["oh"] 与人工调试均解析
# 到真二进制。
# hyperframes：全局包的 bin 未随 COPY 进入 PATH，须显式建软链，
# 否则 `npx hyperframes` 找不到本地/全局 bin 而联网下载 latest（锁版本形同虚设）。
RUN ln -sf /opt/venv/bin/oh /usr/local/bin/oh \
    && ln -sf /opt/venv/bin/ohmo /usr/local/bin/ohmo \
    && ln -sf /opt/venv/bin/openharness /usr/local/bin/openharness \
    && ln -sf /usr/local/lib/node_modules/hyperframes/dist/cli.js /usr/local/bin/hyperframes \
    && hyperframes --version | grep -q "0.8.20" || { echo "hyperframes version mismatch: expected 0.8.20"; exit 1; }

# ── 后端服务代码 ──
COPY backend /opt/design-agent-backend

EXPOSE 8001

ENTRYPOINT ["oh"]
CMD ["--help"]
