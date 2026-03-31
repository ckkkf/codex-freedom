"""
Codex2API 账号上传功能
逐个添加方式：
  - 有 refresh_token：POST /api/admin/accounts
  - 仅有 access_token：POST /api/admin/accounts/at
"""

import logging
from typing import List, Tuple

from curl_cffi import requests as cffi_requests

from ...database.session import get_db
from ...database.models import Account

logger = logging.getLogger(__name__)


def test_codex2api_connection(api_url: str, api_key: str) -> Tuple[bool, str]:
    """
    测试 Codex2API 连接

    Returns:
        (成功标志, 消息)
    """
    if not api_url:
        return False, "API URL 不能为空"
    if not api_key:
        return False, "API Key 不能为空"

    url = api_url.rstrip("/") + "/api/admin/health"
    headers = {"X-Admin-Key": api_key}

    try:
        response = cffi_requests.get(
            url,
            headers=headers,
            proxies=None,
            timeout=10,
            impersonate="chrome110",
        )

        if response.status_code in (200, 201, 204):
            return True, "Codex2API 连接测试成功"
        if response.status_code == 401:
            return False, "连接成功，但 API Key 无效"
        if response.status_code == 403:
            return False, "连接成功，但权限不足"

        return False, f"服务器返回异常状态码: {response.status_code}"

    except cffi_requests.exceptions.ConnectionError as e:
        return False, f"无法连接到服务器: {str(e)}"
    except cffi_requests.exceptions.Timeout:
        return False, "连接超时，请检查网络配置"
    except Exception as e:
        return False, f"连接测试失败: {str(e)}"


def _upload_single_account(account: Account, api_url: str, api_key: str) -> Tuple[bool, str]:
    """
    上传单个账号到 Codex2API

    优先使用 refresh_token，若无则使用 access_token（AT 模式）
    """
    base_url = api_url.rstrip("/")
    headers = {
        "Content-Type": "application/json",
        "X-Admin-Key": api_key,
    }

    if account.refresh_token:
        url = base_url + "/api/admin/accounts"
        payload = {
            "name": account.email,
            "refresh_token": account.refresh_token,
        }
    elif account.access_token:
        url = base_url + "/api/admin/accounts/at"
        payload = {
            "name": account.email,
            "access_token": account.access_token,
        }
    else:
        return False, "账号缺少 refresh_token 和 access_token"

    try:
        response = cffi_requests.post(
            url,
            json=payload,
            headers=headers,
            proxies=None,
            timeout=30,
            impersonate="chrome110",
        )

        if response.status_code in (200, 201):
            return True, "上传成功"

        error_msg = f"上传失败: HTTP {response.status_code}"
        try:
            detail = response.json()
            if isinstance(detail, dict):
                error_msg = detail.get("error", error_msg)
        except Exception:
            error_msg = f"{error_msg} - {response.text[:200]}"
        return False, error_msg

    except Exception as e:
        logger.error(f"Codex2API 上传账号 {account.email} 异常: {e}")
        return False, f"上传异常: {str(e)}"


def batch_upload_to_codex2api(
    account_ids: List[int],
    api_url: str,
    api_key: str,
) -> dict:
    """
    批量上传指定 ID 的账号到 Codex2API 平台

    Returns:
        包含成功/失败/跳过统计和详情的字典
    """
    results = {
        "success_count": 0,
        "failed_count": 0,
        "skipped_count": 0,
        "details": []
    }

    with get_db() as db:
        for account_id in account_ids:
            acc = db.query(Account).filter(Account.id == account_id).first()
            if not acc:
                results["failed_count"] += 1
                results["details"].append({"id": account_id, "email": None, "success": False, "error": "账号不存在"})
                continue

            if not acc.refresh_token and not acc.access_token:
                results["skipped_count"] += 1
                results["details"].append({"id": account_id, "email": acc.email, "success": False, "error": "缺少 refresh_token 和 access_token"})
                continue

            success, message = _upload_single_account(acc, api_url, api_key)
            if success:
                results["success_count"] += 1
                results["details"].append({"id": acc.id, "email": acc.email, "success": True, "message": message})
            else:
                results["failed_count"] += 1
                results["details"].append({"id": acc.id, "email": acc.email, "success": False, "error": message})

    return results
