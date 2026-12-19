# 旧版 .doc → .docx 转换器：LibreOffice headless（仅安装 Writer 组件，无 GUI）
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui fonts-wqy-zenhei fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /work
# 用法：docker run --rm -v <宿主机输入目录>:/in:ro -v <宿主机输出目录>:/out kb-lo-convert <文件名.doc>
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
