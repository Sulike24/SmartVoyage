"""
酒店预订并发安全测试（真实数据库）

验证修复"超卖"缺陷：20 个线程同时抢订只有 1 间房的房型，
期望恰好 1 个成功、其余全部 no_data，且库存不能变负。

运行方式：
    pytest tests/test_hotel_concurrency.py -q
前置：MySQL travel_rag 库可连接（与集成测试同环境）。
测试会在库中临时插入一条房型，结束后删除，不污染种子数据。
"""
import json
import os
import sys
import threading
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SVC = os.path.dirname(_HERE)
_PARENT = os.path.dirname(_SVC)
for _p in (_PARENT, _SVC):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config import Config
import mysql.connector

TEST_HOTEL = "__并发测试酒店__"
TEST_CITY = "__测试城市__"
TEST_ROOM = "测试房型"


class TestHotelOrderConcurrency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        conf = Config()
        cls.conn = mysql.connector.connect(
            host=conf.host, user=conf.user, password=conf.password, database=conf.database
        )
        cur = cls.conn.cursor()
        # 清理可能残留的测试房型，再插入只剩 1 间的房型
        cur.execute("DELETE FROM hotels WHERE hotel_name=%s AND city=%s", (TEST_HOTEL, TEST_CITY))
        cls.conn.commit()
        cur.execute(
            "INSERT INTO hotels (hotel_name, city, address, room_type, price_per_night, "
            "total_rooms, remaining_rooms) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (TEST_HOTEL, TEST_CITY, "测试地址", TEST_ROOM, 100.00, 1, 1),
        )
        cls.conn.commit()
        cur.close()

    @classmethod
    def tearDownClass(cls):
        cur = cls.conn.cursor()
        cur.execute("DELETE FROM hotels WHERE hotel_name=%s AND city=%s", (TEST_HOTEL, TEST_CITY))
        cls.conn.commit()
        cur.close()
        cls.conn.close()

    def test_only_one_order_succeeds_under_concurrency(self):
        from mcp_server.mcp_hotel_server import HotelService

        # 每个线程用自己的 service 实例（各自独立连接，模拟真实并发请求）
        results = []
        barrier = threading.Barrier(20)

        def worker():
            svc = HotelService()
            barrier.wait()  # 让 20 个线程同时出发，放大竞争窗口
            out = svc.order_hotel(TEST_HOTEL, TEST_CITY, "2026-12-25",
                                  nights=1, room_type=TEST_ROOM, number=1)
            results.append(json.loads(out))

        threads = [threading.Thread(target=worker) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        success = [r for r in results if r.get("status") == "success"]
        no_data = [r for r in results if r.get("status") == "no_data"]
        self.assertEqual(len(results), 20, "20 个请求都应有返回")
        self.assertEqual(len(success), 1, f"只能有 1 单成功，实际 {len(success)} 单（超卖！）")
        self.assertEqual(len(no_data), 19, f"其余 19 单应无房，实际 {len(no_data)} 单")

        # 库存不能被扣成负数
        cur = self.conn.cursor(dictionary=True)
        cur.execute("SELECT remaining_rooms FROM hotels WHERE hotel_name=%s AND city=%s",
                    (TEST_HOTEL, TEST_CITY))
        row = cur.fetchone()
        cur.close()
        self.assertEqual(row["remaining_rooms"], 0, "库存应恰好为 0，不能为负")


if __name__ == "__main__":
    unittest.main(verbosity=2)
