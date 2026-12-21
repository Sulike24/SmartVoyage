"""
需求：SmartVoyage 环境自检脚本 —— 一条命令看清"现在能不能跑起来"

为什么需要它：
    这个项目要同时依赖 Python 包、MySQL 表、5 个 MCP 端口、4 个 A2A 端口、
    两个 API Key 和一个向量库，缺任何一环都会在运行时以奇怪的方式报错。
    与其逐个服务启动再排查，不如先跑一遍本脚本，一次性列出全部阻塞项。

用法：
    python check_env.py

退出码：
    0 = 无致命阻塞（可能仍有警告）
    1 = 存在致命阻塞，服务无法启动

检查项：
    1. Python 版本
    2. 关键依赖包
    3. MySQL 连接 + travel_rag 库表 + 业务数据
    4. 环境变量（DASHSCOPE_API_KEY / AMAP_API_KEY）
    5. 本地端口占用（含被其他项目占用的冲突提示）
    6. Milvus 向量库可达性（仅旅游团 RAG 使用，缺失不致命）
"""

import importlib
import os

from dotenv import load_dotenv

load_dotenv()
import socket
import sys

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))

REQUIRED_PKGS = [
    ("python_a2a", "A2A + MCP 框架"),
    ("langchain", "Agent 框架"),
    ("langchain_openai", "大模型接入"),
    ("langchain_core", "提示模板"),
    ("mysql.connector", "MySQL 驱动"),
    ("fastapi", "Web 服务"),
    ("uvicorn", "ASGI 服务器"),
    ("requests", "HTTP 请求（高德接口）"),
    ("pytz", "时区处理"),
]
OPTIONAL_PKGS = [
    ("pymilvus", "旅游团向量检索（缺失仅影响 tour_group）"),
    ("langchain_mcp_adapters", "备用 MCP 适配器"),
]

EXPECT_TABLES = ["train_tickets", "flight_tickets", "concert_tickets", "weather_data",
                 "car_rentals", "insurances", "hotels", "user_profiles",
                 "query_history", "short_term_messages"]

# (名称, 端口, 分组) —— 用于端口占用检查
PORTS = [
    ("票务MCP", 8001, "mcp"), ("天气MCP", 8002, "mcp"), ("行程MCP", 8003, "mcp"),
    ("酒店MCP", 8004, "mcp"), ("高德MCP", 8005, "mcp"),
    ("天气代理", 5005, "a2a"), ("票务代理", 5006, "a2a"),
    ("行程管家", 5007, "a2a"), ("行程规划", 5008, "a2a"),
    ("Web/API", 8080, "api"),
]

fatal = []
warn = []
passes = []


def ok(msg):
    passes.append(msg)
    print(f"  [OK]   {msg}")


def bad(msg, fatal_flag=True):
    (fatal if fatal_flag else warn).append(msg)
    print(f"  [{'FAIL' if fatal_flag else 'WARN'}] {msg}")


def section(title):
    print(f"\n== {title} ==")


def check_python():
    section("Python 版本")
    v = sys.version_info
    text = f"{v.major}.{v.minor}.{v.micro}  ({sys.executable})"
    if v >= (3, 10):
        ok(text)
    else:
        bad(f"{text} 版本过低，需要 3.10+")

    # 提示是否在项目虚拟环境中运行
    if os.path.join(PROJECT_ROOT, ".venv") and ".venv" not in sys.executable:
        bad("当前不在项目 .venv 中运行，建议使用 .venv\\Scripts\\python check_env.py", fatal_flag=False)


def check_packages():
    section("关键依赖")
    for mod, desc in REQUIRED_PKGS:
        try:
            m = importlib.import_module(mod)
            ver = getattr(m, "__version__", "")
            ok(f"{mod:22s} {ver:12s} {desc}")
        except Exception:
            bad(f"{mod:22s} 未安装 —— {desc}")

    for mod, desc in OPTIONAL_PKGS:
        try:
            m = importlib.import_module(mod)
            ok(f"{mod:22s} {getattr(m, '__version__', ''):12s} {desc}")
        except Exception:
            bad(f"{mod:22s} 未安装 —— {desc}", fatal_flag=False)


def _connect(user, pwd):
    import mysql.connector
    return mysql.connector.connect(host="localhost", user=user, password=pwd,
                                   database="travel_rag", connection_timeout=5)


def check_mysql():
    section("MySQL 与数据")
    try:
        import config
        conf = config.Config()
    except Exception as e:
        bad(f"无法导入 config.py：{e}")
        return

    conn = None
    for user, pwd in ((conf.user, conf.password), ("root", "123456")):
        try:
            conn = _connect(user, pwd)
            ok(f"连接成功 user={user} db=travel_rag")
            break
        except Exception as e:
            last = str(e)[:100]

    if not conn:
        bad(f"无法连接 travel_rag：{last}，请先执行 sql/create_all_tables.sql 并建用户")
        return

    try:
        cur = conn.cursor()
        cur.execute("SHOW TABLES")
        tables = {r[0] for r in cur.fetchall()}
        missing = [t for t in EXPECT_TABLES if t not in tables]
        if missing:
            bad(f"缺少表：{missing}，请执行 sql/create_all_tables.sql")
        else:
            ok(f"{len(EXPECT_TABLES)} 张业务表齐全")

        counts = {}
        for t in EXPECT_TABLES:
            if t in tables:
                cur.execute(f"SELECT COUNT(*) FROM {t}")
                counts[t] = cur.fetchone()[0]

        empty = [t for t, n in counts.items()
                 if n == 0 and t not in ("user_profiles", "query_history", "short_term_messages")]
        if empty:
            bad(f"业务表为空：{empty}，请执行 insert_*.sql", fatal_flag=False)
        else:
            ok("票务/天气/租车/保险/酒店数据已就绪，hotels="
               f"{counts.get('hotels', 0)} 行")
        cur.close()
    finally:
        conn.close()


def check_env_vars():
    section("环境变量")
    if os.environ.get("DASHSCOPE_API_KEY"):
        ok("DASHSCOPE_API_KEY 已设置")
    else:
        bad("DASHSCOPE_API_KEY 未设置，所有 LLM 调用都会失败（401）")

    if os.environ.get("AMAP_API_KEY"):
        ok("AMAP_API_KEY 已设置")
    else:
        bad("AMAP_API_KEY 未设置，行程规划无法获取路线/距离，酒店推荐也给不出位置说明",
            fatal_flag=False)


def _in_use(port):
    s = socket.socket()
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def check_ports():
    section("端口占用")
    busy = [(n, p) for n, p, _ in PORTS if _in_use(p)]

    if not busy:
        ok(f"{len(PORTS)} 个端口全部空闲")
    else:
        for name, port in busy:
            bad(f"{name}(:{port}) 已被占用。若为本项目上一次残留进程，请先结束；"
                f"若是其他项目占用，需改端口后同步修改各子代理的 MCP_URL",
                fatal_flag=False)


def check_milvus():
    section("Milvus 向量库")
    try:
        import config
        conf = config.Config()
        host, port = conf.milvus_host, conf.milvus_port
    except Exception:
        host, port = "localhost", 19530

    if _in_use(port):
        ok(f"Milvus {host}:{port} 可达")
    else:
        bad(f"Milvus {host}:{port} 未监听。旅游团语义检索（tour_group）将不可用，"
            f"其余功能不受影响", fatal_flag=False)


def main():
    print("SmartVoyage 环境自检")
    print(f"项目目录：{PROJECT_ROOT}")

    check_python()
    check_packages()
    check_mysql()
    check_env_vars()
    check_ports()
    check_milvus()

    print("\n" + "=" * 60)
    print(f"通过 {len(passes)} 项，警告 {len(warn)} 项，阻塞 {len(fatal)} 项")

    if fatal:
        print("\n阻塞项（必须先解决）：")
        for i, m in enumerate(fatal, 1):
            print(f"  {i}. {m}")
    if warn:
        print("\n警告项（可先忽略，但相关功能会退化）：")
        for i, m in enumerate(warn, 1):
            print(f"  {i}. {m}")

    if fatal:
        print("\n结论：当前环境还不能启动服务。")
        return 1

    print("\n结论：环境满足启动条件，可以执行 python start_all.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
