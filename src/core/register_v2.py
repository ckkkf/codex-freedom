"""
注册流程引擎 V2
基于 OAuth PKCE 的 12 步注册流程，直接获取 access_token/refresh_token。
从 any-auto-register-main 移植并适配项目接口。
"""

import random
import time
import logging
from datetime import datetime
from typing import Optional, Callable

from .register import RegistrationResult
from .openai.oauth_pkce_client import OAuthPkceClient
from .openai.chatgpt_utils import generate_random_password

logger = logging.getLogger(__name__)

# 姓名数据
_FIRST_NAMES = [
    "James", "John", "Robert", "Michael", "David", "William", "Richard",
    "Joseph", "Thomas", "Charles", "Mary", "Patricia", "Jennifer", "Linda",
    "Barbara", "Elizabeth", "Susan", "Jessica", "Sarah", "Karen", "Daniel",
    "Matthew", "Anthony", "Mark", "Steven", "Andrew", "Paul", "Emily",
    "Emma", "Olivia", "Sophia", "Ava", "Isabella", "Mia",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Rodriguez", "Martinez", "Anderson", "Taylor", "Thomas",
    "Wilson", "Moore", "Jackson", "Martin", "Lee", "Thompson", "White",
]


def _random_name_and_birthday() -> tuple:
    """随机生成全名和生日。"""
    name = f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"
    year = random.randint(1985, 2004)
    month = random.randint(1, 12)
    day = random.randint(1, 28)
    return name, f"{year}-{month:02d}-{day:02d}"


class EmailServiceAdapter:
    """将项目 email_service 接口适配为 OAuthPkceClient 所需的接码接口。"""

    def __init__(self, email_service, log_fn):
        self.es = email_service
        self.log_fn = log_fn
        self._used_codes = set()

    def create_email(self, config=None):
        return self.es.create_email(config)

    def wait_for_verification_code(self, email, timeout=120, otp_sent_at=None, exclude_codes=None):
        self.log_fn(f"正在等待邮箱 {email} 的验证码 ({timeout}s)...")
        try:
            code = self.es.get_verification_code(
                email=email,
                timeout=timeout,
                otp_sent_at=otp_sent_at,
                exclude_codes=exclude_codes or self._used_codes,
            )
        except TypeError:
            # 部分邮箱服务不支持 otp_sent_at / exclude_codes 参数
            try:
                code = self.es.get_verification_code(email=email, timeout=timeout)
            except TypeError:
                code = self.es.get_verification_code(timeout=timeout)
        if code:
            self._used_codes.add(code)
            self.log_fn(f"成功获取验证码: {code}")
        return code


class RegistrationEngineV2:
    """
    ChatGPT 注册引擎 V2

    基于 OAuth PKCE 的 12 步注册流程，直接获取 access_token/refresh_token。
    支持整流程重试，可传入 max_retries 控制重试次数。
    """

    def __init__(
        self,
        email_service,
        proxy_url: Optional[str] = None,
        browser_mode: str = "protocol",
        callback_logger: Optional[Callable[[str], None]] = None,
        task_uuid: Optional[str] = None,
        max_retries: int = 3,
    ):
        self.email_service = email_service
        self.proxy_url = proxy_url
        self.browser_mode = browser_mode or "protocol"
        self.callback_logger = callback_logger
        self.task_uuid = task_uuid
        self.max_retries = max(1, int(max_retries or 1))

        self.email = None
        self.password = None
        self.email_info = None
        self.logs = []

    def _log(self, message: str, level: str = "info"):
        timestamp = datetime.now().strftime("%H:%M:%S")
        log_message = f"[{timestamp}] {message}"
        self.logs.append(log_message)
        if self.callback_logger:
            self.callback_logger(log_message)

        # 记录到数据库任务日志（如果有关联任务）
        if self.task_uuid:
            try:
                from ..database import crud
                from ..database.session import get_db
                with get_db() as db:
                    crud.append_task_log(db, self.task_uuid, log_message)
            except Exception as e:
                logger.warning(f"记录任务日志失败: {e}")

        if level == "error":
            logger.error(log_message)
        elif level == "warning":
            logger.warning(log_message)
        else:
            logger.info(log_message)

    def _should_retry(self, message: str) -> bool:
        text = str(message or "").lower()
        retriable_markers = [
            "tls", "ssl", "curl: (35)",
            "ip 地区检查失败", "sentinel",
            "timeout", "timed out", "connection",
            "验证码", "otp",
        ]
        return any(m in text for m in retriable_markers)

    def run(self) -> RegistrationResult:
        """
        执行完整的 V2 注册流程（OAuth PKCE 12 步）。

        Returns:
            RegistrationResult
        """
        result = RegistrationResult(success=False, logs=self.logs)
        last_error = ""

        for attempt in range(self.max_retries):
            try:
                if attempt > 0:
                    self._log(f"整流程重试 {attempt + 1}/{self.max_retries}...")
                    time.sleep(2)

                self._log("=" * 60)
                self._log("开始注册流程 V2 (OAuth PKCE 12 步)")
                self._log("=" * 60)

                adapter = EmailServiceAdapter(self.email_service, self._log)
                client = OAuthPkceClient(proxy=self.proxy_url, log_fn=self._log)

                # ── 步骤 1：IP 检查 ──
                self._log("步骤 1/12: 检查 IP 地区...")
                client.check_ip_region()

                # ── 步骤 2：创建邮箱 ──
                self._log("步骤 2/12: 创建邮箱...")
                email_data = adapter.create_email()
                email_addr = self.email or (email_data.get("email") if email_data else None)
                if not email_addr:
                    result.error_message = "创建邮箱失败"
                    return result
                self.email = email_addr
                result.email = email_addr

                password = self.password or generate_random_password(16)
                self.password = password
                result.password = password
                self._log(f"邮箱: {email_addr}")

                # ── 步骤 3：初始化 OAuth 会话 ──
                self._log("步骤 3/12: 访问 OAuth 授权 URL，获取 oai-did...")
                client.init_oauth_session()

                # ── 步骤 4：获取 Sentinel Token ──
                self._log("步骤 4/12: 获取 Sentinel Token...")
                client.refresh_sentinel()

                # ── 步骤 5：提交邮箱 ──
                self._log("步骤 5/12: 提交邮箱...")
                client.submit_email(email_addr)

                # ── 步骤 6：提交密码 ──
                self._log("步骤 6/12: 提交密码...")
                continue_url = client.submit_password(email_addr, password)

                # ── 步骤 7：发送 OTP + 等待验证码 ──
                self._log("步骤 7/12: 发送验证码...")
                otp_sent_at = time.time()
                client.send_otp(continue_url)

                self._log("步骤 7/12: 等待邮箱验证码（最多 120s）...")
                otp_code = adapter.wait_for_verification_code(
                    email_addr,
                    timeout=120,
                    otp_sent_at=otp_sent_at,
                )
                if not otp_code:
                    result.error_message = "未收到邮箱验证码"
                    if attempt < self.max_retries - 1:
                        self._log("未收到验证码，准备重试...")
                        continue
                    return result
                self._log(f"验证码: {otp_code}")

                # ── 步骤 8：验证 OTP ──
                self._log("步骤 8/12: 验证 OTP...")
                client.validate_otp(otp_code)

                # ── 步骤 9：创建账户 ──
                self._log("步骤 9/12: 填写账户信息（姓名/生日）...")
                name, birthdate = _random_name_and_birthday()
                self._log(f"账户信息: {name} ({birthdate})")
                client.create_account(name, birthdate)

                # ── 步骤 10：注册后重新 OAuth 登录 ──
                self._log("步骤 10/12: 注册后重新 OAuth 登录...")
                login_oauth = client.login_after_register(email_addr, password, otp_code)

                # ── 步骤 11：解析 workspace_id ──
                self._log("步骤 11/12: 解析 workspace_id...")
                workspace_id = client.extract_workspace_id()
                result.workspace_id = workspace_id

                # ── 步骤 12：选择 workspace → 交换 Token ──
                self._log("步骤 12/12: 选择 workspace...")
                ws_continue_url = client.select_workspace(workspace_id)

                self._log("步骤 12/12: 跟踪重定向链，交换 OAuth Token...")
                token_data = client.follow_redirects_and_exchange_token(ws_continue_url, login_oauth)

                # ── 组装结果 ──
                result.success = True
                result.access_token = token_data.get("access_token", "")
                result.refresh_token = token_data.get("refresh_token", "")
                result.id_token = token_data.get("id_token", "")
                result.account_id = token_data.get("account_id", "") or workspace_id
                result.metadata = {
                    "type": token_data.get("type", "codex"),
                    "expired": token_data.get("expired", ""),
                    "email_service": (
                        self.email_service.service_type.value
                        if hasattr(self.email_service, "service_type")
                        else "unknown"
                    ),
                    "proxy_used": self.proxy_url,
                    "registered_at": datetime.now().isoformat(),
                }

                self._log("=" * 60)
                self._log("注册流程成功完成！")
                self._log("=" * 60)
                return result

            except Exception as e:
                last_error = str(e)
                self._log(f"注册失败: {last_error}", "error")
                if attempt < self.max_retries - 1 and self._should_retry(last_error):
                    continue
                result.error_message = last_error
                result.logs = self.logs
                return result

        result.error_message = last_error or "注册失败"
        result.logs = self.logs
        return result

    def save_to_database(self, result: RegistrationResult, **kwargs) -> bool:
        """
        保存 V2 注册结果到数据库。

        Args:
            result: 注册结果
            **kwargs: 额外字段（email_service_id 等），会过滤为合法字段

        Returns:
            是否保存成功
        """
        if not result.success:
            return False

        try:
            from ..database import crud
            from ..database.session import get_db

            email_svc = kwargs.pop("email_service", None) or (
                self.email_service.service_type.value
                if hasattr(self.email_service, "service_type")
                else "unknown"
            )

            _VALID_FIELDS = {
                "email_service_id",
                "workspace_id",
                "refresh_token",
                "id_token",
                "cookies",
                "expires_at",
                "status",
                "source",
            }
            safe_kwargs = {k: v for k, v in kwargs.items() if k in _VALID_FIELDS}

            with get_db() as db:
                crud.create_account(
                    db=db,
                    email=result.email,
                    email_service=email_svc,
                    password=result.password,
                    session_token=result.session_token or "",
                    access_token=result.access_token,
                    refresh_token=result.refresh_token,
                    id_token=result.id_token,
                    account_id=result.account_id,
                    workspace_id=result.workspace_id or safe_kwargs.pop("workspace_id", None),
                    extra_data=result.metadata,
                    proxy_used=self.proxy_url,
                    **safe_kwargs,
                )
            self._log(f"账号已保存到数据库: {result.email}")
            return True

        except Exception as e:
            self._log(f"数据库保存失败: {e}", "error")
            return False
