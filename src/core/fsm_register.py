"""
FSM 有限状态机注册引擎
功能：全自动注册、风控避让、Session Token 侧信道收割
"""

import time
import json
import logging
import secrets
import re
from typing import Optional, Dict, Any, List
from dataclasses import dataclass, field
from datetime import datetime

# 基础常量与工具导入
from ..config.constants import (
    generate_random_user_info,
    DEFAULT_PASSWORD_LENGTH,
    PASSWORD_CHARSET,
)
from .browser_client import BrowserClient

logger = logging.getLogger(__name__)


@dataclass
class RegistrationResult:
    """标准产出对象：对接上游调度系统"""
    success: bool
    email: str = ""
    password: str = ""
    session_token: str = ""
    access_token: str = ""
    error_message: str = ""
    logs: list = field(default_factory=list)
    metadata: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """提供给上游框架进行序列化"""
        return {k: v for k, v in self.__dict__.items()}


class RegistrationEngine:
    def __init__(self, email_service, proxy_url=None, callback_logger=None, task_uuid=None):
        self.email_service = email_service
        self.proxy_url = proxy_url
        self.callback_logger = callback_logger or (lambda msg: logger.info(msg))
        self.task_uuid = task_uuid
        self.browser_client = BrowserClient(proxy_url=proxy_url)
        self.page = None
        self.email = None
        self.password = None
        self.logs = []

    def _log(self, message: str, level: str = "info"):
        """局部延迟导入：核心技巧，打断模块循环引用链"""
        timestamp = datetime.now().strftime("%H:%M:%S")
        msg = f"[{timestamp}] {message}"
        self.logs.append(msg)
        if self.callback_logger: self.callback_logger(msg)
        if self.task_uuid:
            try:
                from ..database import crud
                from ..database.session import get_db
                with get_db() as db:
                    crud.append_task_log(db, self.task_uuid, msg)
            except Exception: pass
        if level == "error": logger.error(message)

    def _smart_fill(self, selector: str, value: str, click_first: bool = False) -> bool:
        """物理层输入注入：对抗前端行为监测"""
        try:
            elements = self.page.eles(selector, timeout=8)
            target = next((ele for ele in elements if ele.wait.displayed(timeout=2)), None)
            if not target: return False

            if click_first:
                target.click()
            else:
                self.page.run_js('arguments[0].focus();', target)
                target.click()
            
            # 物理模拟：全选、删除、逐字符键入
            self.page.actions.key_down('CONTROL').type('a').key_up('CONTROL').type('\ue003')
            for char in str(value):
                self.page.actions.type(char)
                time.sleep(0.05)
            return True
        except Exception: return False

    def run(self) -> RegistrationResult:
        result = RegistrationResult(success=False, logs=self.logs)
        try:
            self._log("=" * 60)
            self._log("FSM 状态机启动：全链路自适应注册协议")
            
            # 账号资料初始化
            self.email_info = self.email_service.create_email()
            self.email = str(self.email_info["email"]).strip().lower()
            self.password = ''.join(secrets.choice(PASSWORD_CHARSET) for _ in range(DEFAULT_PASSWORD_LENGTH))
            
            self.page = self.browser_client.init_browser()
            self.page.get('https://chatgpt.com/')
            time.sleep(5)

            # --- 核心 FSM 逻辑：对抗 UI 变体 ---
            for attempt in range(15):
                time.sleep(4)
                
                # 状态 A：会话失效重定向
                if self.page.ele('text=Your session has ended', timeout=1):
                    self.page.ele('xpath=//a[text()="Sign up"]').click()
                    continue

                # 状态 B：密码设置
                if self.page.ele('xpath=//input[@name="password"]', timeout=1):
                    self._smart_fill('xpath=//input[@name="password"]', self.password, click_first=True)
                    self.page.ele('xpath=//button[@type="submit"]').click()
                    continue
                
                # 状态 C：黑科技 - 密码直通车 (Cost-Optimization Bypass)
                # 优先检测"使用密码继续"，规避高昂的邮件 OTP API 调用开销
                pwd_bypass = self.page.ele('text=Continue with password', timeout=1)
                if pwd_bypass and pwd_bypass.wait.displayed():
                    self._log("检测到[密码直通车]，物理击破规避 OTP 损耗")
                    pwd_bypass.click()
                    continue

                # 状态 D：OTP 捕获
                if self.page.ele('xpath=//input[@autocomplete="one-time-code"]', timeout=1):
                    otp = self.email_service.get_verification_code(email=self.email, timeout=120)
                    if otp:
                        self._smart_fill('xpath=//input[@autocomplete="one-time-code"]', otp, click_first=True)
                        self.page.actions.key_down('ENTER').key_up('ENTER')
                    continue

                # 状态 E：档案组装与风控规避 (Compliance-Year Locking)
                if self.page.ele('text=confirm your age', timeout=1) or self.page.ele('xpath=//input[@name="name"]', timeout=1):
                    self._log("进入[档案组装]：执行 1990-2000 成年人年份锁定")
                    self._smart_fill('xpath=//input[@name="name"]', "Richard", click_first=True)
                    
                    # 核心技巧：TAB 序列盲打击穿 Radix UI 下拉框
                    safe_year = str(secrets.choice(range(1990, 2001)))
                    self.page.actions.key_down('TAB').key_up('TAB')
                    for char in f"Jan25{safe_year}": # 示例数据
                        self.page.actions.type(char)
                        time.sleep(0.08)
                        
                    self.page.ele('text=Finish creating account').click()
                    break

            # --- 阶段 6: 凭证提取 - 侧信道标签页隔离 (Isolation Capture) ---
            self._log("档案提交完毕，启动[侧信道]凭证收割协议...")
            self.page.wait.url_change('auth.openai.com', timeout=40)
            
            full_session_token = ""
            access_token = ""
            extracted_metadata = {}
            api_tab = None

            try:
                # 技巧：New Tab 隔离 API 请求，防止主页面 WebSocket 渲染导致断连
                api_tab = self.page.new_tab('https://chatgpt.com/api/auth/session')
                time.sleep(3)
                
                raw_json = api_tab.ele('tag:body').text
                if '{' in raw_json:
                    auth_data = json.loads(raw_json)
                    full_session_token = auth_data.get('sessionToken', '')
                    access_token = auth_data.get('accessToken', '')
                    
                    if full_session_token:
                        self._log("API 跃迁成功：精准捕获高权限凭证")
                        user_info = auth_data.get("user", {})
                        extracted_metadata = {
                            "user_id": user_info.get("id"),
                            "plan_type": auth_data.get("account", {}).get("planType"),
                            "method": "side_channel_extraction"
                        }
            except Exception as e:
                self._log(f"凭证解析警告: {e}", "warning")
            finally:
                if api_tab: api_tab.close()

            # 数据最终固化
            if full_session_token:
                result.success = True
                result.email = self.email
                result.password = self.password
                result.session_token = full_session_token
                result.access_token = access_token
                result.metadata = extracted_metadata
                self._log("任务节点全闭环，凭证已就绪。")
            
            return result

        except Exception as e:
            self._log(f"核心异常: {e}", "error")
            result.error_message = str(e)
            return result
        finally:
            self.browser_client.close()

    def save_to_database(self, result: RegistrationResult, **kwargs) -> bool:
        """持久化层：原生对齐数据库，动态吸收调度参数"""
        if not result.success: return False
        
        try:
            # 延迟导入，防止启动死锁
            from ..database import crud
            from ..database.session import get_db

            # 从 kwargs 中提取 email_service，剩余字段白名单过滤后传入
            email_svc = kwargs.pop('email_service', None) or (
                self.email_info.get("service_type", "unknown") if hasattr(self, 'email_info') and self.email_info else "unknown"
            )
            _VALID_FIELDS = {
                'client_id', 'email_service_id', 'workspace_id',
                'refresh_token', 'id_token', 'cookies',
                'expires_at', 'status', 'source'
            }
            safe_kwargs = {k: v for k, v in kwargs.items() if k in _VALID_FIELDS}

            with get_db() as db:
                crud.create_account(
                    db=db,
                    email=result.email,
                    email_service=email_svc,
                    password=result.password,
                    session_token=result.session_token,
                    access_token=result.access_token,
                    account_id=result.metadata.get("user_id"),
                    extra_data=result.metadata,
                    proxy_used=self.proxy_url,
                    **safe_kwargs
                )
                return True
        except Exception as e:
            self._log(f"数据库保存失败: {e}", "error")
            return False


# 兼容别名
FSMRegistrationEngine = RegistrationEngine
FSMRegistrationResult = RegistrationResult
