FROM python:3.9-slim
WORKDIR /app
RUN apt-get update && apt-get install -y curl dos2unix && rm -rf /var/lib/apt/lists/*
RUN pip install paho-mqtt
RUN curl -L https://github.com/AlexxIT/go2rtc/releases/download/v1.9.4/go2rtc_linux_amd64 -o /app/go2rtc \
    && chmod +x /app/go2rtc
COPY wake_up.py .
COPY go2rtc.yaml .
COPY entrypoint.sh .
RUN dos2unix entrypoint.sh && chmod +x entrypoint.sh
# 自定义网页：覆盖 go2rtc 内置静态页面（api.static_dir 指向此目录）
# stream.html / video-rtc.js / video-stream.js / main.js 为 go2rtc v1.9.4 原版文件
COPY www/ /app/www/
ENV STREAM_NAME=live
EXPOSE 8554 1984
ENTRYPOINT ["/bin/bash", "/app/entrypoint.sh"]
