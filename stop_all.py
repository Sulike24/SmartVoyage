"""
需求：停止 SmartVoyage 全部服务（start_all.py 的配套脚本）

为什么需要它：
    start_all.py 检测到端口被占用会跳过启动，这是防止起两套服务的保护机制。
    但服务是通过后台子进程启动的，光关掉终端窗口不一定能停干净，
    所以需要一个按固定端口精确清理的脚本。

安全边界：
    - 只处理 SERVICES 里列出的 10 个端口，不动其他端口。
    - 只终止进程名以 python 开头的进程，避免误杀占端口的其他程序。
    - 不递归杀父进程、不按名称批量杀 python。

用法：
    python stop_all.py
"""

import os
import re
import socket
import subprocess
import sys
import time

PORTS = {
    8001: "票务MCP", 8002: "天气MCP", 8003: "行程MCP",
    8004: "酒店MCP", 8005: "高德MCP",
    5005: "天气代理", 5006: "票务代理", 5007: "行程管家", 5008: "行程规划",
    8080: "Web/API",
}


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex(("127.0.0.1", port)) == 0


def find_pids() -> dict:
    """从 netstat 结果里提取 LISTENING 在目标端口上的 PID"""
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=20,
        ).stdout
    except FileNotFoundError:
        print("[失败] 找不到 netstat 命令")
        return {}

    found = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[-2].upper() != "LISTENING":
            continue
        local = parts[1]
        if not local.endswith(":8080") and not re.search(
            r":(800[1-5]|500[5-8])$", local
        ):
            continue
        port = int(local.rsplit(":", 1)[1])
        pid = parts[-1]
        if pid.isdigit() and pid != "0":
            found.setdefault(port, set()).add(pid)
    return found


def is_python(pid: str) -> bool:
    """确认 PID 对应的是 python 进程，避免误杀"""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=10,
        ).stdout
    except Exception:
        return False
    name = out.split('"')[1] if '"' in out else ""
    return name.lower().startswith("python")


def main():
    if sys.platform != "win32":
        print("本脚本目前仅支持 Windows")
        sys.exit(1)

    found = find_pids()
    if not found:
        print("没有发现运行中的 SmartVoyage 服务（端口全部空闲）。")
        return

    print("发现以下服务进程：")
    targets = []
    for port in sorted(found):
        for pid in sorted(found[port]):
            name = PORTS.get(port, f"端口{port}")
            ok = is_python(pid)
            print(f"  {name:12s} :{port}  PID={pid}  {'python 进程' if ok else '非 python，跳过'}")
            if ok:
                targets.append((port, pid, name))

    if not targets:
        print("没有可安全终止的进程。")
        return

    for port, pid, name in targets:
        r = subprocess.run(
            ["taskkill", "/F", "/PID", pid],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
        )
        print(f"[停止] {name} :{port} PID={pid} -> 退出码 {r.returncode}")

    time.sleep(1)
    still = [p for p in PORTS if port_in_use(p)]
    if still:
        print("警告：以下端口仍被占用：", ", ".join(f"{p}({PORTS[p]})" for p in still))
        print("可能是其他程序占用，或进程尚未完全退出。")
    else:
        print("全部 10 个端口已释放，现在可以运行 python start_all.py。")


if __name__ == "__main__":
    main()
