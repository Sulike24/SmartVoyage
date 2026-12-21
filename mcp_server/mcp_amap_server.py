"""
需求：高德地图 MCP Server —— 为行程规划与酒店推荐提供地图能力的 MCP 工具服务

为什么需要它：
    行程规划要回答"哪天去哪几个景点、怎么走、要多久"，
    酒店推荐要回答"住哪儿离景点近"。这两件事都离不开：
      - 把地名换成经纬度（地理编码）
      - 搜出城市里有什么景点（POI 搜索 / 周边搜索）
      - 算出两个点之间的距离和通勤时长（路径规划）
    因此把高德 Web 服务封装成标准 MCP 工具，供 ItineraryAssistant 的 Agent 调用。

工具命名与高德官方 MCP（@amap/amap-maps-mcp-server）保持一致，
后续如需切换到官方 stdio 版 MCP，上层 Agent 的提示词无需改动。

提供的工具（端口 8005）：
    maps_geo                       地址 → 经纬度
    maps_regeocode                 经纬度 → 地址
    maps_text_search               关键字搜索 POI（找景点/商场/地铁站）
    maps_around_search             指定坐标周边的 POI
    maps_direction_driving         驾车路线（距离/时长/步骤）
    maps_direction_transit_integrated  公共交通路线
    maps_direction_walking         步行路线
    maps_distance                  多点距离测量

启动方式：
    set AMAP_API_KEY=你的高德Web服务Key
    python mcp_server/mcp_amap_server.py
    访问地址：http://127.0.0.1:8005/mcp

说明：
    高德 Web 服务 Key 通过环境变量 AMAP_API_KEY 读取（也可写在 config.py）。
    未配置 Key 时工具仍会注册，但调用会返回 status=disabled 并提示如何配置，
    这样主流程不会因为缺少 Key 而整体崩溃。
"""

import json

import requests
import uvicorn
from python_a2a import FastMCP, create_fastapi_app

try:
    from config import Config
    from create_logger import logger
except ImportError:  # pragma: no cover - 取决于启动时的 sys.path
    from SmartVoyage.config import Config
    from SmartVoyage.create_logger import logger

conf = Config()

AMAP_BASE = "https://restapi.amap.com/v3"
# 单次请求超时（秒），避免高德接口偶发慢响应把 Agent 卡死
TIMEOUT = 10


def _ok(data):
    return json.dumps({"status": "success", "data": data}, ensure_ascii=False)


def _fail(message):
    return json.dumps({"status": "error", "message": message}, ensure_ascii=False)


def _need_key():
    return json.dumps({
        "status": "disabled",
        "message": ("未配置高德地图 Key。请设置环境变量 AMAP_API_KEY（高德开放平台 → 应用管理 → "
                    "Web服务 Key），然后重启本服务。当前地图类问题只能给出粗略建议。")
    }, ensure_ascii=False)


def _get(path: str, params: dict):
    """
    统一的 GET 请求封装，负责拼 key、发请求、校验高德返回码

    高德接口约定：status="1" 表示成功，"0" 表示失败，info 里是原因
    """
    if not conf.amap_api_key:
        return None, _need_key()

    params = dict(params)
    params["key"] = conf.amap_api_key
    params["output"] = "JSON"

    try:
        resp = requests.get(f"{AMAP_BASE}/{path}", params=params, timeout=TIMEOUT)
        payload = resp.json()
    except Exception as e:
        logger.error(f"高德接口调用失败 {path}: {e}")
        return None, _fail(f"高德接口调用失败：{e}")

    if str(payload.get("status")) != "1":
        info = payload.get("info", "未知错误")
        logger.warning(f"高德接口返回失败 {path}: {info}")
        return None, _fail(f"高德接口返回失败：{info}")

    return payload, None


def _to_location(text: str):
    """
    把 "经度,纬度" 或地名统一转成 "lng,lat"

    返回 (location, error_json)：成功时 error_json 为 None
    """
    if not text:
        return None, _fail("缺少坐标或地点参数。")

    text = str(text).strip()
    # 已经是 "lng,lat" 格式，直接使用
    parts = text.split(",")
    if len(parts) == 2:
        try:
            float(parts[0]), float(parts[1])
            return text, None
        except ValueError:
            pass

    # 否则按地名做地理编码
    payload, err = _get("geocode/geo", {"address": text})
    if err:
        return None, err

    geocodes = payload.get("geocodes") or []
    if not geocodes:
        return None, _fail(f"无法解析地点「{text}」，请换一个更完整的地址。")

    return geocodes[0].get("location"), None


class AmapService:
    """高德地图服务：把 Web 服务 API 包装成结构化结果"""

    # ========== 地理编码 ==========

    def maps_geo(self, address: str, city: str = None) -> str:
        """地址转经纬度"""
        logger.info(f"高德地理编码: {address}, city={city}")
        payload, err = _get("geocode/geo", {"address": address, "city": city or ""})
        if err:
            return err

        geocodes = payload.get("geocodes") or []
        if not geocodes:
            return json.dumps({"status": "no_data", "message": f"未找到「{address}」的坐标。"},
                              ensure_ascii=False)

        data = [{
            "formatted_address": g.get("formatted_address"),
            "province": g.get("province"),
            "city": g.get("city") if isinstance(g.get("city"), str) else g.get("province"),
            "district": g.get("district"),
            "location": g.get("location"),
            "level": g.get("level"),
        } for g in geocodes[:5]]
        return _ok(data)

    def maps_regeocode(self, location: str) -> str:
        """经纬度转地址"""
        logger.info(f"高德逆地理编码: {location}")
        payload, err = _get("geocode/regeo", {"location": location})
        if err:
            return err

        regeo = payload.get("regeocode") or {}
        comp = regeo.get("addressComponent") or {}
        return _ok([{
            "formatted_address": regeo.get("formatted_address"),
            "province": comp.get("province"),
            "city": comp.get("city") if isinstance(comp.get("city"), str) else comp.get("province"),
            "district": comp.get("district"),
            "township": comp.get("township"),
            "location": location,
        }])

    # ========== POI 搜索 ==========

    def maps_text_search(self, keywords: str, city: str = None, types: str = None) -> str:
        """关键字搜索 POI，如"成都 宽窄巷子"、"三亚 景点" """
        logger.info(f"高德POI搜索: {keywords}, city={city}, types={types}")
        params = {"keywords": keywords, "offset": 10, "page": 1, "extensions": "base"}
        if city:
            params["city"] = city
            params["citylimit"] = "true"
        if types:
            params["types"] = types

        payload, err = _get("place/text", params)
        if err:
            return err

        pois = payload.get("pois") or []
        if not pois:
            return json.dumps({"status": "no_data", "message": f"未搜索到「{keywords}」相关地点。"},
                              ensure_ascii=False)

        return _ok([self._poi(p) for p in pois])

    def maps_around_search(self, location: str, keywords: str = None,
                           radius: int = 2000, types: str = None) -> str:
        """给定坐标周边搜索，用于"酒店附近有什么"、"景点周边餐厅" """
        logger.info(f"高德周边搜索: {location}, keywords={keywords}, radius={radius}")
        params = {"location": location, "radius": radius, "offset": 10, "page": 1}
        if keywords:
            params["keywords"] = keywords
        if types:
            params["types"] = types

        payload, err = _get("place/around", params)
        if err:
            return err

        pois = payload.get("pois") or []
        if not pois:
            return json.dumps({"status": "no_data",
                               "message": f"该坐标 {radius} 米内未找到相关地点。"}, ensure_ascii=False)

        return _ok([self._poi(p) for p in pois])

    @staticmethod
    def _poi(p: dict) -> dict:
        """把高德 POI 字段裁剪成 Agent 好用的结构"""
        return {
            "name": p.get("name"),
            "type": p.get("type"),
            "address": p.get("address") if isinstance(p.get("address"), str) else "",
            "location": p.get("location"),
            "distance": p.get("distance"),
            "tel": p.get("tel") if isinstance(p.get("tel"), str) else "",
        }

    # ========== 路径规划 ==========

    def maps_direction_driving(self, origin: str, destination: str) -> str:
        """驾车路线"""
        logger.info(f"高德驾车路线: {origin} -> {destination}")
        o, err = _to_location(origin)
        if err:
            return err
        d, err = _to_location(destination)
        if err:
            return err

        payload, err = _get("direction/driving",
                            {"origin": o, "destination": d, "extensions": "base"})
        if err:
            return err
        return self._format_route(payload, "driving")

    def maps_direction_transit_integrated(self, origin: str, destination: str, city: str) -> str:
        """公共交通路线（需提供城市名，高德公交接口要求）"""
        logger.info(f"高德公交路线: {origin} -> {destination}, city={city}")
        o, err = _to_location(origin)
        if err:
            return err
        d, err = _to_location(destination)
        if err:
            return err

        payload, err = _get("direction/transit/integrated",
                            {"origin": o, "destination": d, "city": city, "cityd": city})
        if err:
            return err
        return self._format_route(payload, "transit")

    def maps_direction_walking(self, origin: str, destination: str) -> str:
        """步行路线"""
        logger.info(f"高德步行路线: {origin} -> {destination}")
        o, err = _to_location(origin)
        if err:
            return err
        d, err = _to_location(destination)
        if err:
            return err

        payload, err = _get("direction/walking", {"origin": o, "destination": d})
        if err:
            return err
        return self._format_route(payload, "walking")

    @staticmethod
    def _format_route(payload: dict, mode: str) -> str:
        """
        统一整理路线结果：距离、耗时、主要路段说明

        高德返回结构较深，这里压平成 Agent 能直接读的字段
        """
        route = payload.get("route") or {}

        # 公交返回的是 transits 列表
        if mode == "transit":
            transits = route.get("transits") or []
            if not transits:
                return json.dumps({"status": "no_data", "message": "未找到公共交通方案。"},
                                  ensure_ascii=False)
            plans = []
            for t in transits[:3]:
                segments = []
                for seg in (t.get("segments") or [])[:6]:
                    walk = seg.get("walking") or {}
                    bus = seg.get("bus") or {}
                    buslines = bus.get("buslines") or []
                    if walk.get("distance"):
                        segments.append(f"步行{walk.get('distance')}米")
                    for line in buslines[:1]:
                        segments.append(f"乘坐{line.get('name')}")
                plans.append({
                    "distance": t.get("distance"),
                    "duration": t.get("duration"),
                    "cost": t.get("cost"),
                    "steps": " → ".join(segments) if segments else "详见高德规划",
                })
            return _ok({"mode": "transit", "plans": plans})

        paths = route.get("paths") or []
        if not paths:
            return json.dumps({"status": "no_data", "message": "未找到可用路线。"},
                              ensure_ascii=False)

        result = []
        for p in paths[:2]:
            steps = []
            for st in (p.get("steps") or [])[:8]:
                instruction = st.get("instruction") or ""
                # 去掉高德 HTML 标签，避免提示词里出现 <div> 之类
                instruction = instruction.replace("<div>", " ").replace("</div>", " ").strip()
                if instruction:
                    steps.append(instruction)
            result.append({
                "distance": p.get("distance"),
                "duration": p.get("duration"),
                "tolls": p.get("tolls"),
                "steps": steps,
            })
        return _ok({"mode": mode, "plans": result})

    # ========== 距离测量 ==========

    def maps_distance(self, origins: str, destination: str) -> str:
        """
        多点距离测量

        参数格式：
            origins: "lng,lat|lng,lat"，多个点用竖线分隔
            destination: "lng,lat"
        """
        logger.info(f"高德距离测量: {origins} -> {destination}")
        payload, err = _get("distance",
                            {"origins": origins, "destination": destination, "type": 1})
        if err:
            return err

        results = payload.get("results") or []
        if not results:
            return json.dumps({"status": "no_data", "message": "未计算出距离。"}, ensure_ascii=False)

        return _ok([{
            "origin_id": r.get("origin_id"),
            "distance": r.get("distance"),
            "duration": r.get("duration"),
        } for r in results])


def create_amap_mcp_server():
    """创建并启动高德地图 MCP 服务器（端口 8005）"""
    amap_mcp = FastMCP(name="AmapMapTools")
    service = AmapService()

    @amap_mcp.tool(
        name="maps_geo",
        description="将地址或地名转换为经纬度坐标。参数：address(地址，如'成都宽窄巷子'), city(城市，可选)"
    )
    def maps_geo(address: str, city: str = None) -> str:
        return service.maps_geo(address, city)

    @amap_mcp.tool(
        name="maps_regeocode",
        description="将经纬度转换为结构化地址。参数：location(坐标，格式'经度,纬度'，如'104.0658,30.6570')"
    )
    def maps_regeocode(location: str) -> str:
        return service.maps_regeocode(location)

    @amap_mcp.tool(
        name="maps_text_search",
        description=("按关键字搜索地点（景点、酒店、地铁站、餐厅等）。"
                     "参数：keywords(关键字，如'宽窄巷子'), city(城市，可选), "
                     "types(POI类型码，可选，如'110000'表示风景名胜)")
    )
    def maps_text_search(keywords: str, city: str = None, types: str = None) -> str:
        return service.maps_text_search(keywords, city, types)

    @amap_mcp.tool(
        name="maps_around_search",
        description=("搜索指定坐标周边的地点，常用于'这个酒店附近有什么景点/餐厅'。"
                     "参数：location(中心坐标'经度,纬度'), keywords(关键字，可选), "
                     "radius(搜索半径米，默认2000), types(POI类型码，可选)")
    )
    def maps_around_search(location: str, keywords: str = None,
                           radius: int = 2000, types: str = None) -> str:
        return service.maps_around_search(location, keywords, radius, types)

    @amap_mcp.tool(
        name="maps_direction_driving",
        description=("规划驾车路线，返回距离（米）、耗时（秒）和分段导航说明。"
                     "参数：origin(起点，地址或'经度,纬度'), destination(终点，地址或'经度,纬度')")
    )
    def maps_direction_driving(origin: str, destination: str) -> str:
        return service.maps_direction_driving(origin, destination)

    @amap_mcp.tool(
        name="maps_direction_transit_integrated",
        description=("规划公共交通路线，返回距离、耗时和换乘说明。"
                     "参数：origin(起点), destination(终点), city(城市名，必填，如'成都')")
    )
    def maps_direction_transit_integrated(origin: str, destination: str, city: str) -> str:
        return service.maps_direction_transit_integrated(origin, destination, city)

    @amap_mcp.tool(
        name="maps_direction_walking",
        description=("规划步行路线，返回距离与耗时，适用于相邻景点之间的通勤估算。"
                     "参数：origin(起点), destination(终点)")
    )
    def maps_direction_walking(origin: str, destination: str) -> str:
        return service.maps_direction_walking(origin, destination)

    @amap_mcp.tool(
        name="maps_distance",
        description=("测量多个起点到同一终点的直线距离与耗时（驾车口径）。"
                     "参数：origins(多个坐标用竖线分隔，如'104.06,30.65|104.08,30.66'), "
                     "destination(终点坐标'经度,纬度')")
    )
    def maps_distance(origins: str, destination: str) -> str:
        return service.maps_distance(origins, destination)

    logger.info("=== 高德地图MCP服务器信息 ===")
    logger.info(f"名称: {amap_mcp.name}, Key已配置: {bool(conf.amap_api_key)}")
    if not conf.amap_api_key:
        logger.warning("未配置 AMAP_API_KEY，地图类工具将返回 disabled 提示")

    try:
        print("高德地图 MCP 服务器已启动，请访问 http://127.0.0.1:8005/mcp")
        amap_mcp_server = create_fastapi_app(amap_mcp)
        uvicorn.run(amap_mcp_server, host="0.0.0.0", port=8005)
    except Exception as e:
        print(f"服务器启动失败: {e}")


if __name__ == '__main__':
    create_amap_mcp_server()
