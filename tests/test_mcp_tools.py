"""
MCP 工具适配层单元测试（mock HTTP，无网络依赖）

覆盖 utils/mcp_tools.py 的核心路径：
  1. call_mcp_tool 的成功/失败分支
  2. load_mcp_tools 把 /tools 描述转成 StructuredTool
  3. 可选参数 None 过滤
  4. 全部服务失败时抛异常
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

_HERE = os.path.dirname(os.path.abspath(__file__))
_SVC = os.path.dirname(_HERE)
_PARENT = os.path.dirname(_SVC)
for _p in (_PARENT, _SVC):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data
        self.text = text

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise Exception(f"HTTP {self.status_code}")


class TestCallMcpTool(unittest.TestCase):
    def test_success_extracts_text(self):
        from utils.mcp_tools import call_mcp_tool
        resp = FakeResponse(200, {"content": [{"type": "text", "text": "北京晴 3℃"}]})
        with patch("utils.mcp_tools.requests.post", return_value=resp) as post:
            out = call_mcp_tool("http://x", "query_weather", {"city": "北京"})
        self.assertEqual(out, "北京晴 3℃")
        post.assert_called_once_with(
            "http://x/tools/query_weather", json={"city": "北京"}, timeout=120
        )

    def test_filters_none_arguments(self):
        from utils.mcp_tools import call_mcp_tool
        resp = FakeResponse(200, {"content": [{"text": "ok"}]})
        with patch("utils.mcp_tools.requests.post", return_value=resp) as post:
            call_mcp_tool("http://x", "t", {"city": "成都", "star": None, "max_price": 600})
        sent = post.call_args.kwargs["json"]
        self.assertEqual(sent, {"city": "成都", "max_price": 600})
        self.assertNotIn("star", sent)

    def test_http_error_returns_message(self):
        from utils.mcp_tools import call_mcp_tool
        with patch("utils.mcp_tools.requests.post", return_value=FakeResponse(500, text="boom")):
            out = call_mcp_tool("http://x", "t", {})
        self.assertIn("HTTP 500", out)

    def test_network_exception_returns_message(self):
        from utils.mcp_tools import call_mcp_tool
        with patch("utils.mcp_tools.requests.post", side_effect=Exception("conn refused")):
            out = call_mcp_tool("http://x", "t", {})
        self.assertIn("失败", out)


class TestLoadMcpTools(unittest.TestCase):
    def test_builds_structured_tools(self):
        from utils.mcp_tools import load_mcp_tools
        tools_desc = [{
            "name": "query_hotel",
            "description": "查酒店",
            "parameters": {
                "type": "object",
                "properties": {
                    "city": {"type": "string", "description": "城市"},
                    "max_price": {"type": "integer", "description": "预算"},
                },
                "required": ["city"],
            },
        }]
        resp = FakeResponse(200, tools_desc)
        with patch("utils.mcp_tools.requests.get", return_value=resp):
            tools = load_mcp_tools("http://x")
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0].name, "query_hotel")
        # 关键：StructuredTool 带 args_schema，这就是解决多参数调用失败的核心
        self.assertIsNotNone(tools[0].args_schema)
        self.assertEqual(set(tools[0].args), {"city", "max_price"})

    def test_all_urls_fail_raises(self):
        from utils.mcp_tools import load_tools_from_urls
        with patch("utils.mcp_tools.requests.get", side_effect=Exception("down")):
            with self.assertRaises(RuntimeError):
                load_tools_from_urls(["http://a", "http://b"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
