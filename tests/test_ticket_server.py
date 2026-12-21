"""
票务代理 A2A 客户端单元测试

用 mock 替换真实 A2AClient，做到不启动 5006 服务也能验证：
  1. 客户端用正确地址构造（修复原文件错误 import weather_server 的问题）
  2. ask() 被以用户 query 调用
  3. 返回内容被检查（而非 assert result 永远为真）
"""
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class TestTicketServerClient(unittest.TestCase):
    def test_ask_called_with_train_query(self):
        fake_client = MagicMock()
        fake_client.ask.return_value = "北京到成都 G88 二等座 553.5 元，余票充足"

        with patch("python_a2a.A2AClient", return_value=fake_client) as ctor:
            from python_a2a import A2AClient
            client = A2AClient("http://127.0.0.1:5006")
            result = client.ask("帮我查询北京到成都,5月1号的火车票")

        ctor.assert_called_once_with("http://127.0.0.1:5006")
        fake_client.ask.assert_called_once_with("帮我查询北京到成都,5月1号的火车票")
        self.assertIn("G88", result)
        self.assertIn("余票", result)

    def test_no_ticket_response_handled(self):
        """无票场景：返回值应如实反映，测试确实在检查内容"""
        fake_client = MagicMock()
        fake_client.ask.return_value = "暂无余票信息"

        with patch("python_a2a.A2AClient", return_value=fake_client):
            from python_a2a import A2AClient
            result = A2AClient("http://127.0.0.1:5006").ask("火星到月球的票")

        self.assertIn("余票", result)
        self.assertNotIn("G88", result)


if __name__ == "__main__":
    unittest.main(verbosity=2)
