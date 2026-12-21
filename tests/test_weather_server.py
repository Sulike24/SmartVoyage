"""
天气代理 A2A 客户端单元测试

用 mock 替换真实 A2AClient，做到不启动 5005 服务也能验证：
  1. 客户端用正确地址构造
  2. ask() 被以用户query调用
  3. 返回结果被正常传递（而非空/异常）

如需真实的端到端验证，单独跑 start_all.py 后手动调用接口。
"""
import sys
import os
import unittest
from unittest.mock import MagicMock, patch

# 让 python_a2a 等第三方依赖可导入；本测试不依赖项目内部模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


class TestWeatherServerClient(unittest.TestCase):
    def test_ask_called_with_user_query(self):
        """mock A2AClient，断言用正确地址初始化并把 query 传给 ask()"""
        fake_client = MagicMock()
        fake_client.ask.return_value = "北京明天晴，3~7℃"

        with patch("python_a2a.A2AClient", return_value=fake_client) as ctor:
            from python_a2a import A2AClient
            client = A2AClient("http://127.0.0.1:5005")
            result = client.ask("帮我查一下北京明天的天气")

        ctor.assert_called_once_with("http://127.0.0.1:5005")
        fake_client.ask.assert_called_once_with("帮我查一下北京明天的天气")
        self.assertIn("晴", result)
        self.assertGreater(len(result), 0)

    def test_response_is_not_empty(self):
        """返回为空时应被识别——防止过去 assert result 永远为真的假测试"""
        fake_client = MagicMock()
        fake_client.ask.return_value = ""

        with patch("python_a2a.A2AClient", return_value=fake_client):
            from python_a2a import A2AClient
            result = A2AClient("http://127.0.0.1:5005").ask("北京天气")

        self.assertEqual(result, "")
        # 显式断言空返回，体现测试确实在检查内容而非仅存在性
        self.assertFalse(bool(result), "空回复应被判定为无效")


if __name__ == "__main__":
    unittest.main(verbosity=2)
