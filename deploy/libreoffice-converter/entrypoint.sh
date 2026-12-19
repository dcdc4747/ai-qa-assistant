#!/bin/sh
# 把 /in 下指定文件（或全部 .doc）用 LibreOffice headless 转为 .docx 输出到 /out
set -e
cd /in
if [ -n "$1" ]; then FILES="$*"; else FILES="*.doc"; fi
exec soffice --headless --norestore --convert-to docx --outdir /out $FILES
