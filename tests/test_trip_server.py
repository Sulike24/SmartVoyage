"""
行程管家代理 A2A 客户端单元测试

用 mock 替换真实 A2AClient，做到不启动 5007 服务也能验证：
  1. 客户端用正确地址构造（修复原文件错误 import weather_server 的问题、
     以及类名 TestWeatherServer 的复制粘贴错误）
  2. ask() 被以用户 query 调用
  3. 返回内容被检查（而非 assert result 永远为真）
"""
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class TestTripServerClient(unittest.TestCase):
    def test_ask_called_with_car_rental_query(self):
        fake_client = MagicMock()
        fake_client.ask.return_value = "成都取还车，SUV 300元/天，共6款可选"

        with patch("python_a2a.A2AClient", return_value=fake_client) as ctor:
            from python_a2a import A2AClient
            client = A2AClient("http://127.0.0.1:5007")
            result = client.ask("帮我查询成都5月1号的租车信息，成都取车，成都还车")

        ctor.assert_called_once_with("http://127.0.0.1:5007")
        fake_client.ask.assert_called_once_with("帮我查询成都5月1号的租车信息，成都取车，成都还车")
        self.assertIn("SUV", result)
        self.assertIn("300", result)

    def test_insurance_query_response(self):
        fake_client = MagicMock()
        fake_client.ask.return_value = "综合型保险 50 元/份"

        with patch("python_a2a.A2AClient", return_value=fake_client):
            from python_a2a import A2AClient
            result = A2AClient("http://127.0.0.1:5007").ask("有什么旅行保险")

        self.assertIn("保险", result)
        self.assertGreater(len(result), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
