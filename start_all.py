"""
需求：一键启动 SmartVoyage 全部服务

背景：
    这套系统是"1 主助手 + 4 子代理 + 5 个 MCP 工具服务"的分布式结构，
    原来需要开 10 个终端逐个执行，容易漏启、顺序错、端口冲突难排查。
    本脚本按依赖顺序统一拉起，并自动处理 PYTHONPATH（a2a_server 里用的是
    `from config import Config`，直接运行脚本时项目根不在 sys.path 会报错）。

启动顺序：
    先 MCP 工具服务（被代理调用），再 A2A 子代理（调用 MCP），最后 Web API（调用子代理）

用法：
    python start_all.py

可选参数：
    --only mcp      只启动 5 个 MCP 工具服务
    --only a2a      只启动 4 个 A2A 子代理
    --only api      只启动 Web API
    --skip 高德MCP  跳过指定服务（可重复，按服务名匹配）

环境变量（至少配第一个）：
    DASHSCOPE_API_KEY  大模型 Key
    AMAP_API_KEY       高德 Web 服务 Key（行程规划/酒店周边需要）
"""

import argparse
import os
import socket
import subprocess
import sys
import time

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.abspath(__file__))          # .../SmartVoyage
PARENT = os.path.dirname(ROOT)                              # .../00-full-code

# 读取项目根目录的 .env —— 否则本脚本自己的环境变量检查会误报"未配置"
load_dotenv(os.path.join(ROOT, ".env"))

# (服务名, 相对路径, 端口, 分组)
SERVICES = [
    ("酒店MCP", "mcp_server/mcp_hotel_server.py", 8004, "mcp"),
    ("高德地图MCP", "mcp_server/mcp_amap_server.py", 8005, "mcp"),
    ("票务MCP", "mcp_server/mcp_ticket_server.py", 8001, "mcp"),
    ("天气MCP", "mcp_server/mcp_weather_server.py", 8002, "mcp"),
    ("行程MCP", "mcp_server/mcp_trip_server.py", 8003, "mcp"),
    ("天气代理", "a2a_server/weather_server.py", 5005, "a2a"),
    ("票务代理", "a2a_server/ticket_server.py", 5006, "a2a"),
    ("行程管家代理", "a2a_server/trip_server.py", 5007, "a2a"),
    ("行程规划代理", "a2a_server/itinerary_server.py", 5008, "a2a"),
    ("Web/API", "api_server.py", 8080, "api"),
]

# 服务启动后留给下一个服务的时间（秒）：MCP 需要先就绪，代理启动时才连得上
DELAY_AFTER_MCP = 2.0
DELAY_AFTER_A2A = 1.5


def port_in_use(port: int) -> bool:
    """检测端口是否已被占用（多半是上一次没关干净）"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def build_env() -> dict:
    """构造子进程环境变量：补 PYTHONPATH + 设置 UTF-8 输出"""
    env = os.environ.copy()
    paths = [ROOT, PARENT]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def main():
    parser = argparse.ArgumentParser(description="一键启动 SmartVoyage 全部服务")
    parser.add_argument("--only", choices=["mcp", "a2a", "api"], help="只启动某一组服务")
    parser.add_argument("--skip", action="append", default=[], help="跳过的服务名，可重复")
    args = parser.parse_args()

    env = build_env()
    procs = []
    skipped = []
    occupied = []

    if not env.get("DASHSCOPE_API_KEY"):
        print("[警告] 未检测到 DASHSCOPE_API_KEY，大模型调用会失败")
    if not env.get("AMAP_API_KEY"):
        print("[提示] 未检测到 AMAP_API_KEY，行程规划与酒店周边将无法获取实时路线数据")

    for name, rel_path, port, group in SERVICES:
        if args.only and group != args.only:
            continue
        if any(s in name for s in args.skip):
            skipped.append(name)
            continue

        script = os.path.join(ROOT, rel_path)
        if not os.path.exists(script):
            print(f"[跳过] {name}: 文件不存在 -> {rel_path}")
            continue

        if port_in_use(port):
            print(f"[跳过] {name}: 端口 {port} 已被占用（服务可能已在运行）")
            occupied.append(name)
            continue

        print(f"[启动] {name:12s} :{port}  {rel_path}")
        # 子进程输出落到 logs/<端口>.log，否则服务崩了只看到退出码、查不到原因
        log_dir = os.path.join(PARENT, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_file = open(os.path.join(log_dir, f"{port}.log"), "w", encoding="utf-8", errors="replace")
        proc = subprocess.Popen(
            [sys.executable, script],
            cwd=ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        procs.append((name, port, proc))

        # 按分组给不同等待时间，避免代理先于 MCP 启动导致工具加载失败
        if group == "mcp":
            time.sleep(DELAY_AFTER_MCP)
        elif group == "a2a":
            time.sleep(DELAY_AFTER_A2A)

    if skipped:
        print(f"\n已跳过：{', '.join(skipped)}")
    if not procs:
        if occupied:
            print("\n这些端口上已有服务在运行，本次全部跳过（这是防止起两套服务的保护机制）。")
            print("直接打开 http://127.0.0.1:8080 即可使用。")
            print("如确实要重启：先运行 python stop_all.py，再运行 python start_all.py。")
        else:
            print("没有需要启动的服务。")
        return

    print("\n已启动服务：")
    for name, port, _ in procs:
        print(f"  {name:12s} http://127.0.0.1:{port}")
    print("\n浏览器打开 http://127.0.0.1:8080 即可使用；按 Ctrl+C 停止全部服务。")

    try:
        # 单个服务挂掉不拖垮全部：只提示并移出监控，全部退出时才结束
        alive = list(procs)
        while alive:
            for item in list(alive):
                name, port, proc = item
                if proc.poll() is not None:
                    print(f"\n[退出] {name} (:{port}) 已结束，退出码 {proc.returncode}，"
                          f"日志见 logs/{port}.log")
                    alive.remove(item)
            if not alive:
                print("\n所有服务均已退出。")
                break
            time.sleep(2)
    except KeyboardInterrupt:
        print("\n正在停止所有服务...")
        for name, port, proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for name, port, proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        print("已全部停止。")


if __name__ == "__main__":
    main()
