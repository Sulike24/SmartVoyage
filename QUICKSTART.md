# SmartVoyage · 快速上手

一页够用的操作手册。架构和设计说明见 `README.md`。

## 1. 首次部署（换机器时照这个走）

```bash
cd SmartVoyage

# 建虚拟环境（推荐 uv，快得多；没有 uv 就用 python -m venv）
uv venv .venv
uv pip install -r requirements.txt

# 没有 uv 的备用写法
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/
```

> `requirements.txt` 锁定的是 **2026-12-13 实测可运行的版本组合**。
> 不要升级 `mcp`（必须 1.18.0）、`pydantic`（必须 2.11.7）、`python-a2a`（必须 0.5.4），原因写在文件头部注释里。
> 工作区根目录也有个 `requirements.txt`，那是另外两个项目的全量依赖，别拿来装这里。

**配置密钥**：在项目根目录建 `.env`（已有就改）：

```
DASHSCOPE_API_KEY=你的通义千问Key
AMAP_API_KEY=你的高德Web服务Key
```

`.env` 已被 `.gitignore` 忽略，不会进版本库。高德 Key 可选，不配则地图能力降级。

**初始化数据库**：MySQL 里建好 `travel_rag` 库，按顺序执行：

```sql
source sql/create_all_tables.sql
source sql/insert_may01_data.sql
source sql/insert_hotel_data.sql
source sql/insert_recent_tickets.sql     -- 未来 30 天车次，让"明天"这类查询有数据
```

旅游团语义检索还需先启动 Milvus，再执行 `python sql/init_tour_group_rag.py`。

## 2. 日常操作

```bash
python check_env.py        # 自检：依赖/库表/密钥/端口/Milvus，先看有没有阻塞项
python start_all.py        # 启动全部 10 个服务
python stop_all.py         # 停止全部 10 个服务（只杀目标端口上的 python 进程）
```

打开 <http://127.0.0.1:8080>。

单组启动：`python start_all.py --only mcp` / `--only a2a` / `--only api`
跳过某项：`python start_all.py --skip 高德地图MCP`

改动 `.py` 文件后**必须重启对应服务**才生效——模板和配置在启动时加载进内存，不支持热更新。改 `main_prompts.py` 或 `chat_service.py` 至少重启 8080。

## 3. 端口与服务

| 端口 | 服务 | 源码 |
|------|------|------|
| 8080 | Web + API | `api_server.py` |
| 5005 | 天气代理 | `a2a_server/weather_server.py` |
| 5006 | 票务代理 | `a2a_server/ticket_server.py` |
| 5007 | 行程管家 | `a2a_server/trip_server.py` |
| 5008 | 行程规划 + 酒店 | `a2a_server/itinerary_server.py` |
| 8001 | 票务 MCP | `mcp_server/mcp_ticket_server.py` |
| 8002 | 天气 MCP | `mcp_server/mcp_weather_server.py` |
| 8003 | 租车/团/保险 MCP | `mcp_server/mcp_trip_server.py` |
| 8004 | 酒店 MCP | `mcp_server/mcp_hotel_server.py` |
| 8005 | 高德地图 MCP | `mcp_server/mcp_amap_server.py` |

日志文件：`00-full-code/logs/<端口>.log`，例如 `logs/8080.log`、`logs/5008.log`。

## 4. 出问题先查这里

| 现象 | 原因 | 处理 |
|------|------|------|
| `start_all.py` 说端口全被占用 | 服务已在运行，这是防重复启动的保护 | 直接用 8080；要重启就先 `python stop_all.py` |
| 模型报 401 | Key 没生效 | 先发一个真实请求验证，别只看「Key 已设置」；确认 `.env` 在**项目根目录** |
| 服务起不来，只看到退出码 | 子进程输出以前被丢弃 | 现在都写进 `logs/<端口>.log`，直接看日志 |
| 酒店查到了却回复「未获取到行程数据」 | 总结模板把纯酒店列表当成了空行程 | 已修复：`summarize_itinerary_prompt()` 会先判断结果形态 |
| 票务查「明天」没有车次 | 未导入近期数据 | 执行 `sql/insert_recent_tickets.sql`（覆盖 2026-12-14 起 30 天） |
| 相对日期算错一天 | `intent_prompt` 没注入 `current_date` | 已修复：模板补了 `{current_date}`，调用处传带星期几的日期 |
| 旅游团检索无结果 | 未装 pymilvus / Milvus 未启动 | 会自动降级返回空，租车和保险不受影响 |
| 改了 Prompt 没反应 | 未重启服务 | 重启 8080（改子代理 prompt 则重启对应代理） |
| 行程规划要等近 100 秒 | 多次 LLM 调用 + 地图调用 | 属正常现象，别误判为卡死（超时阈值 180 秒） |

## 5. 演示用例（均已实测通过）

| 提问 | 预期 | 耗时 |
|------|------|------|
| 成都有什么酒店？600 以内的 | 3 家酒店，含房型与价格 | 约 22 秒 |
| 成都明天天气怎么样 | 真实天气，含温度湿度 | 约 15 秒 |
| 帮我规划成都三天行程，两个人 | Day1–3 + 住宿 + 预算 | 约 98 秒 |
| 明天从郑州到北京的车票 | 3 趟 G 字头 + 三档席别 | 约 19 秒 |
| 5月1日成都到重庆的高铁票 | 票务列表 | 约 13 秒 |

注意最后一条：务必用种子数据里存在的日期。

## 6. 当前已知限制

- `AMAP_API_KEY` 未配置 → 行程无真实通勤距离，酒店无「距景区多远」；模型可能用常识补一句，属未核实推断。
- Milvus 未启动 → 旅游团语义检索不可用（其余功能正常）。
- 票务数据只有 2026-05-01 / 05-02 两天，覆盖其它日期需补数据。
- 行程规划耗时较长，接近 180 秒超时阈值。

## 7. 代码导航

只想读懂项目，按这个顺序看三个文件：

1. `config.py` —— 知道系统有哪些能力
2. `main_prompts.py` —— 知道主助手怎么思考
3. `chat_service.py`（1068 行）—— 知道任务怎么调度

`utils/mcp_tools.py` 别删：它把 MCP 的 JSON Schema 转成 `StructuredTool`，解决 `python_a2a.to_langchain_tool()` 产出单输入工具导致多参数调用失败的问题。四个子代理都依赖它。
