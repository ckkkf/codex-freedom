"""
LuckyousMail 邮箱接码服务实现
基于 mails.luckyous.com 平台 REST API 的订单制接码服务
"""

import re
import time
import logging
import requests
from typing import Optional, Dict, Any

from .base import BaseEmailService, EmailServiceError, EmailServiceType
from ..config.constants import OTP_CODE_PATTERN

logger = logging.getLogger(__name__)


class LuckyousMailService(BaseEmailService):
    """
    LuckyousMail 邮箱接码服务（订单制模式）

    通过 mails.luckyous.com 平台创建订单，获得临时邮箱，再轮询获取验证码。
    配置项:
        - base_url: 平台地址，默认 https://mails.luckyous.com
        - api_key: API Key（Bearer 认证）
        - project_code: 项目编码，如 grok / cursor / openai
        - email_type: 邮箱类型（可选，默认 ms_graph）
    """

    DEFAULT_BASE_URL = "https://mails.luckyous.com"

    def __init__(self, config: Dict[str, Any] = None, name: str = None):
        super().__init__(EmailServiceType.LUCKYOUS_MAIL, name)

        cfg = config or {}
        if not cfg.get("api_key"):
            raise ValueError("缺少必需配置: api_key")
        if not cfg.get("project_code"):
            raise ValueError("缺少必需配置: project_code")

        self.config = {
            "base_url": self.DEFAULT_BASE_URL,
            "email_type": "ms_graph",
            "timeout": 300,
            "poll_interval": 3.0,
            **cfg,
        }
        self.config["base_url"] = self.config["base_url"].rstrip("/")

        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {self.config['api_key']}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })

        # email -> order_no 映射
        self._order_map: Dict[str, str] = {}

    def _api(self, path: str) -> str:
        return f"{self.config['base_url']}/api/v1/openapi{path}"

    def _request(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        """发送 API 请求，统一错误处理"""
        url = self._api(path)
        kwargs.setdefault("timeout", 15)
        try:
            resp = self.session.request(method, url, **kwargs)
            data = resp.json()
            if resp.status_code == 401 or data.get("code") == 1002:
                raise EmailServiceError(f"LuckyousMail 认证失败: {data.get('message')}")
            if resp.status_code >= 400:
                raise EmailServiceError(
                    f"LuckyousMail API 错误 ({resp.status_code}): {data.get('message', resp.text[:200])}"
                )
            return data
        except requests.RequestException as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckyousMail 请求失败: {e}")
        except EmailServiceError:
            raise
        except Exception as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckyousMail 请求异常: {e}")

    def create_email(self, config: Dict[str, Any] = None) -> Dict[str, Any]:
        """
        创建接码订单，返回分配的邮箱地址。

        Returns:
            dict 包含:
            - email: 邮箱地址
            - service_id: 订单号 (order_no)
            - order_no: 订单号
        """
        try:
            payload = {
                "project_code": self.config["project_code"],
                "email_type": self.config.get("email_type", "ms_graph"),
            }
            result = self._request("POST", "/order/create", json=payload)

            if result.get("code") != 0:
                raise EmailServiceError(
                    f"LuckyousMail 创建订单失败: {result.get('message', '未知错误')}"
                )

            data = result.get("data", {})
            email = data.get("email_address", "")
            order_no = data.get("order_no", "")

            if not email or not order_no:
                raise EmailServiceError(f"LuckyousMail 创建订单返回数据不完整: {data}")

            self._order_map[email] = order_no
            self.update_status(True)
            logger.info(f"LuckyousMail 创建订单成功: {email} (order: {order_no})")

            return {
                "email": email,
                "service_id": order_no,
                "order_no": order_no,
                "timeout_seconds": data.get("timeout_seconds", 300),
                "expired_at": data.get("expired_at", ""),
            }

        except EmailServiceError:
            raise
        except Exception as e:
            self.update_status(False, e)
            raise EmailServiceError(f"LuckyousMail 创建订单异常: {e}")

    def _get_order_no(self, email: str, email_id: str = None) -> Optional[str]:
        """从缓存或 email_id 获取订单号"""
        if self._order_map.get(email):
            return self._order_map[email]
        if email_id:
            return email_id
        return None

    def get_verification_code(
        self,
        email: str,
        email_id: str = None,
        timeout: int = 300,
        pattern: str = OTP_CODE_PATTERN,
        otp_sent_at: Optional[float] = None,
    ) -> Optional[str]:
        """
        轮询订单获取验证码。

        Args:
            email: 邮箱地址
            email_id: 订单号（若内存中没有缓存时使用）
            timeout: 超时时间（秒）
            pattern: 验证码正则
            otp_sent_at: OTP 发送时间戳（未使用，保留兼容）

        Returns:
            验证码字符串，超时返回 None
        """
        order_no = self._get_order_no(email, email_id)
        if not order_no:
            logger.error(f"LuckyousMail 未找到邮箱 {email} 对应的订单号")
            return None

        poll_interval = self.config.get("poll_interval", 3.0)
        effective_timeout = timeout or self.config.get("timeout", 300)
        start_time = time.time()

        while time.time() - start_time < effective_timeout:
            try:
                result = self._request("GET", f"/order/{order_no}/code")
                if result.get("code") != 0:
                    logger.warning(f"LuckyousMail 查询验证码失败: {result.get('message')}")
                    time.sleep(poll_interval)
                    continue

                data = result.get("data", {})
                status = data.get("status", "")
                verification_code = data.get("verification_code")

                if status == "cancelled":
                    logger.warning(f"LuckyousMail 订单已取消: {order_no}")
                    return None

                if verification_code:
                    # 尝试匹配 pattern
                    match = re.search(pattern, str(verification_code))
                    code = match.group(1) if match else str(verification_code)
                    logger.info(f"LuckyousMail 获取验证码成功: {code} (email: {email})")
                    self.update_status(True)
                    return code

                # 尝试从邮件正文中提取
                mail_body = data.get("mail_body_html") or data.get("mail_subject") or ""
                if mail_body:
                    match = re.search(pattern, mail_body)
                    if match:
                        code = match.group(1)
                        logger.info(f"LuckyousMail 从邮件正文提取验证码: {code}")
                        self.update_status(True)
                        return code

            except EmailServiceError as e:
                logger.warning(f"LuckyousMail 轮询出错: {e}")
            except Exception as e:
                logger.warning(f"LuckyousMail 轮询异常: {e}")

            time.sleep(poll_interval)

        logger.warning(f"LuckyousMail 等待验证码超时: {email} (order: {order_no})")
        return None

    def cancel_order(self, email: str = None, order_no: str = None) -> bool:
        """取消订单"""
        target_order = order_no or self._get_order_no(email or "", None)
        if not target_order:
            return False
        try:
            result = self._request("POST", f"/order/{target_order}/cancel")
            return result.get("code") == 0
        except Exception as e:
            logger.warning(f"LuckyousMail 取消订单失败: {e}")
            return False

    def get_balance(self) -> Optional[float]:
        """查询账户余额"""
        try:
            result = self._request("GET", "/balance")
            if result.get("code") == 0:
                return float(result["data"]["balance"])
        except Exception as e:
            logger.warning(f"LuckyousMail 查询余额失败: {e}")
        return None

    def test_connection(self) -> bool:
        """测试连接"""
        try:
            balance = self.get_balance()
            if balance is not None:
                self.update_status(True)
                return True
        except Exception:
            pass
        self.update_status(False)
        return False

    def list_emails(self, **kwargs) -> list:
        """返回已创建的订单邮箱列表（内存缓存）"""
        return [
            {"email": email, "id": order_no, "service_id": order_no}
            for email, order_no in self._order_map.items()
        ]

    def delete_email(self, email_id: str) -> bool:
        """取消订单（对应删除邮箱操作）"""
        return self.cancel_order(order_no=email_id)

    def check_health(self) -> bool:
        """检查服务健康状态"""
        return self.test_connection()

    def _create_specified_order(self, email: str) -> Optional[str]:
        """兼容接口：为已知邮箱创建订单，返回 order_no"""
        return self._get_order_no(email)
