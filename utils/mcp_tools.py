"""
需求：把 python_a2a 的 MCP 工具服务转换成"带正确参数结构"的 LangChain 工具

为什么需要这个模块（重要）：
    python_a2a 自带的 to_langchain_tool() 会把每个 MCP 工具包装成**单输入 Tool**
    （Tool(name, description, func)，没有 args_schema）。它内部只支持两种输入：
        - 形如 "city=成都&max_price=600" 的字符串
        - 单参数工具的裸值
    而 create_tool_calling_agent 生成的是结构化 tool_calls（字典），
    LangChain 对单输入 Tool 收到多个键时会直接抛
        ToolException: Too many arguments to single-input tool
    也就是说：**凡是多参数的 MCP 工具（query_hotel / query_weather / query_train ...），
    在 tool-calling 模式下真实调用都会失败**，只有恰好传一个参数时才侥幸能跑。

本模块的做法：
    读取 MCP 服务 GET /tools 返回的 JSON Schema（python_a2a 的 FastMCP 会正确导出
    properties / required），据此用 pydantic 动态生成 args_schema，
    再用 StructuredTool 包装，使 LLM 看到的就是真实参数列表。
    工具执行仍走 POST /tools/{name}（与 python_a2a 服务端实现一致），无需改动任何 MCP 服务。

兼容性：
    服务端只暴露 REST（/tools、/tools/{name}），不支持标准 MCP streamable-http 传输，
    因此这里不复用 langchain_mcp_adapters，而是直接对接这套 REST 约定。

用法：
    from utils.mcp_tools import load_tools_from_urls
    tools = load_tools_from_urls(["http://127.0.0.1:8004", "http://127.0.0.1:8005"])
"""

import json
from typing import Any, Optional

import requests
from pydantic import Field, create_model

try:
    from langchain_core.tools import StructuredTool
except ImportError:  # pragma: no cover
    StructuredTool = None

try:
    from create_logger import logger
except ImportError:  # pragma: no cover
    from SmartVoyage.create_logger import logger

# JSON Schema 基本类型 → Python 类型
_TYPE_MAP = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}

# 单次工具调用超时（秒）：MCP 服务内部可能再查库/调外部 API，给足时间
CALL_TIMEOUT = 120


def _build_args_model(tool_name: str, param_schema: dict):
    """
    根据 MCP 工具的参数 JSON Schema 动态构造 pydantic 模型

    参数：
        tool_name: 工具名，用于模型命名
        param_schema: {"type":"object","properties":{...},"required":[...]}

    返回：
        (model, None) 或 (None, 原因字符串)
    """
    props = (param_schema or {}).get("properties") or {}
    required = set((param_schema or {}).get("required") or [])

    if not props:
        # 无参数工具：构造空模型即可
        return create_model(f"{tool_name}_Args"), None

    fields = {}
    for name, spec in props.items():
        if not isinstance(spec, dict):
            spec = {}
        py_type = _TYPE_MAP.get(spec.get("type", "string"), str)
        desc = spec.get("description") or ""

        if name in required:
            fields[name] = (py_type, Field(..., description=desc))
        else:
            fields[name] = (Optional[py_type], Field(default=None, description=desc))

    try:
        return create_model(f"{tool_name}_Args", **fields), None
    except Exception as e:
        return None, str(e)


def call_mcp_tool(mcp_url: str, tool_name: str, arguments: dict) -> str:
    """
    调用 MCP 服务的工具（POST /tools/{name}）

    返回：
        工具结果文本；失败时返回以 "错误" 开头的说明（不抛异常，
        避免单个工具失败打断整个 Agent 循环）
    """
    # 过滤 None：可选参数没传时不应该出现在请求体里
    payload = {k: v for k, v in (arguments or {}).items() if v is not None}

    try:
        resp = requests.post(f"{mcp_url}/tools/{tool_name}", json=payload, timeout=CALL_TIMEOUT)
    except Exception as e:
        logger.error(f"MCP 工具 {tool_name} 请求失败: {e}")
        return f"错误：调用 {tool_name} 失败（{e}）"

    if resp.status_code != 200:
        logger.warning(f"MCP 工具 {tool_name} 返回 HTTP {resp.status_code}")
        return f"错误：{tool_name} 返回 HTTP {resp.status_code}，{resp.text[:200]}"

    try:
        data = resp.json()
    except Exception:
        return resp.text[:1000]

    if isinstance(data, dict):
        if data.get("error"):
            return f"错误：{data['error']}"
        # python_a2a 服务端把结果放在 content[0].text
        content = data.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and "text" in first:
                return first["text"]
    return json.dumps(data, ensure_ascii=False)


def _make_tool(mcp_url: str, info: dict):
    """把一条 /tools 描述转成 StructuredTool"""
    name = info.get("name")
    description = info.get("description") or f"MCP 工具 {name}"
    args_model, err = _build_args_model(name, info.get("parameters") or {})

    if args_model is None:
        logger.warning(f"工具 {name} 参数结构构造失败（{err}），该工具将不可用")
        return None

    def _call(**kwargs):
        """StructuredTool 入口：kwargs 已由 args_schema 校验"""
        return call_mcp_tool(mcp_url, name, kwargs)

    return StructuredTool.from_function(
        func=_call,
        name=name,
        description=description,
        args_schema=args_model,
    )


def load_mcp_tools(mcp_url: str, timeout: int = 10) -> list:
    """
    加载单个 MCP 服务上的全部工具

    参数：
        mcp_url: MCP 服务地址，如 "http://127.0.0.1:8004"

    返回：
        list[StructuredTool]
    """
    if StructuredTool is None:
        raise RuntimeError("未安装 langchain-core，无法转换 MCP 工具")

    resp = requests.get(f"{mcp_url}/tools", timeout=timeout)
    resp.raise_for_status()
    infos = resp.json()
    if isinstance(infos, dict):
        infos = infos.get("tools") or []

    tools = []
    for info in infos:
        tool = _make_tool(mcp_url, info)
        if tool is not None:
            tools.append(tool)
    return tools


def load_tools_from_urls(urls) -> list:
    """
    加载多个 MCP 服务的工具并合并

    容错：某个服务不可用时只记告警并跳过，不影响其它服务。
    全部失败则抛异常，由调用方决定如何处理。

    参数：
        urls: 地址列表，或 [(url, 标签), ...] 便于日志区分
    """
    normalized = []
    for item in urls:
        if isinstance(item, (list, tuple)) and len(item) == 2:
            normalized.append((item[0], item[1]))
        else:
            normalized.append((item, item))

    tools = []
    failures = []
    for url, label in normalized:
        try:
            loaded = load_mcp_tools(url)
            tools.extend(loaded)
            logger.info(f"{label} 加载成功：{len(loaded)} 个工具 -> {[t.name for t in loaded]}")
        except Exception as e:
            failures.append(f"{label}({url}): {e}")
            logger.warning(f"{label} 加载失败（{url}）：{e}")

    if not tools:
        raise RuntimeError("所有 MCP 工具服务均不可用：" + "；".join(failures))

    if failures:
        logger.warning("部分 MCP 服务不可用：" + "；".join(failures))

    return tools
