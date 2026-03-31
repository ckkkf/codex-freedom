"""
动态代理与 Clash 节点池支持。
"""

import json
import logging
import random
import re
import time
from typing import Any, Dict, Iterable, Optional, Tuple
from urllib.parse import quote

logger = logging.getLogger(__name__)

_TRACE_URL = "https://cloudflare.com/cdn-cgi/trace"
_BLOCKED_REGIONS = {"CN", "HK", "MO", "TW"}


def _extract_json_field(data: Any, result_field: str) -> Optional[str]:
    current = data
    for key in result_field.split("."):
        if isinstance(current, dict):
            current = current.get(key)
        elif isinstance(current, list) and key.isdigit():
            idx = int(key)
            current = current[idx] if 0 <= idx < len(current) else None
        else:
            current = None
        if current is None:
            break
    return str(current).strip() if current is not None else None


def normalize_proxy_url(proxy_url: str) -> Optional[str]:
    value = str(proxy_url or "").strip()
    if not value:
        return None

    parts = value.split(":")
    if len(parts) == 4 and not value.startswith(("http://", "https://", "socks5://", "socks5h://")):
        host, port, username, password = parts
        value = f"http://{username}:{password}@{host}:{port}"
        logger.info("解析 host:port:user:pass 格式代理")

    if not re.match(r"^(http|https|socks5|socks5h)://", value):
        value = "http://" + value
    return value


def fetch_dynamic_proxy(
    api_url: str,
    api_key: str = "",
    api_key_header: str = "X-API-Key",
    result_field: str = "",
) -> Optional[str]:
    """
    从外部 API 获取代理 URL。
    """
    try:
        import requests as std_requests

        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        if api_key:
            headers[api_key_header] = api_key

        response = std_requests.get(api_url, headers=headers, timeout=30, verify=True)
        if response.status_code != 200:
            logger.warning("动态代理 API 返回错误状态码: %s", response.status_code)
            return None

        text = response.text.strip()
        proxy_url: Optional[str] = None
        if result_field or text.startswith("{") or text.startswith("["):
            try:
                data = json.loads(text)
                if result_field:
                    proxy_url = _extract_json_field(data, result_field)
                elif isinstance(data, dict):
                    for key in ("proxy", "url", "proxy_url", "data", "ip"):
                        value = data.get(key)
                        if value:
                            proxy_url = str(value).strip()
                            break
            except (ValueError, TypeError):
                proxy_url = None

        proxy_url = normalize_proxy_url(proxy_url or text)
        if not proxy_url:
            logger.warning("动态代理 API 返回空代理 URL")
            return None

        logger.info("动态代理获取成功: %s", f"{proxy_url[:40]}..." if len(proxy_url) > 40 else proxy_url)
        return proxy_url
    except Exception as exc:
        logger.error("获取动态代理失败: %s", exc)
        return None


def _extract_trace_location(trace_text: str) -> Optional[str]:
    match = re.search(r"(?m)^loc=([A-Z]{2})$", str(trace_text or ""))
    return match.group(1) if match else None


def test_proxy_liveness(proxy_url: Optional[str], timeout: int = 10) -> Tuple[bool, Optional[str], str]:
    """
    测试代理连通性并校验出口地区。
    """
    proxy = normalize_proxy_url(proxy_url or "")
    if not proxy:
        return False, None, "缺少代理 URL"

    try:
        import requests as std_requests

        proxies = {"http": proxy, "https": proxy}
        response = std_requests.get(_TRACE_URL, proxies=proxies, timeout=timeout, verify=True)
        if response.status_code != 200:
            return False, None, f"HTTP {response.status_code}"

        location = _extract_trace_location(response.text)
        if location in _BLOCKED_REGIONS:
            return False, location, f"出口地区受限: {location}"
        return True, location, f"出口地区正常: {location or 'UNKNOWN'}"
    except Exception as exc:
        return False, None, str(exc)


def clean_for_log(text: str) -> str:
    emoji_pattern = re.compile(
        r"[\U0001F1E6-\U0001F1FF]|[\U0001F300-\U0001F6FF]|[\U0001F900-\U0001F9FF]|[\U00002600-\U000027BF]|[\uFE0F]"
    )
    return emoji_pattern.sub("", str(text or "")).strip()


def _match_clash_group_name(proxies_data: Dict[str, Any], keyword: str) -> Optional[str]:
    for key, value in (proxies_data or {}).items():
        if keyword in key and isinstance(value, dict) and "all" in value:
            return key
    return None


def _filter_clash_nodes(nodes: Iterable[str], blacklist: Iterable[str]) -> list[str]:
    keywords = [str(item or "").strip().upper() for item in blacklist if str(item or "").strip()]
    if not keywords:
        return [str(node) for node in nodes]
    result = []
    for node in nodes:
        upper_name = str(node or "").upper()
        if any(keyword in upper_name for keyword in keywords):
            continue
        result.append(str(node))
    return result


def _resolve_clash_runtime_proxy(settings) -> Optional[str]:
    return normalize_proxy_url(settings.proxy_clash_test_proxy_url or settings.proxy_url or "")


def switch_clash_proxy_node(
    *,
    api_url: str,
    group_name_keyword: str,
    runtime_proxy_url: Optional[str],
    secret: str = "",
    blacklist: Optional[Iterable[str]] = None,
    max_retries: int = 10,
) -> Tuple[bool, str]:
    """
    按 codex_register 的思路切换 Clash 节点并验证出口地区。
    """
    try:
        import requests as std_requests

        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
        response = std_requests.get(f"{api_url.rstrip('/')}/proxies", headers=headers, timeout=5)
        if response.status_code != 200:
            return False, f"无法连接 Clash API: HTTP {response.status_code}"

        proxies_data = (response.json() or {}).get("proxies") or {}
        actual_group_name = _match_clash_group_name(proxies_data, group_name_keyword)
        if not actual_group_name:
            return False, f"未找到策略组关键字: {group_name_keyword}"

        all_nodes = (proxies_data.get(actual_group_name) or {}).get("all") or []
        valid_nodes = _filter_clash_nodes(all_nodes, blacklist or [])
        if not valid_nodes:
            return False, "黑名单过滤后没有可用节点"

        encoded_group = quote(actual_group_name, safe="")
        for attempt in range(1, max_retries + 1):
            selected_node = random.choice(valid_nodes)
            logger.info("Clash 节点切换尝试 %s/%s: [%s]", attempt, max_retries, clean_for_log(selected_node))
            switch_response = std_requests.put(
                f"{api_url.rstrip('/')}/proxies/{encoded_group}",
                headers=headers,
                json={"name": selected_node},
                timeout=5,
            )
            if switch_response.status_code != 204:
                logger.warning("Clash 切换指令下发失败: HTTP %s", switch_response.status_code)
                continue

            time.sleep(1.5)
            ok, location, message = test_proxy_liveness(runtime_proxy_url)
            if ok:
                logger.info("Clash 节点切换成功: [%s] %s", clean_for_log(selected_node), message)
                return True, f"{selected_node} ({location or 'UNKNOWN'})"
            logger.warning("Clash 节点校验失败: [%s] %s", clean_for_log(selected_node), message)

        return False, "连续切换节点后仍未获得可用出口"
    except Exception as exc:
        return False, str(exc)


def get_proxy_url_for_task() -> Optional[str]:
    """
    为任务获取代理 URL。
    优先顺序：
    1. Clash 节点池（若启用）
    2. 动态代理 API
    3. 静态代理配置
    """
    from ..config.settings import get_settings

    settings = get_settings()

    if settings.proxy_clash_enabled:
        runtime_proxy = _resolve_clash_runtime_proxy(settings)
        secret = settings.proxy_clash_secret.get_secret_value() if settings.proxy_clash_secret else ""
        ok, message = switch_clash_proxy_node(
            api_url=settings.proxy_clash_api_url,
            group_name_keyword=settings.proxy_clash_group_name,
            runtime_proxy_url=runtime_proxy,
            secret=secret,
            blacklist=settings.proxy_clash_blacklist,
        )
        if ok and runtime_proxy:
            return runtime_proxy
        logger.warning("Clash 节点池切换失败，回退到后续代理策略: %s", message)
        if runtime_proxy:
            return runtime_proxy

    if settings.proxy_dynamic_enabled and settings.proxy_dynamic_api_url:
        api_key = settings.proxy_dynamic_api_key.get_secret_value() if settings.proxy_dynamic_api_key else ""
        proxy_url = fetch_dynamic_proxy(
            api_url=settings.proxy_dynamic_api_url,
            api_key=api_key,
            api_key_header=settings.proxy_dynamic_api_key_header,
            result_field=settings.proxy_dynamic_result_field,
        )
        if proxy_url:
            return proxy_url
        logger.warning("动态代理获取失败，回退到静态代理")

    return normalize_proxy_url(settings.proxy_url or "")
