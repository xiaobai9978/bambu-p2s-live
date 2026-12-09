FROM python:3.9-slim
WORKDIR /app
RUN apt-get update && apt-get install -y curl dos2unix && rm -rf /var/lib/apt/lists/*
RUN pip install paho-mqtt
# go2rtc v1.10.0：新固件要求 RTSP 请求行使用 rtsps:// 前缀，v1.9.x 发 rtsp:// 会被 301 重定向
RUN curl -L https://github.com/AlexxIT/go2rtc/releases/download/v1.10.0/go2rtc_linux_amd64 -o /app/go2rtc \
    && chmod +x /app/go2rtc
COPY wake_up.py .
COPY watchdog.py .
COPY go2rtc.yaml .
COPY entrypoint.sh .
RUN dos2unix entrypoint.sh && chmod +x entrypoint.sh
# 自定义网页：覆盖 go2rtc 内置静态页面（api.static_dir 指向此目录）
# stream.html / video-rtc.js / video-stream.js / main.js 为 go2rtc v1.9.4 原版文件
# 注意：v1.10.0 的 MSE 协议要求客户端先发 {"type":"mse","value":"<codec>"}，
#      内置 stream.html 已适配；如需更换前端请同步升级这些文件
COPY www/ /app/www/
ENV STREAM_NAME=live
EXPOSE 8554 1984
ENTRYPOINT ["/bin/bash", "/app/entrypoint.sh"]
