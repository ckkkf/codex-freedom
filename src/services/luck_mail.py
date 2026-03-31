"""
LuckMail 邮箱服务实现
基于 LuckMail 平台 REST API 的购买邮箱服务，通过已购邮箱 token 接收验证码
"""

import re
import time
import logging
import requests
from typing import Optional, Dict, Any, List
from datetime import datetime

from .base import BaseEmailService, EmailServiceError, EmailServiceType
from ..config.constants import OTP_CODE_PATTERN

logger = logging.getLogger(__name__)


class LuckMailService(BaseEmailService):
    """
    LuckMail 邮箱服务（购买邮箱模式）

    通过 LuckMail 平台 REST API 购买邮箱，并使用购买后获得的 token 从邮箱收件箱获取验证码。
    配置项:
        - base_url: LuckMail 平台地址 (必需)
        - api_key: API Key (必需)
        - project_code: 接码项目编码 (必需)
        - email_type: 邮箱类型 (可选，默认 ms_imap)
        - domain: 指定域名 (可选)
    """

    def __init__(self, config: Dict[str, Any] = None, name: str = None):
        super().__init__(EmailServiceType.LUCK_MAIL, name)

        required_keys = ["base_url", "api_key", "project_code"]
        missing_keys = [key for key in required_keys if not (config or {}).get(key)]
        if missing_keys:
            raise ValueError(f"缺少必需配置: {missing_keys}")

        default_config = {
            "email_type": "ms_imap",
            "domain": "",
            "timeout": 120,
            "poll_interval": 3.0,
        }
        self.config = {**default_config, **(config or {})}
        self.config["base_url"] = self.config["base_url"].rstrip("/")

        # 创建 HTTP session，使用 X-API-Key 认证
        self.session = requests.Session()
        self.session.headers.update({
            "X-API-Key": self.config["api_key"],
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

        # 缓存已购邮箱信息: email -> {email, token, id, created_at, ...}
        self._purchased_emails: Dict[str, Dict[str, Any]] = {}
        # 已消费的验证码集合，用于过滤旧验证码
        self._used_codes: Dict[str, set] = {}  # email -> set of used codes
        # 记录每封邮件的 received_at，用于按时间过滤
        self._last_check_time: Dict[str, str] = {}  # email -> last received_at

    def _api_url(self, path: str) -> str:
        """构造 API 完整 URL"""
        return f"{self.config['base_url']}/api/v1/openapi{path}"

    def _request(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        """
        发送 API 请求

        Returns:
            响应 JSON (包含 code, message, data 等字段)

        Raises:
            EmailServiceError: 请求失败
        """
        url = self._api_url(path)
        kwargs.setdefault("timeout", 15)

        try:
            resp = self.session.request(method, url, **kwargs)
            data = resp.json()

            if resp.status_code == 401 or data.get("code") == 1002:
                raise EmailServiceError(
                    f"LuckMail 认证失败: {data.get('message', 'Token无效或已过期')}"
                )

            if resp.status_code >= 400:
                raise EmailServiceError(
                    f"LuckMail API 错误 ({resp.status_code}): {data.get('message', resp.text[:200])}"
                )

            return data

        except requests.RequestException as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckMail 请求失败: {e}")
        except EmailServiceError:
            raise
        except Exception as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckMail 请求异常: {e}")

    def create_email(self, config: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        通过 LuckMail API 购买邮箱

        Returns:
            包含邮箱信息的字典:
            - email: 邮箱地址
            - service_id: 购买记录 ID
            - token: 邮箱访问 token（用于后续收件）
        """
        try:
            payload = {
                "project_code": self.config["project_code"],
                "email_type": self.config["email_type"],
                "quantity": 1,
            }
            if self.config.get("domain"):
                payload["domain"] = self.config["domain"]

            result = self._request("POST", "/email/purchase", json=payload)

            if result.get("code") not in (0, 200):
                raise EmailServiceError(
                    f"LuckMail 购买邮箱失败: {result.get('message', '未知错误')}"
                )

            purchases = result.get("data", {}).get("purchases", [])
            if not purchases:
                raise EmailServiceError(
                    f"LuckMail 购买邮箱返回数据为空: {result}"
                )

            # 取第一个购买的邮箱
            purchase = purchases[0]
            email = purchase.get("email_address", "")
            token = purchase.get("token", "")
            purchase_id = purchase.get("id", "")

            if not email or not token:
                raise EmailServiceError(
                    f"LuckMail 购买邮箱返回数据不完整: {purchase}"
                )

            email_info = {
                "email": email,
                "service_id": str(purchase_id),
                "id": str(purchase_id),
                "token": token,
                "created_at": time.time(),
            }

            self._purchased_emails[email] = email_info
            self.update_status(True)
            logger.info(f"LuckMail 购买邮箱成功: {email} (token: {token[:16]}...)")
            return email_info

        except EmailServiceError:
            raise
        except Exception as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckMail 购买邮箱失败: {e}")

    def _get_token_for_email(self, email: str, email_id: str = None) -> Optional[str]:
        """
        获取邮箱对应的访问 token

        Args:
            email: 邮箱地址
            email_id: 服务 ID（备选查找）

        Returns:
            token 字符串，未找到返回 None
        """
        # 优先从缓存查找
        info = self._purchased_emails.get(email)
        if info and info.get("token"):
            return info["token"]

        # 通过 email_id 查找
        if email_id:
            for e, info in self._purchased_emails.items():
                if info.get("id") == email_id or info.get("service_id") == email_id:
                    return info.get("token")

        return None

    def _create_specified_order(self, email: str) -> Optional[str]:
        """
        购买邮箱模式下的兼容方法（保持接口兼容，不再创建新订单）。
        购买模式下 token 可重复使用，无需创建新订单。

        Returns:
            已有 token，如果邮箱没有对应 token 返回 None
        """
        token = self._get_token_for_email(email)
        if token:
            logger.info(f"LuckMail 购买模式：邮箱 {email} 已有 token，无需创建新订单")
            return token
        logger.warning(f"LuckMail 购买模式：邮箱 {email} 未找到对应 token")
        return None

    def get_verification_code(
        self,
        email: str,
        email_id: str = None,
        timeout: int = 120,
        pattern: str = OTP_CODE_PATTERN,
        otp_sent_at: Optional[float] = None,
    ) -> Optional[str]:
        """
        通过已购邮箱 token 轮询获取验证码。

        优先使用 /email/token/{token}/code 接口直接获取最新验证码，
        如果该接口没有返回验证码，则使用 /email/token/{token}/mails 接口
        遍历邮件列表，从邮件内容中提取验证码。

        Args:
            email: 邮箱地址
            email_id: 购买记录 ID
            timeout: 超时时间（秒）
            pattern: 验证码正则表达式
            otp_sent_at: OTP 发送时间戳，用于过滤旧邮件

        Returns:
            验证码字符串，超时返回 None
        """
        token = self._get_token_for_email(email, email_id)
        if not token:
            logger.error(f"LuckMail 未找到邮箱 {email} 对应的 token")
            return None

        used_codes = self._used_codes.setdefault(email, set())
        poll_interval = self.config.get("poll_interval", 3.0)
        effective_timeout = timeout or self.config.get("timeout", 120)
        start_time = time.time()

        # 记录轮询开始前的时间戳，用于过滤旧邮件
        poll_start_at = otp_sent_at or time.time()

        while time.time() - start_time < effective_timeout:
            try:
                # 方法1: 通过 /code 接口直接获取最新验证码
                code = self._try_get_code_direct(token, email, used_codes, pattern)
                if code:
                    return code

                # 方法2: 通过 /mails 接口遍历邮件列表提取验证码
                code = self._try_get_code_from_mails(
                    token, email, used_codes, pattern, poll_start_at
                )
                if code:
                    return code

            except EmailServiceError as e:
                logger.warning(f"LuckMail 轮询出错: {e}")
            except Exception as e:
                logger.warning(f"LuckMail 轮询异常: {e}")

            time.sleep(poll_interval)

        logger.warning(f"LuckMail 等待验证码超时: {email}")
        return None

    def _try_get_code_direct(
        self,
        token: str,
        email: str,
        used_codes: set,
        pattern: str,
    ) -> Optional[str]:
        """
        通过 /email/token/{token}/code 接口直接获取最新验证码

        Returns:
            新验证码字符串，无新码返回 None
        """
        result = self._request("GET", f"/email/token/{token}/code", timeout=10)
        data = result.get("data", {})

        if not data.get("has_new_mail"):
            return None

        code_value = data.get("verification_code")
        if not code_value:
            return None

        code = self._extract_code(str(code_value), pattern)
        if not code:
            return None

        # 检查是否是已消费过的旧验证码
        if code in used_codes:
            logger.debug(f"LuckMail /code 返回旧验证码 {code}，跳过")
            return None

        # 新验证码
        used_codes.add(code)
        self.update_status(True)
        logger.info(f"LuckMail 收到验证码 (code接口): {code_value} -> {code}")
        return code

    def _try_get_code_from_mails(
        self,
        token: str,
        email: str,
        used_codes: set,
        pattern: str,
        poll_start_at: float,
    ) -> Optional[str]:
        """
        通过 /email/token/{token}/mails 接口遍历邮件列表提取验证码

        Returns:
            新验证码字符串，无新码返回 None
        """
        result = self._request("GET", f"/email/token/{token}/mails", timeout=10)
        data = result.get("data", {})
        mails = data.get("mails", [])

        if not mails:
            return None

        # 按 received_at 倒序排列，优先检查最新邮件
        mails.sort(key=lambda m: m.get("received_at", ""), reverse=True)

        for mail in mails:
            received_at = mail.get("received_at", "")

            # 按时间过滤旧邮件
            if received_at and poll_start_at:
                try:
                    mail_time = datetime.strptime(received_at, "%Y-%m-%d %H:%M:%S").timestamp()
                    # 允许 30 秒的时间偏差
                    if mail_time < poll_start_at - 30:
                        continue
                except (ValueError, TypeError):
                    pass

            # 尝试从邮件正文提取验证码
            body = mail.get("body", "") or mail.get("body_text", "")
            if body:
                code = self._extract_code(body, pattern)
                if code and code not in used_codes:
                    used_codes.add(code)
                    self.update_status(True)
                    logger.info(
                        f"LuckMail 收到验证码 (mails接口): {code} "
                        f"(from: {mail.get('from', 'unknown')}, subject: {mail.get('subject', '')})"
                    )
                    return code

        return None

    @staticmethod
    def _extract_code(raw_code: str, pattern: str) -> Optional[str]:
        """从原始验证码值中提取纯验证码。"""
        # 先尝试直接用 pattern 匹配原始文本
        match = re.search(pattern, raw_code)
        if match:
            return match.group(1)
        # 退回到纯数字提取
        digits_only = re.sub(r"[^0-9]", "", raw_code)
        match = re.search(pattern, digits_only)
        if match:
            return match.group(1)
        clean_code = re.sub(r"[^a-zA-Z0-9]", "", raw_code)
        return clean_code if len(clean_code) == 6 else None

    def check_email_alive(self, email: str) -> bool:
        """
        检查已购邮箱是否可用

        Args:
            email: 邮箱地址

        Returns:
            邮箱是否可用
        """
        token = self._get_token_for_email(email)
        if not token:
            return False
        try:
            result = self._request("GET", f"/email/token/{token}/alive", timeout=10)
            data = result.get("data", {})
            alive = data.get("alive", False)
            if alive:
                logger.info(f"LuckMail 邮箱可用: {email}")
            else:
                logger.warning(f"LuckMail 邮箱不可用: {email} - {data.get('message', '')}")
            return alive
        except Exception as e:
            logger.warning(f"LuckMail 检查邮箱可用性失败: {e}")
            return False

    def list_emails(self, **kwargs) -> List[Dict[str, Any]]:
        """列出已购邮箱（优先返回缓存，也可从 API 获取）"""
        if self._purchased_emails:
            return list(self._purchased_emails.values())

        # 如果缓存为空，尝试从 API 获取
        try:
            params = {"page": 1, "page_size": 50, "user_disabled": 0}
            result = self._request("GET", "/email/purchases", params=params)
            data = result.get("data", {})
            email_list = data.get("list", [])
            results = []
            for item in email_list:
                info = {
                    "email": item.get("email_address", ""),
                    "service_id": str(item.get("id", "")),
                    "id": str(item.get("id", "")),
                    "token": item.get("token", ""),
                    "created_at": item.get("created_at", ""),
                }
                results.append(info)
                # 同时更新缓存
                if info["email"] and info["token"]:
                    self._purchased_emails[info["email"]] = info
            return results
        except Exception as e:
            logger.warning(f"LuckMail 获取已购邮箱列表失败: {e}")
            return []

    def delete_email(self, email_id: str) -> bool:
        """从缓存中移除已购邮箱"""
        for email, info in list(self._purchased_emails.items()):
            if info.get("id") == email_id or info.get("email") == email_id:
                del self._purchased_emails[email]
                return True
        return False

    def check_health(self) -> bool:
        """检查 LuckMail 服务健康状态（通过查询用户信息）"""
        try:
            result = self._request("GET", "/user/info")
            # 只要没抛认证异常就说明 API Key 有效
            self.update_status(True)
            return True
        except EmailServiceError as e:
            if "认证失败" in str(e):
                logger.warning(f"LuckMail 健康检查失败: API Key 无效")
            else:
                logger.warning(f"LuckMail 健康检查失败: {e}")
            self.update_status(False, e)
            return False
        except Exception as e:
            logger.warning(f"LuckMail 健康检查失败: {e}")
            self.update_status(False, e)
            return False

    def get_service_info(self) -> Dict[str, Any]:
        """获取服务信息"""
        return {
            "service_type": self.service_type.value,
            "name": self.name,
            "base_url": self.config["base_url"],
            "project_code": self.config["project_code"],
            "email_type": self.config.get("email_type", "ms_imap"),
            "domain": self.config.get("domain", ""),
            "purchased_emails_count": len(self._purchased_emails),
            "status": self.status.value,
        }
