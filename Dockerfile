# === 1. 基础镜像 ===
ARG PYTHON_BASE_IMAGE=python:3.13-bookworm
FROM ${PYTHON_BASE_IMAGE} AS runtime-base

WORKDIR /app

# === 2. 软件源与运行环境 ===
# 使用 HTTPS 镜像，避免构建依赖通过明文 HTTP 下载。
RUN rm -rf /etc/apt/sources.list.d/* /etc/apt/sources.list && \
    echo "deb https://mirrors.cloud.tencent.com/debian/ bookworm main non-free non-free-firmware contrib\n\
deb https://mirrors.cloud.tencent.com/debian-security/ bookworm-security main\n\
deb https://mirrors.cloud.tencent.com/debian/ bookworm-updates main non-free non-free-firmware contrib\n\
deb https://mirrors.cloud.tencent.com/debian/ bookworm-backports main non-free non-free-firmware contrib" > /etc/apt/sources.list

ENV PLAYWRIGHT_DOWNLOAD_HOST=https://npmmirror.com/mirrors/playwright \
    PIP_INDEX_URL=https://mirrors.cloud.tencent.com/pypi/simple \
    DECKREC_NATIVE_METADATA_DIR=/usr/local/share/haruki-sekai-deck-recommend-cpp

# === 3. 系统依赖 ===
RUN apt-get update && apt-get install -y --no-install-recommends --fix-missing \
    git \
    cmake \
    build-essential \
    ffmpeg \
    libgl1 \
    libglib2.0-0 \
    poppler-utils \
    libnss3 \
    libnspr4 \
    libatk1.0-0 \
    libatk-bridge2.0-0 \
    libatspi2.0-0 \
    libcairo2 \
    libcups2 \
    libdbus-1-3 \
    libdrm2 \
    libxkbcommon0 \
    libxcomposite1 \
    libxdamage1 \
    libxext6 \
    libxfixes3 \
    libxrandr2 \
    libx11-6 \
    libxcb1 \
    libgbm1 \
    libasound2 \
    libpango-1.0-0 \
    libfontconfig1 \
    libfreetype6 \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

# === 4. 时区 ===
RUN ln -sf /usr/share/zoneinfo/Asia/Shanghai /etc/localtime

# === 5. Python 依赖 ===
COPY requirements.txt constraints.txt ./
RUN python -m pip install \
    --no-cache-dir \
    --trusted-host mirrors.cloud.tencent.com \
    --constraint constraints.txt \
    -r requirements.txt

# ================================ Haruki原生组卡 ================================ #
# 默认安装 PyPI 官方预编译 wheel，固定版本号避免构建漂移。
# 需要试用其他版本时，可通过 DECKREC_NATIVE_VERSION build arg 显式指定。
ARG DECKREC_NATIVE_PACKAGE=haruki-sekai-deck-recommend-cpp
ARG DECKREC_NATIVE_VERSION=0.6.3
ARG DECKREC_NATIVE_EXTRA_INDEX_URL=https://pypi.org/simple
RUN set -eux; \
    mkdir -p "${DECKREC_NATIVE_METADATA_DIR}" \
        /usr/local/share/licenses/haruki-sekai-deck-recommend-cpp; \
    python -m pip uninstall --yes \
        sekai-deck-recommend-cpp \
        haruki-sekai-deck-recommend-cpp \
        >/dev/null 2>&1 || true; \
    python -m pip install \
        --disable-pip-version-check \
        --no-cache-dir \
        --no-deps \
        --only-binary="${DECKREC_NATIVE_PACKAGE}" \
        --extra-index-url "${DECKREC_NATIVE_EXTRA_INDEX_URL}" \
        --trusted-host mirrors.cloud.tencent.com \
        "${DECKREC_NATIVE_PACKAGE}==${DECKREC_NATIVE_VERSION}"; \
    printf '%s\n' "${DECKREC_NATIVE_VERSION}" > "${DECKREC_NATIVE_METADATA_DIR}/version"; \
    printf 'https://pypi.org/project/%s/%s/\n' "${DECKREC_NATIVE_PACKAGE}" "${DECKREC_NATIVE_VERSION}" > "${DECKREC_NATIVE_METADATA_DIR}/source-url"; \
    printf 'haruki-%s\n' "${DECKREC_NATIVE_VERSION}" > "${DECKREC_NATIVE_METADATA_DIR}/build-id"; \
    python -c 'import importlib.metadata, pathlib, shutil; from sekai_deck_recommend_cpp import DeckRecommendOptions, SekaiDeckRecommend; assert hasattr(SekaiDeckRecommend, "get_world_bloom_support_cards"), "Haruki原生包缺少WL3能力"; opts = DeckRecommendOptions(); opts.algorithm = "xbb"; assert opts.algorithm == "xbb", "Haruki原生包缺少xbb算法"; dist = importlib.metadata.distribution("haruki-sekai-deck-recommend-cpp"); matches = [pathlib.Path(dist.locate_file(f)) for f in (dist.files or ()) if f.name.upper().startswith("LICENSE")]; matches and matches[0].is_file() and shutil.copyfile(matches[0], "/usr/local/share/licenses/haruki-sekai-deck-recommend-cpp/LICENSE")'

FROM runtime-base AS runtime

# === 6. 浏览器 ===
# 浏览器动态库已在上方明确列出；中文字体由部署者通过 ./fonts 挂载和
# global.yaml 的 font.path 配置，不能混入 Playwright 的通用字体依赖包。
RUN playwright install chromium

# === 7. 项目代码与启动入口 ===
COPY . .
# 最终 COPY 后再处理入口，避免文件权限或换行被构建上下文覆盖。
RUN sed -i 's/\r$//' start.sh src/scripts/*.sh && \
    chmod +x start.sh src/scripts/*.sh

CMD ["bash", "/app/start.sh"]
