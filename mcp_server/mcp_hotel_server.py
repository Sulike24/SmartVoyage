"""
需求：酒店 MCP Server —— 为智能旅行助手提供酒店查询与预订的 MCP 工具

功能：
  - query_hotel：按城市 / 星级 / 预算 / 关键词查询可订酒店房型
  - order_hotel：按酒店名称 + 入住日期 + 晚数真实扣减库存并生成订单号

技术要点：
  1. MySQL 参数化查询（%s 占位符），防止 SQL 注入
  2. 预订真实更新 hotels.remaining_rooms，而非只返回一句"预订成功"
  3. 通过 FastMCP 注册为 MCP 工具，供 ItineraryAssistant 的 LangChain Agent 调用
  4. 启动端口 8004，与票务 8001 / 天气 8002 / 行程 8003 并列

启动方式：
    python mcp_server/mcp_hotel_server.py
    访问地址：http://127.0.0.1:8004/mcp

返回格式（统一 JSON 字符串）：
    {"status": "success", "data": [...]}
    {"status": "no_data", "message": "..."}
    {"status": "error",   "message": "..."}
"""

import json
import random
import string
from datetime import date, datetime, timedelta
from decimal import Decimal

import mysql.connector
import uvicorn
from python_a2a import FastMCP, create_fastapi_app

# 兼容两种运行方式：在 SmartVoyage 目录下直接运行，或以包的方式从上级目录运行
try:
    from config import Config
    from create_logger import logger
    from utils.format import DateEncoder, default_encoder
except ImportError:  # pragma: no cover - 取决于启动时的 sys.path
    from SmartVoyage.config import Config
    from SmartVoyage.create_logger import logger
    from SmartVoyage.utils.format import DateEncoder, default_encoder

conf = Config()


class HotelService:
    """酒店查询与预订服务类"""

    def __init__(self):
        """建立 MySQL 连接，复用长连接"""
        self.conn = mysql.connector.connect(
            host=conf.host,
            user=conf.user,
            password=conf.password,
            database=conf.database
        )

    def _execute_query(self, sql: str, params: list = None) -> str:
        """执行参数化查询，返回统一 JSON 字符串"""
        try:
            cursor = self.conn.cursor(dictionary=True)
            cursor.execute(sql, params or [])
            results = cursor.fetchall()
            cursor.close()

            for result in results:
                for key, value in result.items():
                    if isinstance(value, (date, datetime, timedelta, Decimal)):
                        result[key] = default_encoder(value)

            return json.dumps(
                {"status": "success", "data": results} if results
                else {"status": "no_data", "message": "未找到符合条件的酒店，请放宽城市/星级/价格条件。"},
                cls=DateEncoder, ensure_ascii=False
            )
        except Exception as e:
            logger.error(f"酒店查询错误: {str(e)}")
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)

    # ========== 查询 ==========

    def query_hotel(self, city: str, check_in: str = None, check_out: str = None,
                    star: int = None, max_price: float = None, keyword: str = None) -> str:
        """
        查询酒店房型

        参数：
            city: 城市，如 "成都"
            check_in / check_out: 入住/离店日期（YYYY-MM-DD），仅用于计算晚数并回显
            star: 最低星级（1-5）
            max_price: 每晚最高预算（元）
            keyword: 关键词，可匹配酒店名 / 商圈 / 地址，如 "太古里"、"宽窄巷子"
        """
        nights = self._calc_nights(check_in, check_out)
        logger.info(f"查询酒店: city={city}, star={star}, max_price={max_price}, "
                    f"keyword={keyword}, nights={nights}")

        sql = ("SELECT id, hotel_name, brand, city, district, address, lng, lat, star, rating, "
               "room_type, price_per_night, remaining_rooms, breakfast, free_cancel, distance_to_center "
               "FROM hotels WHERE city = %s AND remaining_rooms > 0")
        params = [city]

        if star:
            sql += " AND star >= %s"
            params.append(star)
        if max_price:
            sql += " AND price_per_night <= %s"
            params.append(max_price)
        if keyword:
            sql += " AND (hotel_name LIKE %s OR district LIKE %s OR address LIKE %s)"
            like = f"%{keyword}%"
            params.extend([like, like, like])

        # 排序：星级高、评分高、价格低的优先，便于直接给用户推荐
        sql += " ORDER BY star DESC, rating DESC, price_per_night ASC LIMIT 20"

        raw = self._execute_query(sql, params)

        # 在有查询结果时附加晚数与总价，减少上层 Agent 的计算负担
        try:
            payload = json.loads(raw)
            if payload.get("status") == "success" and nights:
                for item in payload["data"]:
                    item["nights"] = nights
                    item["total_price"] = round(float(item["price_per_night"]) * nights, 2)
                return json.dumps(payload, ensure_ascii=False)
        except Exception:
            pass
        return raw

    # ========== 预订 ==========

    def order_hotel(self, hotel_name: str, city: str, check_in: str,
                    nights: int = 1, room_type: str = None, number: int = 1) -> str:
        """
        预订酒店：校验库存 → 扣减 remaining_rooms → 生成订单号

        参数：
            hotel_name: 酒店名称，需与查询结果一致
            city: 城市
            check_in: 入住日期（YYYY-MM-DD）
            nights: 入住晚数
            room_type: 房型，如 "大床房"、"双床房"、"家庭房"、"套房"
            number: 房间数
        """
        logger.info(f"预订酒店: {city}/{hotel_name}, 房型={room_type}, "
                    f"入住={check_in}, {nights}晚, {number}间")

        # 参数兜底，避免 LLM 传入字符串数字或 None
        try:
            nights = int(nights or 1)
            number = int(number or 1)
        except (TypeError, ValueError):
            return json.dumps({"status": "error", "message": "入住晚数和房间数必须为整数。"},
                              ensure_ascii=False)

        if nights <= 0 or number <= 0:
            return json.dumps({"status": "error", "message": "入住晚数和房间数必须大于 0。"},
                              ensure_ascii=False)

        try:
            cursor = self.conn.cursor(dictionary=True)

            # 1. 定位房型：未指定房型时取该酒店价格最低的可订房型
            if room_type:
                cursor.execute(
                    "SELECT id, hotel_name, room_type, price_per_night, remaining_rooms "
                    "FROM hotels WHERE city = %s AND hotel_name = %s AND room_type = %s",
                    [city, hotel_name, room_type]
                )
            else:
                cursor.execute(
                    "SELECT id, hotel_name, room_type, price_per_night, remaining_rooms "
                    "FROM hotels WHERE city = %s AND hotel_name = %s AND remaining_rooms > 0 "
                    "ORDER BY price_per_night ASC LIMIT 1",
                    [city, hotel_name]
                )

            row = cursor.fetchone()
            if not row:
                cursor.close()
                return json.dumps({
                    "status": "no_data",
                    "message": f"未找到 {city} 的「{hotel_name}」"
                               f"{('（房型：' + room_type + '）') if room_type else ''}，请先调用 query_hotel 确认酒店名称与房型。"
                }, ensure_ascii=False)

            # 2+3. 原子扣减库存（防超卖）
            # 关键：不能用"先 SELECT 查库存判断、再 UPDATE 扣减"——两步之间无锁，
            # 并发下多个线程会同时读到旧库存、都判断通过，导致超卖（库存变负）。
            # 改为一条带条件的 UPDATE：只有剩余房间 >= number 才会扣减成功。
            # MySQL 的 UPDATE 是行级原子操作，rowcount 即"是否抢到库存"。
            cursor.execute(
                "UPDATE hotels SET remaining_rooms = remaining_rooms - %s "
                "WHERE id = %s AND remaining_rooms >= %s",
                [number, row["id"], number]
            )
            if cursor.rowcount != 1:
                # 没抢到：库存已被其他请求扣走。回滚并如实返回
                self.conn.rollback()
                cursor.close()
                # 查一下当前真实剩余，给出友好提示
                cur2 = self.conn.cursor(dictionary=True)
                cur2.execute("SELECT remaining_rooms FROM hotels WHERE id = %s", [row["id"]])
                fresh = cur2.fetchone()
                cur2.close()
                left = fresh["remaining_rooms"] if fresh else 0
                return json.dumps({
                    "status": "no_data",
                    "message": f"「{row['hotel_name']}」{row['room_type']} 当前仅剩 "
                               f"{left} 间，无法预订 {number} 间。"
                }, ensure_ascii=False)

            self.conn.commit()
            # 扣减后重新读取真实剩余，避免用 SELECT 时的旧值回显
            cur2 = self.conn.cursor(dictionary=True)
            cur2.execute("SELECT remaining_rooms FROM hotels WHERE id = %s", [row["id"]])
            fresh = cur2.fetchone()
            cur2.close()
            remaining_after = fresh["remaining_rooms"] if fresh else row["remaining_rooms"] - number

            # 4. 生成订单信息
            order_no = "HT" + datetime.now().strftime("%Y%m%d%H%M%S") + \
                       "".join(random.choices(string.digits, k=4))
            total = round(float(row["price_per_night"]) * nights * number, 2)

            try:
                check_out = (datetime.strptime(check_in, "%Y-%m-%d") +
                             timedelta(days=nights)).strftime("%Y-%m-%d")
            except (TypeError, ValueError):
                check_out = "入住日 + %d 晚" % nights

            result = {
                "status": "success",
                "order_no": order_no,
                "hotel_name": row["hotel_name"],
                "city": city,
                "room_type": row["room_type"],
                "check_in": check_in,
                "check_out": check_out,
                "nights": nights,
                "rooms": number,
                "price_per_night": float(row["price_per_night"]),
                "total_price": total,
                "remaining_after": remaining_after
            }
            cursor.close()
            logger.info(f"酒店预订成功: {order_no}, 总额 {total}")
            return json.dumps(result, ensure_ascii=False)

        except Exception as e:
            logger.error(f"酒店预订错误: {str(e)}")
            try:
                self.conn.rollback()
            except Exception:
                pass
            return json.dumps({"status": "error", "message": str(e)}, ensure_ascii=False)

    @staticmethod
    def _calc_nights(check_in: str = None, check_out: str = None):
        """计算入住晚数，日期缺失或格式异常时返回 None"""
        if not check_in or not check_out:
            return None
        try:
            d1 = datetime.strptime(str(check_in)[:10], "%Y-%m-%d")
            d2 = datetime.strptime(str(check_out)[:10], "%Y-%m-%d")
            nights = (d2 - d1).days
            return nights if nights > 0 else None
        except (TypeError, ValueError):
            return None


def create_hotel_mcp_server():
    """创建并启动酒店 MCP 服务器（端口 8004）"""
    hotel_mcp = FastMCP(name="HotelTools")
    service = HotelService()

    @hotel_mcp.tool(
        name="query_hotel",
        description=("查询酒店房型信息。参数：city(城市，如'成都'), "
                     "check_in(入住日期YYYY-MM-DD，可选), check_out(离店日期YYYY-MM-DD，可选), "
                     "star(最低星级1-5，可选), max_price(每晚最高预算，单位元，可选), "
                     "keyword(关键词，可匹配酒店名/商圈/地址，如'太古里'，可选)")
    )
    def query_hotel(city: str, check_in: str = None, check_out: str = None,
                    star: int = None, max_price: float = None, keyword: str = None) -> str:
        return service.query_hotel(city, check_in, check_out, star, max_price, keyword)

    @hotel_mcp.tool(
        name="order_hotel",
        description=("预订酒店房间。参数：hotel_name(酒店名称，必须与query_hotel返回的hotel_name一致), "
                     "city(城市), check_in(入住日期YYYY-MM-DD), nights(入住晚数，整数), "
                     "room_type(房型，如'大床房'/'双床房'/'家庭房'/'套房'), number(房间数，整数)")
    )
    def order_hotel(hotel_name: str, city: str, check_in: str,
                    nights: int = 1, room_type: str = None, number: int = 1) -> str:
        return service.order_hotel(hotel_name, city, check_in, nights, room_type, number)

    logger.info("=== 酒店MCP服务器信息 ===")
    logger.info(f"名称: {hotel_mcp.name}")

    try:
        print("酒店 MCP 服务器已启动，请访问 http://127.0.0.1:8004/mcp")
        hotel_mcp_server = create_fastapi_app(hotel_mcp)
        uvicorn.run(hotel_mcp_server, host="0.0.0.0", port=8004)
    except Exception as e:
        print(f"服务器启动失败: {e}")


if __name__ == '__main__':
    create_hotel_mcp_server()
