"""
需求：实现基于 A2A 的行程规划与酒店管家服务器（ItineraryAssistant），端口 5008

为什么单独成一个子代理：
    酒店和行程规划是同一个问题的两面——"住哪儿"取决于"每天去哪"。
    所以这两件事需要共享同一套地图能力，放在一个 Agent 里最自然；
    票务、天气等已由各自的子代理负责，这里不重复实现。

架构：
    主助手 ChatService (:5004)
        │  A2A 协议
        ▼
    ItineraryServer (:5008)  ← AgentCard: ItineraryAssistant
        │
        │  LangChain Tool-Calling Agent（一次决策，同时可用两套工具）
        │
        ├── [MCP] 酒店工具 :8004  query_hotel / order_hotel
        └── [MCP] 高德地图 :8005  maps_geo / maps_text_search /
                                  maps_around_search / maps_direction_* / maps_distance

典型链路（用户说"帮我规划成都 3 天行程，顺便订个酒店"）：
    1. maps_geo("成都")                    → 拿到城市中心坐标
    2. maps_text_search(景点, city=成都)    → 拿到候选景点与坐标
    3. maps_direction_driving / walking     → 算景点之间距离与通勤时长
    4. 按地理位置把景点分配到每一天（就近原则，减少来回奔波）
    5. query_hotel(成都, 预算/星级)          → 推荐离当天景点近的酒店
    6. 用户确认后 order_hotel(...)          → 真实扣减库存并返回订单号

关键约束（写进 Prompt 里）：
    - 参数不足必须追问，绝不编造城市、日期、价格、距离
    - 高德 Key 未配置时，工具会返回 status=disabled，
      此时必须明说"无法获取实时路线数据"，不得虚构距离与耗时
"""

import asyncio
from datetime import datetime

import pytz
from langchain.agents import AgentExecutor, create_tool_calling_agent
from langchain_core.prompts import ChatPromptTemplate
from langchain_openai import ChatOpenAI
from python_a2a import (A2AServer, AgentCard, AgentSkill, TaskState,
                        TaskStatus, run_server)

try:
    from config import Config
    from create_logger import logger
    from utils.mcp_tools import load_tools_from_urls
except ImportError:  # pragma: no cover
    from SmartVoyage.config import Config
    from SmartVoyage.create_logger import logger
    from SmartVoyage.utils.mcp_tools import load_tools_from_urls

conf = Config()

llm = ChatOpenAI(
    model=conf.model_name,
    base_url=conf.base_url,
    api_key=conf.api_key,
    temperature=conf.temperature
)

# 酒店 MCP（8004）与高德地图 MCP（8005）
HOTEL_MCP_URL = "http://127.0.0.1:8004"
AMAP_MCP_URL = "http://127.0.0.1:8005"

_tools_cache = None


def load_tools(force: bool = False) -> list:
    """
    加载酒店 + 地图两套 MCP 工具，合并成一个工具列表

    使用 utils.mcp_tools 而非 python_a2a 的 to_langchain_tool：
    后者产出的是单输入 Tool，多参数工具在 tool-calling 下会抛
    "Too many arguments to single-input tool"，导致星级/预算/日期等参数传不进去。

    容错策略：
        - 某个 MCP 服务没启动时，只丢那一组工具并记录告警，
          不会让整个子代理不可用（例如只配了地图没起酒店服务）
        - 两组都拿不到才抛异常，由 handle_task 兜底成 FAILED
    """
    global _tools_cache
    if _tools_cache and not force:
        return _tools_cache

    tools = load_tools_from_urls([
        (HOTEL_MCP_URL, "酒店工具"),
        (AMAP_MCP_URL, "高德地图工具"),
    ])

    _tools_cache = tools
    return tools


PLANNER_PROMPT = """你是一位专业的行程规划师兼酒店顾问，可以为用户规划旅行行程并预订酒店。

【可用能力】
- 酒店工具：query_hotel（按城市/星级/预算/关键词查房型）、order_hotel（预订并扣库存）
- 地图工具：maps_geo（地址转坐标）、maps_regeocode、maps_text_search（搜景点）、
  maps_around_search（查某坐标周边）、maps_direction_driving / maps_direction_transit_integrated /
  maps_direction_walking（算距离与耗时）、maps_distance

【规划行程的强制流程】
1. 必要信息只有三项：**城市、天数或起止日期、人数**。三项齐备就必须直接产出计划。
   预算、偏好、出发城市、交通方式、住宿位置都是**可选项**，缺了不要追问：
   预算未说按"中等"处理，偏好未说按"经典人文+美食"处理，出发地未知就只安排市内行程。
   这三类信息绝不能成为追问理由——用户回来补第三遍会非常烦躁。
2. 用 maps_geo 确认城市坐标，再用 maps_text_search 检索该城市的代表性景点
   （可多次搜索，如"成都 景点"、"成都 博物馆"、"成都 美食街"）。
3. 用 maps_distance 或 maps_direction_* 计算景点之间的位置关系与通勤时长，
   **同一天的景点要就近聚类**，避免一天之内在城市两头来回跑。
4. 按天输出行程：每天 2-4 个景点，标注建议时段、交通方式与预估通勤时长。
5. 给出住宿建议：调用 query_hotel，挑选 2-3 家，说明价格、星级、
   以及"距当天主要景点大约多远"（用 maps_distance 计算酒店坐标到景点坐标）。

【预订酒店的规则】
- 只有用户明确表达预订意愿时才调用 order_hotel。
- 调用前必须齐备：hotel_name（与 query_hotel 返回完全一致）、city、check_in（YYYY-MM-DD）、
  nights、room_type、number。缺任何一项都要追问。
- 预订成功后，把订单号、入住/离店日期、房型、总价原样告知用户。

【禁止事项】
- 不得编造城市、日期、价格、距离、耗时、酒店名。
- 如果地图工具返回 status="disabled"（未配置高德 Key），必须明确告诉用户
  "当前无法获取实时路线数据，以下行程为不含通勤时间的建议"，
  绝不允许虚构距离与耗时。
- 如果工具返回 status="no_data"，如实说明没查到，并给出替代查询建议。

【输出格式】
按天分块，例如：
Day 1（5月1日）：宽窄巷子（上午）→ 人民公园（下午）→ 太古里（傍晚）
  交通：步行约 15 分钟 / 打车约 10 分钟（8 元）
住宿建议：成都太古里博舍，大床房 1880 元/晚，距太古里步行 5 分钟
最后附一行总预算估算（门票 + 交通 + 住宿）。

【工具调用预算 —— 必须遵守】
一次规划总共不超过 **10 次工具调用**，否则会撞上迭代上限、导致整次规划失败：
- maps_geo：最多 1 次（只查城市坐标，不需要逐个景点查）
- maps_text_search：最多 3 次（一次搜"城市 景点"通常就够，最多再补博物馆、美食街）
- maps_distance / maps_direction_*：最多 3 次（只对每天的代表性景点算，不必两两都算）
- query_hotel：最多 2 次（第一次按城市+预算查；如结果不足再换关键词查一次，不要按每个商圈各查一次）
若某次工具返回空或报错，不要反复换参数重试；用已有结果直接输出行程。
宁可少算几段通勤，也要**先把行程输出给用户**，不要为了凑细节把迭代数耗光。

【相对日期的换算规则】
当前日期是 {current_date}。把"下周五"这类相对说法换算成 YYYY-MM-DD 时：
- 以自然周（周一为一周起点）为锚点，先确定今天是本周星期几；
- "本周五"= 本周的周五；"下周五"= 下一自然周的周五，不是今天之后的第五天；
- 换算后必须在回复里写明具体日期区间（如"12月25日—12月27日"），方便用户核对。
例如今天是 2026-12-13（星期日），则本周五是 2026-12-18，下周五是 2026-12-25。

"""


def build_agent_executor(tools: list) -> AgentExecutor:
    """组装 Tool-Calling Agent：一次决策可同时调用酒店与地图工具"""
    prompt = ChatPromptTemplate.from_messages([
        ("system", PLANNER_PROMPT),
        ("human", "{input}"),
        ("placeholder", "{agent_scratchpad}"),
    ])
    agent = create_tool_calling_agent(llm, tools, prompt)
    return AgentExecutor(
        agent=agent,
        tools=tools,
        verbose=True,
        # 行程规划要连续调用地图+酒店工具，15 轮很容易在出结果前被截断，
        # 表现为 "Agent stopped due to max iterations."（主助手会误判成"没数据"）。
        max_iterations=40,
        max_execution_time=150,
        handle_parsing_errors=True,
    )


async def query_itinerary(conversation: str) -> dict:
    """
    处理一次行程规划 / 酒店请求

    参数：
        conversation (str): 用户请求，可能包含对话历史与当前问题

    返回值：
        {"status": "success", "message": "..."} 或 {"status": "error", "message": "..."}
    """
    _now = datetime.now(pytz.timezone('Asia/Shanghai'))
    _weekday = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日'][_now.weekday()]
    current_date = f"{_now.strftime('%Y-%m-%d')}（{_weekday}）"

    try:
        tools = load_tools()
        executor = build_agent_executor(tools)
        response = await executor.ainvoke({"input": conversation, "current_date": current_date})
        return {"status": "success", "message": response["output"]}

    except ExceptionGroup as eg:
        first_exc = eg.exceptions[0] if eg.exceptions else eg
        logger.error(f"行程/酒店 MCP 查询出错：{first_exc}")
        return {"status": "error", "message": f"行程/酒店查询出错：{first_exc}"}

    except BaseException as e:
        logger.error(f"行程/酒店查询出错：{str(e)}")
        return {"status": "error", "message": f"行程/酒店查询出错：{str(e)}"}


agent_card = AgentCard(
    name="ItineraryAssistant",
    description="行程规划与酒店管家：基于高德地图能力规划每日行程、估算通勤，并查询/预订酒店",
    url="http://localhost:5008",
    version="1.0.0",
    capabilities={"streaming": True, "memory": True},
    skills=[
        AgentSkill(
            name="plan itinerary",
            description="按城市、天数、预算与偏好规划每日行程，结合地图计算景点位置与通勤时长",
            examples=["帮我规划成都三天行程", "北京两日游怎么安排，我带孩子", "上海周末两天，预算1500"]
        ),
        AgentSkill(
            name="query hotel",
            description="按城市、星级、预算、位置关键词查询可订酒店房型",
            examples=["成都太古里附近有什么五星酒店", "丽江古城里500以内的房间"]
        ),
        AgentSkill(
            name="order hotel",
            description="按酒店名称、入住日期、晚数、房型与房间数预订酒店",
            examples=["帮我订成都太古里博舍大床房，5月1日住两晚", "订一间丽江古城花间堂的家庭房"]
        ),
        AgentSkill(
            name="map assistance",
            description="地理编码、POI 搜索、周边搜索、驾车/公交/步行路线与距离测量",
            examples=["宽窄巷子离太古里多远", "天府广场附近有什么景点"]
        ),
    ]
)


class ItineraryServer(A2AServer):
    """行程规划与酒店管家 A2A 服务器"""

    def __init__(self):
        super().__init__(agent_card=agent_card)

    def handle_task(self, task):
        """接收任务 → 调 Agent → 按结果设置 COMPLETED / INPUT_REQUIRED / FAILED"""
        content = (task.message or {}).get("content", {})
        conversation = content.get("text", "") if isinstance(content, dict) else ""
        logger.info(f"行程/酒店请求: {conversation}")

        try:
            result = asyncio.run(query_itinerary(conversation))
            logger.info(f"行程/酒店返回: {str(result)[:300]}")

            if result.get("status") == "success":
                result_text = result.get("message", "")

                # Agent 发现信息不足时会追问，这里据此标记为"需要用户补充"
                if "请提供" in result_text or "请确认" in result_text:
                    task.status = TaskStatus(
                        state=TaskState.INPUT_REQUIRED,
                        message={"role": "agent", "content": {"text": result_text}}
                    )
                else:
                    task.artifacts = [{"parts": [{"type": "text", "text": result_text}]}]
                    task.status = TaskStatus(state=TaskState.COMPLETED)

            elif result.get("status") == "error":
                task.status = TaskStatus(
                    state=TaskState.FAILED,
                    message={"role": "agent",
                             "content": {"text": result.get("message", "查询失败，请重试。")}}
                )
            else:
                task.status = TaskStatus(
                    state=TaskState.FAILED,
                    message={"role": "agent",
                             "content": {"text": "查询失败，请重试或提供更多细节。"}}
                )
            return task

        except Exception as e:
            logger.error(f"行程/酒店查询失败: {str(e)}")
            task.status = TaskStatus(
                state=TaskState.FAILED,
                message={"role": "agent",
                         "content": {"text": f"查询失败: {str(e)} 请重试或提供更多细节。"}}
            )
            return task


if __name__ == "__main__":
    server = ItineraryServer()

    print("\n=== 服务器信息 ===")
    print(f"名称: {server.agent_card.name}")
    print(f"描述: {server.agent_card.description}")
    print("\n技能:")
    for skill in server.agent_card.skills:
        print(f"- {skill.name}: {skill.description}")

    run_server(server, host="127.0.0.1", port=5008)
