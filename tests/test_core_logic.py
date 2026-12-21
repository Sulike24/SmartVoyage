"""
核心逻辑单元测试（纯函数 / 无外部依赖）

覆盖三类高频考点：
  1. 启发式路由 _should_skip_planning —— 决定是否省一次 LLM 调用
  2. MCP 工具参数模型 _build_args_model —— 解决"多参数工具调用失败"的关键
  3. 意图响应 JSON 清理 —— 大模型返回 ```json ...``` 时的正则处理

这些都不需要数据库/网络/LLM，用 ChatService.__new__ 绕过重量级构造函数。
"""
import os
import re
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_SVC = os.path.dirname(_HERE)
_PARENT = os.path.dirname(_SVC)
for _p in (_PARENT, _SVC):
    if _p not in sys.path:
        sys.path.insert(0, _p)


class TestShouldSkipPlanning(unittest.TestCase):
    """启发式路由：单意图/独立多意图跳过规划，含 order/itinerary 则需规划"""

    def setUp(self):
        # 绕过 __init__（不连 DB、不加载 LLM、不注册 agent）
        from chat_service import ChatService
        self.svc = ChatService.__new__(ChatService)

    def test_single_intent_skips(self):
        self.assertTrue(self.svc._should_skip_planning(["weather"]))

    def test_empty_intents_skips(self):
        self.assertTrue(self.svc._should_skip_planning([]))

    def test_independent_multi_intents_skip(self):
        self.assertTrue(self.svc._should_skip_planning(["weather", "flight", "train"]))

    def test_order_triggers_planning(self):
        # order 是预订动作，需要分步决策，不能跳过
        self.assertFalse(self.svc._should_skip_planning(["weather", "order"]))

    def test_itinerary_triggers_planning(self):
        # itinerary 是多步任务，需进 planning 排顺序
        self.assertFalse(self.svc._should_skip_planning(["itinerary", "hotel"]))

    def test_hotel_is_independent(self):
        # hotel 只是查房型/订房，属独立动作
        self.assertTrue(self.svc._should_skip_planning(["hotel", "weather"]))


class TestBuildArgsModel(unittest.TestCase):
    """MCP 工具动态参数模型：把 JSON Schema 转成 pydantic 模型"""

    def test_required_and_optional_fields(self):
        from utils.mcp_tools import _build_args_model
        schema = {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市"},
                "nights": {"type": "integer", "description": "晚数"},
            },
            "required": ["city"],
        }
        model, err = _build_args_model("query_hotel", schema)
        self.assertIsNone(err)
        fields = model.model_fields
        self.assertEqual(set(fields.keys()), {"city", "nights"})
        self.assertTrue(fields["city"].is_required())
        self.assertFalse(fields["nights"].is_required())

    def test_no_properties_gives_empty_model(self):
        from utils.mcp_tools import _build_args_model
        model, err = _build_args_model("ping", {"type": "object", "properties": {}})
        self.assertIsNone(err)
        self.assertEqual(model.model_fields, {})

    def test_type_mapping(self):
        from utils.mcp_tools import _build_args_model
        schema = {
            "properties": {
                "price": {"type": "number"},
                "flag": {"type": "boolean"},
                "tags": {"type": "array"},
            },
            "required": ["price", "flag", "tags"],
        }
        model, err = _build_args_model("t", schema)
        self.assertIsNone(err)
        ann = {k: v.annotation for k, v in model.model_fields.items()}
        self.assertIs(ann["price"], float)
        self.assertIs(ann["flag"], bool)
        self.assertIs(ann["tags"], list)


class TestIntentJsonCleanup(unittest.TestCase):
    """大模型返回的 ```json ...``` 代码块应被清理成纯 JSON"""

    def _clean(self, raw):
        # 与 chat_service.intent_agent 中一致的正则逻辑
        return re.sub(r'^```json\s*|\s*```$', '', raw).strip()

    def test_strip_json_fence(self):
        raw = '```json\n{"intents": ["weather"]}\n```'
        cleaned = self._clean(raw)
        import json
        self.assertEqual(json.loads(cleaned), {"intents": ["weather"]})

    def test_plain_json_unchanged(self):
        raw = '{"intents": ["train"], "user_queries": {}}'
        self.assertEqual(self._clean(raw), raw)


if __name__ == "__main__":
    unittest.main(verbosity=2)
