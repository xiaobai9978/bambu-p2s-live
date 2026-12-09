#!/bin/bash
set -e
echo "[Bambu-Bridge] Starting Wake-up Service..."
python3 -u /app/wake_up.py &

# 看门狗：检测摄像头 RTSP 服务卡死并按配置尝试恢复（默认只记录日志）
if [ -f /app/watchdog.py ]; then
    echo "[Bambu-Bridge] Starting Camera Watchdog (recovery=${WD_RECOVERY:-none})..."
    python3 -u /app/watchdog.py &
fi

echo "[Bambu-Bridge] Starting Go2RTC Server..."
exec /app/go2rtc -config /app/go2rtc.yaml