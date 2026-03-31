"""NewAPI account upload helpers."""

import json
import logging
from typing import Any, Dict, List, Tuple

from curl_cffi import requests as cffi_requests

from ...database.models import Account
from ...database.session import get_db

logger = logging.getLogger(__name__)

DEFAULT_MODEL_MAPPING: Dict[str, str] = {
    "gpt-5.1": "gpt-5.1",
    "gpt-5.1-codex": "gpt-5.1-codex",
    "gpt-5.1-codex-max": "gpt-5.1-codex-max",
    "gpt-5.1-codex-mini": "gpt-5.1-codex-mini",
    "gpt-5.2": "gpt-5.2",
    "gpt-5.2-codex": "gpt-5.2-codex",
    "gpt-5.3": "gpt-5.3",
    "gpt-5.3-codex": "gpt-5.3-codex",
    "gpt-5.4": "gpt-5.4",
}

DEFAULT_NEWAPI_MODELS = ",".join(DEFAULT_MODEL_MAPPING.keys())


def _default_config() -> Dict[str, Any]:
    return {
        "new_api_user": "1",
        "request_proxy": "",
        "channel_proxy": "",
        "channel_type": 57,
        "channel_group": "default",
        "channel_groups": ["default"],
        "channel_mode": "single",
        "channel_name_prefix": "",
        "channel_priority": 0,
        "channel_weight": 0,
        "channel_auto_ban": 1,
        "channel_multi_key_mode": "random",
        "channel_models": DEFAULT_NEWAPI_MODELS,
    }


def _normalize_config(config: Dict[str, Any] | None) -> Dict[str, Any]:
    normalized = _default_config()
    if isinstance(config, dict):
        normalized.update({k: v for k, v in config.items() if v is not None})
    groups = normalized.get("channel_groups")
    if isinstance(groups, str):
        normalized["channel_groups"] = [s.strip() for s in groups.split(",") if s.strip()]
    if not normalized.get("channel_groups"):
        fallback = str(normalized.get("channel_group") or "default").strip() or "default"
        normalized["channel_groups"] = [fallback]
    normalized["channel_group"] = str(normalized.get("channel_group") or normalized["channel_groups"][0] or "default")
    normalized["new_api_user"] = str(normalized.get("new_api_user") or "1")
    normalized["request_proxy"] = str(normalized.get("request_proxy") or "").strip()
    normalized["channel_proxy"] = str(normalized.get("channel_proxy") or "").strip()
    normalized["channel_type"] = int(normalized.get("channel_type") or 57)
    normalized["channel_priority"] = int(normalized.get("channel_priority") or 0)
    normalized["channel_weight"] = int(normalized.get("channel_weight") or 0)
    normalized["channel_auto_ban"] = int(normalized.get("channel_auto_ban") or 1)
    normalized["channel_mode"] = str(normalized.get("channel_mode") or "single")
    normalized["channel_multi_key_mode"] = str(normalized.get("channel_multi_key_mode") or "random")
    normalized["channel_name_prefix"] = str(normalized.get("channel_name_prefix") or "")
    normalized["channel_models"] = str(normalized.get("channel_models") or DEFAULT_NEWAPI_MODELS)
    return normalized


def _request_error_message(response, default_message: str) -> str:
    try:
        detail = response.json()
        if isinstance(detail, dict):
            return detail.get("message") or detail.get("error") or default_message
    except Exception:
        pass
    text = (response.text or "").strip()
    return f"{default_message} - {text[:200]}" if text else default_message


def _build_newapi_headers(api_url: str, api_key: str, config: Dict[str, Any]) -> dict:
    normalized = api_url.rstrip("/")
    return {
        "accept": "application/json, text/plain, */*",
        "content-type": "application/json",
        "x-api-key": api_key,
        "authorization": f"Bearer {api_key}",
        "new-api-user": str(config["new_api_user"]),
        "origin": normalized,
        "referer": f"{normalized}/",
        "user-agent": "Mozilla/5.0",
    }


def _build_newapi_channel_payload(account: Account, config: Dict[str, Any]) -> dict:
    groups = config["channel_groups"]
    group = config["channel_group"]
    channel_name_prefix = config["channel_name_prefix"]
    return {
        "mode": config["channel_mode"],
        "channel": {
            "type": config["channel_type"],
            "max_input_tokens": 0,
            "other": "",
            "param_override": "",
            "models": config["channel_models"],
            "auto_ban": config["channel_auto_ban"],
            "groups": groups,
            "priority": config["channel_priority"],
            "weight": config["channel_weight"],
            "multi_key_mode": config["channel_multi_key_mode"],
            "settings": json.dumps({
                "upstream_model_update_check_enabled": False,
                "upstream_model_update_auto_sync_enabled": False,
                "upstream_model_update_ignored_models": [],
                "upstream_model_update_last_detected_models": [],
                "upstream_model_update_last_check_time": 0,
            }, ensure_ascii=False, separators=(",", ":")),
            "name": f"{channel_name_prefix}{account.email}" if channel_name_prefix else account.email,
            "base_url": "",
            "test_model": "",
            "model_mapping": "",
            "tag": "",
            "status_code_mapping": "",
            "key": json.dumps({
                "access_token": account.access_token,
                "account_id": account.account_id or "",
            }, ensure_ascii=False, separators=(",", ":")),
            "setting": json.dumps({
                "force_format": False,
                "thinking_to_content": False,
                "proxy": config["channel_proxy"],
                "pass_through_body_enabled": False,
                "system_prompt": "",
                "system_prompt_override": False,
            }, ensure_ascii=False, separators=(",", ":")),
            "group": group,
        },
    }


def upload_to_newapi(
    accounts: List[Account],
    api_url: str,
    api_key: str,
    config: Dict[str, Any] | None = None,
) -> Tuple[bool, str]:
    if not accounts:
        return False, "无可上传的账号"
    if not api_url:
        return False, "API URL 未配置"
    if not api_key:
        return False, "API Key 未配置"

    normalized_config = _normalize_config(config)
    url = api_url.rstrip("/") + "/api/channel/"
    headers = _build_newapi_headers(api_url, api_key, normalized_config)
    proxies = None
    if normalized_config["request_proxy"]:
        proxies = {
            "http": normalized_config["request_proxy"],
            "https": normalized_config["request_proxy"],
        }
    success_count = 0
    errors: List[str] = []

    for acc in accounts:
        if not acc.access_token:
            continue
        try:
            response = cffi_requests.post(
                url,
                json=_build_newapi_channel_payload(acc, normalized_config),
                headers=headers,
                proxies=proxies,
                timeout=30,
                impersonate="chrome110",
                verify=False,
            )
        except Exception as exc:
            logger.error("NewAPI upload exception for %s: %s", acc.email, exc)
            errors.append(f"{acc.email}: {exc}")
            continue

        if response.status_code in (200, 201):
            success_count += 1
            continue

        default_message = f"{acc.email}: HTTP {response.status_code}"
        if response.status_code == 404:
            default_message = (
                f"{acc.email}: HTTP 404，当前 NewAPI 地址不存在 /api/channel/，"
                "这通常表示服务端不是参考脚本对应的 NewAPI 面板或 base URL 配错了"
            )
        errors.append(_request_error_message(response, default_message))

    if success_count and not errors:
        return True, f"成功上传 {success_count} 个账号"
    if success_count:
        return False, f"部分成功: 成功 {success_count} 个, 失败 {len(errors)} 个; {errors[0]}"
    return False, errors[0] if errors else "所有账号均缺少 access_token，无法上传"


def batch_upload_to_newapi(
    account_ids: List[int],
    api_url: str,
    api_key: str,
    config: Dict[str, Any] | None = None,
) -> dict:
    results = {
        "success_count": 0,
        "failed_count": 0,
        "skipped_count": 0,
        "details": [],
    }

    with get_db() as db:
        accounts = []
        for account_id in account_ids:
            acc = db.query(Account).filter(Account.id == account_id).first()
            if not acc:
                results["failed_count"] += 1
                results["details"].append({"id": account_id, "email": None, "success": False, "error": "账号不存在"})
                continue
            if not acc.access_token:
                results["skipped_count"] += 1
                results["details"].append({"id": account_id, "email": acc.email, "success": False, "error": "缺少 access_token"})
                continue
            accounts.append(acc)

        if not accounts:
            return results

        success, message = upload_to_newapi(accounts, api_url, api_key, config)

        if success:
            for acc in accounts:
                results["success_count"] += 1
                results["details"].append({"id": acc.id, "email": acc.email, "success": True, "message": message})
        else:
            for acc in accounts:
                results["failed_count"] += 1
                results["details"].append({"id": acc.id, "email": acc.email, "success": False, "error": message})

    return results


def test_newapi_connection(
    api_url: str,
    api_key: str,
    config: Dict[str, Any] | None = None,
) -> Tuple[bool, str]:
    if not api_url:
        return False, "API URL 不能为空"
    if not api_key:
        return False, "API Key 不能为空"

    normalized_config = _normalize_config(config)
    url = api_url.rstrip("/") + "/api/channel/"
    headers = _build_newapi_headers(api_url, api_key, normalized_config)
    proxies = None
    if normalized_config["request_proxy"]:
        proxies = {
            "http": normalized_config["request_proxy"],
            "https": normalized_config["request_proxy"],
        }

    try:
        response = cffi_requests.get(
            url,
            headers=headers,
            proxies=proxies,
            timeout=10,
            impersonate="chrome110",
            verify=False,
        )
    except cffi_requests.exceptions.ConnectionError as exc:
        return False, f"无法连接到服务器: {exc}"
    except cffi_requests.exceptions.Timeout:
        return False, "连接超时，请检查网络配置"
    except Exception as exc:
        return False, f"连接测试失败: {exc}"

    if response.status_code in (200, 201, 204, 405):
        return True, "连接测试成功"
    if response.status_code == 401:
        return False, "连接成功，但 API Key 无效"
    if response.status_code == 403:
        return False, "连接成功，但权限不足"
    if response.status_code == 404:
        return False, "服务器返回异常状态码: 404，当前地址下不存在 /api/channel/"
    return False, f"服务器返回异常状态码: {response.status_code}"
