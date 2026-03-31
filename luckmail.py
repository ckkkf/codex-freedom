"""
LuckMail SDK 本地实现（购买邮箱模式）
基于 LuckMail OpenAPI 的轻量级客户端，通过购买邮箱获取 token，再用 token 接收验证码。
"""

import re
import time
import requests


class _PurchaseResult:
    """购买邮箱返回结果"""
    def __init__(self, data: dict):
        self.id = data.get("id", "")
        self.email_address = data.get("email_address", "")
        self.token = data.get("token", "")
        self.project_name = data.get("project_name", "")
        self.price = data.get("price", "")


class _CodeResult:
    """验证码查询结果"""
    def __init__(self, data: dict):
        self.has_new_mail = data.get("has_new_mail", False)
        self.verification_code = data.get("verification_code")
        self.email_address = data.get("email_address", "")
        self.mail = data.get("mail", {})


class _UserNamespace:
    """模拟 luckmail_client.user 命名空间"""

    def __init__(self, client: "LuckMailClient"):
        self._client = client

    def purchase_email(
        self,
        project_code: str,
        email_type: str = "ms_graph",
        domain: str = "",
        quantity: int = 1,
    ) -> list:
        """
        购买邮箱

        Returns:
            _PurchaseResult 列表
        """
        payload = {
            "project_code": project_code,
            "email_type": email_type,
            "quantity": quantity,
        }
        if domain:
            payload["domain"] = domain
        resp = self._client._post("/email/purchase", payload)
        purchases = resp.get("data", {}).get("purchases", [])
        return [_PurchaseResult(p) for p in purchases]

    def get_code_by_token(self, token: str) -> _CodeResult:
        """通过 token 获取最新验证码"""
        resp = self._client._get(f"/email/token/{token}/code")
        return _CodeResult(resp.get("data", {}))

    def get_mails_by_token(self, token: str) -> list:
        """通过 token 获取邮件列表"""
        resp = self._client._get(f"/email/token/{token}/mails")
        return resp.get("data", {}).get("mails", [])

    def get_mail_detail(self, token: str, message_id: str) -> dict:
        """通过 token 获取邮件详情"""
        resp = self._client._get(f"/email/token/{token}/mails/{message_id}")
        return resp.get("data", {})

    def check_alive(self, token: str) -> bool:
        """检查已购邮箱是否可用"""
        resp = self._client._get(f"/email/token/{token}/alive")
        return resp.get("data", {}).get("alive", False)

    def get_purchases(self, page: int = 1, page_size: int = 20, **kwargs) -> dict:
        """获取已购邮箱列表"""
        params = {"page": page, "page_size": page_size, **kwargs}
        resp = self._client._get("/email/purchases", params=params)
        return resp.get("data", {})

    def wait_for_code(
        self,
        token: str,
        timeout: int = 120,
        interval: float = 3.0,
        used_codes: set = None,
        on_poll=None,
    ) -> _CodeResult:
        """
        通过 token 轮询等待验证码。

        优先使用 /code 接口直接获取，如果没有新验证码则遍历 /mails 接口提取。

        Args:
            token: 已购邮箱的 token
            timeout: 超时时间（秒）
            interval: 轮询间隔（秒）
            used_codes: 已使用过的验证码集合，用于过滤旧验证码
            on_poll: 每次轮询的回调函数

        Returns:
            _CodeResult 对象
        """
        used = set(used_codes or [])
        start = time.time()

        while time.time() - start < timeout:
            # 方法1: 通过 /code 接口直接获取
            try:
                result = self.get_code_by_token(token)
                if on_poll:
                    on_poll(result)

                if result.has_new_mail and result.verification_code:
                    code = result.verification_code.replace("-", "").strip()
                    if code not in used:
                        result.verification_code = code
                        return result
            except Exception as e:
                print(f"[!] 查询验证码失败: {e}")

            # 方法2: 通过 /mails 接口遍历邮件
            try:
                mails = self.get_mails_by_token(token)
                if mails:
                    mails.sort(key=lambda m: m.get("received_at", ""), reverse=True)
                    for mail in mails:
                        body = mail.get("body", "") or mail.get("body_text", "")
                        if body:
                            match = re.search(r"(?<!\d)(\d{6})(?!\d)", body)
                            if match:
                                code = match.group(1)
                                if code not in used:
                                    return _CodeResult({
                                        "has_new_mail": True,
                                        "verification_code": code,
                                        "mail": mail,
                                    })
            except Exception as e:
                print(f"[!] 获取邮件列表失败: {e}")

            time.sleep(interval)

        return _CodeResult({"has_new_mail": False, "verification_code": None})


class LuckMailClient:
    """LuckMail API 客户端（购买邮箱模式）"""

    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._session = requests.Session()
        self._session.headers.update({
            "X-API-Key": api_key,
            "Content-Type": "application/json",
        })
        self.user = _UserNamespace(self)

    def _url(self, path: str) -> str:
        return f"{self.base_url}/api/v1/openapi{path}"

    def _post(self, path: str, payload: dict) -> dict:
        resp = self._session.post(self._url(path), json=payload, timeout=15)
        data = resp.json()
        if data.get("code") not in (0, 200):
            raise Exception(f"LuckMail API 错误: {data.get('message', resp.text[:200])}")
        return data

    def _get(self, path: str, params: dict = None) -> dict:
        resp = self._session.get(self._url(path), params=params, timeout=15)
        data = resp.json()
        if data.get("code") not in (0, 200):
            raise Exception(f"LuckMail API 错误: {data.get('message', resp.text[:200])}")
        return data
