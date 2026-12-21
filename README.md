# SmartVoyage · 智能旅行助手

基于 **A2A（Agent2Agent）+ MCP（Model Context Protocol）** 的多代理旅行助手：
一个主助手负责理解意图、拆解任务，再把具体工作分派给 4 个子代理，子代理通过 MCP 工具访问数据库与高德地图。

## 架构

```
                     浏览器
                       │
                 API :8080  (FastAPI + SSE)
                       │
              ChatService  ← 意图识别 → 启发式路由 → Planning/ReAct
              │        │        │        │
       A2A :5005  :5006   :5007    :5008
        天气代理  票务代理  行程管家   行程规划+酒店
          │        │        │        │
       MCP:8002  :8001    :8003   :8004 + :8005
       天气      票务     租车/团/保险  酒店   高德地图
          │        │        │        │        │
        MySQL / Milvus / 和风天气 API      高德 Web 服务
```

## 端口一览

| 端口 | 服务 | 说明 |
|------|------|------|
| 8080 | `api_server.py` | Web 页面 + REST/SSE 接口 |
| 5005 | `a2a_server/weather_server.py` | 天气查询代理 |
| 5006 | `a2a_server/ticket_server.py` | 票务代理（火车/机票/演唱会） |
| 5007 | `a2a_server/trip_server.py` | 行程管家（租车/旅游团/保险） |
| 5008 | `a2a_server/itinerary_server.py` | **行程规划 + 酒店代理**（含地图能力） |
| 8001 | `mcp_server/mcp_ticket_server.py` | 票务 MCP 工具 |
| 8002 | `mcp_server/mcp_weather_server.py` | 天气 MCP 工具 |
| 8003 | `mcp_server/mcp_trip_server.py` | 租车/旅游团/保险 MCP 工具 |
| 8004 | `mcp_server/mcp_hotel_server.py` | **酒店 MCP 工具** |
| 8005 | `mcp_server/mcp_amap_server.py` | **高德地图 MCP 工具** |

## 环境变量

在项目根目录建 `.env`（`start_all.py`、`check_env.py`、`config.py` 都会通过 `load_dotenv()` 读取）：

```
DASHSCOPE_API_KEY=你的通义千问Key     # 必填
AMAP_API_KEY=你的高德Web服务Key       # 可选
```

`.env` 已被 `.gitignore` 忽略，不要提交到版本库，也不要把 Key 写回源码。
高德 Key 申请：高德开放平台 → 应用管理 → 创建应用 → 添加 Key → 服务平台选 **Web服务**。
未配置时，地图类工具会返回 `status=disabled`，行程规划仍可用但**不含真实通勤时间与距离**。

快速上手命令与排障见 `QUICKSTART.md`。

## 数据库初始化

按顺序在 `travel_rag` 库执行：

```sql
-- 1. 建库建表（含 hotels 表）
source sql/create_all_tables.sql

-- 2. 业务数据
source sql/insert_may01_data.sql
source sql/insert_hotel_data.sql
```

旅游团向量数据另需 Milvus 已启动，再执行 `python sql/init_tour_group_rag.py`。

## 启动

```bash
python check_env.py            # 先自检：依赖、库表、密钥、端口、Milvus
python start_all.py            # 启动全部服务
python stop_all.py             # 停止全部服务（只杀目标端口上的 python 进程）
python start_all.py --only mcp # 只启动 MCP 工具服务
python start_all.py --skip 高德地图MCP
```

打开 <http://127.0.0.1:8080> 。重复运行 `start_all.py` 时若提示端口已占用，说明服务已在运行，这是保护机制，不是错误。

`check_env.py` 会把阻塞项（必须解决）和警告项（功能退化）分开列出，据此判断能否直接启动。

## 依赖安装

项目自带 `.venv`，或用本目录的 `requirements.txt` 重建（已锁定实测可用的版本）：

```bash
uv venv .venv
uv pip install -r requirements.txt

# 没有 uv 时
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

若 `pip install` 报 `No matching distribution found`，多半是全局 pip 源配置失效，
显式加 `-i https://mirrors.aliyun.com/pypi/simple/` 即可。注意工作区根目录那个
`requirements.txt` 属于另外两个项目，不要用错。

## 支持的意图

| 意图 | 处理者 | 能力 |
|------|--------|------|
| weather | 天气代理 | 按城市/日期查询天气，支持和风 API 与本地库双数据源 |
| flight / train / concert | 票务代理 | 机票、火车票、演唱会票查询与预订 |
| order | 票务代理 | 票务预订 |
| car_rental / tour_group / insurance | 行程管家 | 租车、旅游团（Milvus 语义检索）、保险 |
| hotel | 行程规划代理 | 酒店房型查询、真实扣减库存下单 |
| itinerary | 行程规划代理 | 按天行程规划 + 景点就近聚类 + 通勤估算 + 住宿推荐 |
| attraction | 主助手直连 | 景点推荐（会先取目的地天气，避免虚构天气） |
| complex | 行程规划代理兜底 | 复杂旅行请求，代理会主动追问缺失要素 |

## 高德地图 MCP 说明

`mcp_server/mcp_amap_server.py` 把高德 Web 服务封装成标准 MCP 工具，工具名与
高德官方 MCP（`@amap/amap-maps-mcp-server`）保持一致：

- `maps_geo` / `maps_regeocode` —— 地址与坐标互转
- `maps_text_search` / `maps_around_search` —— POI 搜索、周边搜索
- `maps_direction_driving` / `maps_direction_transit_integrated` / `maps_direction_walking` —— 路线规划
- `maps_distance` —— 距离测量

选择自建 HTTP MCP 而不是官方 stdio 版的原因：本项目所有子代理都用
`to_langchain_tool(URL)` 按 HTTP 加载工具，自建版与之完全一致，无需 Node/npx 依赖。
后续若要切到官方 MCP，只需替换工具来源地址，Agent 提示词无需改动。

## MCP 工具适配（重要）

子代理不直接使用 `python_a2a.to_langchain_tool()`，而是统一走 `utils/mcp_tools.py`。

原因：`to_langchain_tool()` 把每个 MCP 工具包装成**单输入 `Tool`**（没有 `args_schema`），
只认 `"city=成都&max_price=600"` 这类字符串或单参数裸值。而 `create_tool_calling_agent`
发出的是结构化 `tool_calls`（字典），LangChain 遇到多键输入会直接抛：

```
ToolException: Too many arguments to single-input tool query_hotel
```

也就是说，**所有多参数工具（query_hotel / query_weather / query_train / query_car_rental …）
在 tool-calling 模式下都会失败**，只有恰好传一个参数时才侥幸能跑。

`utils/mcp_tools.py` 的做法：读取 MCP 服务 `GET /tools` 返回的 JSON Schema
（python_a2a 的 FastMCP 会正确导出 `properties` / `required`），
用 pydantic 动态生成 `args_schema` 再包成 `StructuredTool`，执行时 `POST /tools/{name}`。
服务端一行都不用改。若将来切换到支持标准 MCP 协议的工具服务，只需替换这一个文件。

## 已知限制

- 票务、租车、旅游团、保险的"预订"仍是模拟返回，只有酒店预订会真实扣减库存。
- 记忆为全局单份，多用户同时访问会互相覆盖对话历史。
- 未接入酒店真实房价日历，`check_in/check_out` 仅用于计算晚数与总价。
- python_a2a 的 FastAPI 服务只暴露 REST（`/tools`、`/tools/{name}`），不支持标准
  MCP streamable-http 传输，因此不能直接用 `langchain_mcp_adapters` 或官方 MCP 客户端连接。
