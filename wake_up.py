import paho.mqtt.client as mqtt
import json
import ssl
import os
import time
import sys
import socket
import threading

# 从环境变量获取配置
PRINTER_IP = os.getenv("PRINTER_IP")
ACCESS_CODE = os.getenv("ACCESS_CODE")
SERIAL_NUMBER = os.getenv("SERIAL_NUMBER")

if not all([PRINTER_IP, ACCESS_CODE, SERIAL_NUMBER]):
    print("错误: 缺少环境变量 PRINTER_IP, ACCESS_CODE 或 SERIAL_NUMBER")
    sys.exit(1)

# ============================================================
# 重要：拓竹 P2S/X1 的 RTSPS 服务对重复连接非常敏感！
# - 反复连接会导致服务卡死（HMS_0500-0100-0002-0001）
# - 重启后第一次连接最可靠
# - 最多允许 4 个并发客户端（App + go2rtc 共享名额）
# 因此本脚本采用「温和探测」策略：
#   1. 仅做 TCP connect 探测（不发 RTSP 请求，避免触发服务异常）
#   2. 探测间隔拉长到 5 分钟
#   3. 唤醒循环只发 MQTT 指令，不做端口探测
#   4. 连续失败阈值提高到 6 次（30 分钟无响应才判定异常）
# ============================================================

CAMERA_PORTS = [322, 8854]
HEALTH_INTERVAL = 300        # 5 分钟探测一次（原版 30s 太激进）
HEALTH_FAIL_THRESHOLD = 6    # 连续 6 次失败 = 30 分钟无响应才告警
WAKE_MAX_ATTEMPTS = 3        # 唤醒循环最多发 3 次 MQTT 指令
WAKE_WAIT = 60               # 每次唤醒后等 60s（给打印机充分恢复时间）

mqtt_client = None
mqtt_connected = threading.Event()
# 记录打印机是否正在打印（打印时摄像头可能不可用，属正常）
printer_busy = threading.Event()


def send_wake_command():
    """发送摄像头唤醒指令（仅 MQTT，不碰端口）"""
    global mqtt_client
    if mqtt_client is None or not mqtt_connected.is_set():
        return False
    try:
        payload = {
            "camera": {"command": "setup", "resolution": "720p", "rtsp": "on"},
            "user_id": "0"
        }
        topic = f"device/{SERIAL_NUMBER}/report"
        mqtt_client.publish(topic, json.dumps(payload))
        return True
    except Exception as e:
        print(f"[Wake] 发送唤醒指令失败: {e}")
        return False


def tcp_probe(port, timeout=5):
    """纯 TCP 连接探测（不发任何数据，避免触发 RTSPS 服务异常）"""
    try:
        s = socket.create_connection((PRINTER_IP, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def check_camera_health():
    """温和探测：仅 TCP connect，不发 RTSP 请求"""
    for port in CAMERA_PORTS:
        if tcp_probe(port):
            return True, port
    return False, None


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        print(f"[MQTT] 已连接到打印机 {PRINTER_IP}，准备唤醒摄像头...")
        mqtt_connected.set()
        send_wake_command()
        print(f"[MQTT] 唤醒指令已发送至 device/{SERIAL_NUMBER}/report")
    else:
        mqtt_connected.clear()
        print(f"[MQTT] 连接失败，错误码: {rc}")


def on_disconnect(client, userdata, rc):
    mqtt_connected.clear()
    print("[MQTT] 连接断开，尝试重连...")


def wake_loop():
    """唤醒循环：仅发 MQTT 指令 + 等待，不做端口探测（避免加剧 RTSPS 负担）"""
    print("[Health] 摄像头长时间无响应，发送唤醒指令...")
    for attempt in range(1, WAKE_MAX_ATTEMPTS + 1):
        send_wake_command()
        print(f"[Health] 唤醒尝试 {attempt}/{WAKE_MAX_ATTEMPTS}，等待 {WAKE_WAIT}s...")
        time.sleep(WAKE_WAIT)
    print(f"[Health] 唤醒指令已发送完毕。如仍无画面，请检查：")
    print(f"  1. 打印机是否正在打印（打印中摄像头可能自动关闭）")
    print(f"  2. 拓竹 App 中「局域网实时画面」是否开启")
    print(f"  3. 是否有其他设备占用了摄像头连接（上限 4 个）")
    print(f"  4. 重启打印机可恢复 RTSPS 服务")


def health_monitor():
    """后台健康探测线程（温和模式）"""
    fail_count = 0
    while True:
        time.sleep(HEALTH_INTERVAL)
        ok, port = check_camera_health()
        if ok:
            if fail_count > 0:
                print(f"[Health] 摄像头端口恢复正常（端口 {port}）")
            fail_count = 0
        else:
            fail_count += 1
            print(f"[Health] 摄像头端口不可达 ({fail_count}/{HEALTH_FAIL_THRESHOLD})")
            if fail_count >= HEALTH_FAIL_THRESHOLD:
                wake_loop()
                fail_count = 0


# 启动健康探测后台线程
health_thread = threading.Thread(target=health_monitor, daemon=True)
health_thread.start()

client = mqtt.Client()
client.username_pw_set("bblp", ACCESS_CODE)
client.tls_set(cert_reqs=ssl.CERT_NONE)
client.tls_insecure_set(True)
client.on_connect = on_connect
client.on_disconnect = on_disconnect
mqtt_client = client

print(f"[System] 启动 MQTT 守护进程，目标: {PRINTER_IP}")
print(f"[System] 温和探测模式: 每 {HEALTH_INTERVAL}s TCP 探测，{HEALTH_FAIL_THRESHOLD} 次失败触发唤醒")
print(f"[System] 注意: 不会主动发送 RTSP 请求，避免触发打印机 RTSPS 服务异常")

while True:
    try:
        client.connect(PRINTER_IP, 8883, 60)
        client.loop_forever()
    except Exception as e:
        mqtt_connected.clear()
        print(f"[Error] 连接异常: {e}，5秒后重试...")
        time.sleep(5)