#!/usr/bin/env python3
"""
摄像头看门狗 —— 自动检测并恢复打印机 RTSP 服务卡死

背景：P2S 固件在 WiFi 掉线（推流中）时会把 RTSP 服务进程卡死，
      且不提供任何 MQTT 层面的重启接口（所有 camera.* 指令均返回
      "unsupport common"）。唯一可行的恢复手段是重启打印机。

本脚本区分两种故障：
  1. 打印机整机离线  -> 8883 也不通，只能等（或人工介入）
  2. 仅摄像头服务卡死 -> 8883 正常但 322 不通，可尝试自动恢复

恢复后端（RECOVERY_METHOD）：
  none       只记录日志，不动作（默认）
  mqtt_reboot 发送 {"print":{"command":"reboot"}}（需打印机开启「开发者模式」）
  smartplug   HTTP 请求智能插座断电/上电（需配置 SMART_PLUG_OFF_URL / ON_URL）
  webhook     调用自定义 URL 通知（如企业微信/钉钉机器人）

安全策略：
  - 打印中（gcode_state=RUNNING/PAUSE）绝不执行重启类动作
  - 全局冷却时间，避免反复触发
  - 连续失败阈值，避免网络抖动误判
"""
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt

PRINTER_IP = os.getenv("PRINTER_IP")
ACCESS_CODE = os.getenv("ACCESS_CODE")
SERIAL_NUMBER = os.getenv("SERIAL_NUMBER")

if not all([PRINTER_IP, ACCESS_CODE, SERIAL_NUMBER]):
    print("[Watchdog] 错误: 缺少环境变量 PRINTER_IP / ACCESS_CODE / SERIAL_NUMBER")
    sys.exit(1)

# ---- 可调参数 ----
CHECK_INTERVAL = int(os.getenv("WD_INTERVAL", "60"))          # 检测间隔（秒）
FAIL_THRESHOLD = int(os.getenv("WD_FAIL_THRESHOLD", "5"))     # 连续失败几次判定卡死
COOLDOWN = int(os.getenv("WD_COOLDOWN", "1800"))              # 恢复动作冷却（秒）
RECOVERY_METHOD = os.getenv("WD_RECOVERY", "none").lower()    # none|mqtt_reboot|smartplug|webhook
SMART_PLUG_OFF_URL = os.getenv("WD_PLUG_OFF_URL", "")
SMART_PLUG_ON_URL = os.getenv("WD_PLUG_ON_URL", "")
WEBHOOK_URL = os.getenv("WD_WEBHOOK_URL", "")
POWER_OFF_SECONDS = int(os.getenv("WD_POWER_OFF_SECONDS", "10"))

# ---- MQTT 状态 ----
mqtt_client = None
mqtt_connected = threading.Event()
printer_state = {"gcode_state": None, "last_report": 0}


def tcp_probe(port, timeout=5):
    try:
        s = socket.create_connection((PRINTER_IP, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


def on_connect(client, userdata, flags, rc):
    if rc == 0:
        mqtt_connected.set()
        client.subscribe(f"device/{SERIAL_NUMBER}/report")
        print("[Watchdog] MQTT 已连接")
    else:
        mqtt_connected.clear()
        print(f"[Watchdog] MQTT 连接失败 rc={rc}")


def on_disconnect(client, userdata, rc):
    mqtt_connected.clear()


def on_message(client, userdata, msg):
    try:
        d = json.loads(msg.payload)
        p = d.get("print")
        if isinstance(p, dict) and "gcode_state" in p:
            printer_state["gcode_state"] = p["gcode_state"]
            printer_state["last_report"] = time.time()
    except Exception:
        pass


def is_printing():
    """判断是否正在打印。无状态数据时保守认为在打印，避免误重启。"""
    st = printer_state.get("gcode_state")
    if st is None:
        return True
    return st in ("RUNNING", "PAUSE", "PREPARE", "SLICING")


def send_mqtt_reboot():
    if mqtt_client is None or not mqtt_connected.is_set():
        print("[Watchdog] MQTT 未连接，无法发送重启指令")
        return False
    payload = {"print": {"sequence_id": "0", "command": "reboot", "user_id": "0"}}
    mqtt_client.publish(f"device/{SERIAL_NUMBER}/request", json.dumps(payload))
    print("[Watchdog] 已发送 print.reboot（需打印机开启开发者模式才生效）")
    return True


def http_get(url, timeout=10):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status
    except Exception as e:
        print(f"[Watchdog] HTTP 请求失败 {url}: {e}")
        return None


def power_cycle():
    if not (SMART_PLUG_OFF_URL and SMART_PLUG_ON_URL):
        print("[Watchdog] 未配置智能插座 URL，跳过")
        return False
    print("[Watchdog] 智能插座断电...")
    http_get(SMART_PLUG_OFF_URL)
    time.sleep(POWER_OFF_SECONDS)
    print("[Watchdog] 智能插座上电...")
    http_get(SMART_PLUG_ON_URL)
    return True


def notify(text):
    if not WEBHOOK_URL:
        return
    try:
        req = urllib.request.Request(
            WEBHOOK_URL,
            data=json.dumps({"msgtype": "text", "text": {"content": text}}).encode(),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f"[Watchdog] 通知失败: {e}")


def recover(reason):
    print(f"[Watchdog] 触发恢复动作，原因: {reason}")
    notify(f"【打印机摄像头卡死】{reason}，尝试自动恢复")

    if RECOVERY_METHOD == "mqtt_reboot":
        ok = send_mqtt_reboot()
    elif RECOVERY_METHOD == "smartplug":
        ok = power_cycle()
    elif RECOVERY_METHOD == "webhook":
        notify(f"【需要人工介入】打印机 {PRINTER_IP} 摄像头服务卡死")
        ok = True
    else:
        print("[Watchdog] RECOVERY_METHOD=none，仅记录不动作")
        ok = False

    if ok:
        print("[Watchdog] 等待 120s 让打印机恢复...")
        time.sleep(120)
        if tcp_probe(322):
            print("[Watchdog] 恢复成功，摄像头端口已恢复")
            notify("【打印机摄像头已恢复】")
            return True
        print("[Watchdog] 恢复后仍不可达")
        notify("【自动恢复失败】打印机摄像头仍不可达")
    return False


def monitor():
    fail_count = 0
    last_recovery = 0
    last_state = None

    print(f"[Watchdog] 启动：间隔 {CHECK_INTERVAL}s，阈值 {FAIL_THRESHOLD} 次，"
          f"恢复方式 {RECOVERY_METHOD}，冷却 {COOLDOWN}s")

    while True:
        time.sleep(CHECK_INTERVAL)

        mqtt_ok = tcp_probe(8883)
        cam_ok = tcp_probe(322)

        if not mqtt_ok:
            state = "printer_offline"
        elif cam_ok:
            state = "healthy"
        else:
            state = "camera_hung"

        if state != last_state:
            print(f"[Watchdog] 状态: {last_state or '-'} -> {state}")
            last_state = state
            if state == "camera_hung":
                notify(f"【摄像头服务无响应】打印机在线但 322 端口不通")
            elif state == "printer_offline":
                notify("【打印机整机离线】所有端口不可达，请检查电源与 WiFi")

        if state == "healthy":
            fail_count = 0
            continue

        if state != "camera_hung":
            # 整机离线时无法远程恢复，重置计数
            fail_count = 0
            continue

        fail_count += 1
        print(f"[Watchdog] 摄像头无响应 ({fail_count}/{FAIL_THRESHOLD})")

        if fail_count < FAIL_THRESHOLD:
            continue

        if time.time() - last_recovery < COOLDOWN:
            left = int(COOLDOWN - (time.time() - last_recovery))
            print(f"[Watchdog] 冷却中，{left}s 后再考虑恢复")
            continue

        if is_printing():
            print(f"[Watchdog] 打印机正在打印（{printer_state.get('gcode_state')}），"
                  f"跳过重启以避免中断任务；将在打印结束后重试")
            notify("【摄像头卡死但正在打印】已延后恢复，避免中断打印")
            fail_count = FAIL_THRESHOLD  # 保持待命状态
            continue

        recover(f"摄像头端口 322 连续 {fail_count} 次不可达")
        last_recovery = time.time()
        fail_count = 0


def main():
    global mqtt_client
    client = mqtt.Client()
    client.username_pw_set("bblp", ACCESS_CODE)
    client.tls_set(cert_reqs=ssl.CERT_NONE)
    client.tls_insecure_set(True)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    mqtt_client = client

    t = threading.Thread(target=monitor, daemon=True)
    t.start()

    while True:
        try:
            client.connect(PRINTER_IP, 8883, 60)
            client.loop_forever()
        except Exception as e:
            mqtt_connected.clear()
            print(f"[Watchdog] MQTT 连接异常: {e}，10s 后重试")
            time.sleep(10)


if __name__ == "__main__":
    main()
