import json
import re
import struct
import time
import os
import random
import string
import argparse
import threading
import concurrent.futures
from datetime import datetime
from urllib.parse import urljoin
from typing import Any, Optional

from curl_cffi import requests

# 引入 LuckMail SDK（购买邮箱模式）
from luckmail import LuckMailClient

# ==========================================
# LuckMail 邮箱服务配置（购买邮箱模式）
# ==========================================

# LuckMail 平台地址
LUCKMAIL_BASE_URL = "https://mails.luckyous.com/"
# LuckMail API Key（在平台「个人设置」页面生成）
LUCKMAIL_API_KEY = "ak_112233"
# 购买邮箱项目编码（在 LuckMail 平台创建的 Grok 项目）
LUCKMAIL_PROJECT_CODE = "grok"
# 邮箱类型（可选：ms_graph / ms_imap / self_built / google_variant）
LUCKMAIL_EMAIL_TYPE = "ms_graph"

# 初始化 LuckMail 客户端
luckmail_client = LuckMailClient(
    base_url=LUCKMAIL_BASE_URL,
    api_key=LUCKMAIL_API_KEY,
)

# ==========================================
# YesCaptcha Turnstile 验证码服务配置
# ==========================================

# YesCaptcha API Key（在 YesCaptcha 平台获取）
YESCAPTCHA_KEY = "112233"
YESCAPTCHA_API = "https://api.yescaptcha.com"
YESCAPTCHA_SOFT_ID = 102154

# ==========================================
# Grok 注册相关常量
# ==========================================

SITE_URL = "https://accounts.x.ai"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/144.0.0.0 Safari/537.36"
)

# 动态获取的全局配置
grok_config = {
    "site_key": "0x4AAAAAAAhr9JGVDZbrZOo0",
    "action_id": None,
    "state_tree": (
        "%5B%22%22%2C%7B%22children%22%3A%5B%22(app)%22%2C%7B%22children%22"
        "%3A%5B%22(auth)%22%2C%7B%22children%22%3A%5B%22sign-up%22%2C%7B%22"
        "children%22%3A%5B%22__PAGE__%22%2C%7B%7D%2C%22%2Fsign-up%22%2C%22"
        "refresh%22%5D%7D%5D%7D%2Cnull%2Cnull%5D%7D%2Cnull%2Cnull%5D%7D%2C"
        "null%2Cnull%2Ctrue%5D"
    ),
}

# 线程安全锁
post_lock = threading.Lock()
file_lock = threading.Lock()
success_count = 0
start_time = time.time()


# ==========================================
# YesCaptcha Turnstile 验证码服务
# ==========================================


def captcha_create_task(site_url: str, site_key: str) -> str:
    """创建 YesCaptcha Turnstile 验证码任务，返回 taskId"""
    if not YESCAPTCHA_KEY or YESCAPTCHA_KEY == "your_yescaptcha_key_here":
        raise RuntimeError("缺少 YESCAPTCHA_KEY，请在环境变量或脚本中配置")

    payload = {
        "clientKey": YESCAPTCHA_KEY,
        "task": {
            "type": "TurnstileTaskProxyless",
            "websiteURL": site_url,
            "websiteKey": site_key,
        },
        "softID": YESCAPTCHA_SOFT_ID,
    }
    resp = requests.post(f"{YESCAPTCHA_API}/createTask", json=payload, timeout=15)
    data = resp.json()
    if data.get("errorId") != 0:
        raise RuntimeError(f"YesCaptcha 创建任务失败: {data.get('errorDescription')}")
    return data["taskId"]


def captcha_get_result(
    task_id: str,
    max_retries: int = 30,
    initial_delay: float = 5,
    retry_delay: float = 2,
) -> Optional[str]:
    """轮询获取 YesCaptcha 验证码结果，返回 token 或 None"""
    if not YESCAPTCHA_KEY:
        raise RuntimeError("缺少 YESCAPTCHA_KEY")

    time.sleep(initial_delay)

    for _ in range(max_retries):
        try:
            payload = {"clientKey": YESCAPTCHA_KEY, "taskId": task_id}
            resp = requests.post(
                f"{YESCAPTCHA_API}/getTaskResult", json=payload, timeout=15
            )
            data = resp.json()

            if data.get("errorId") != 0:
                print(f"[!] YesCaptcha 获取结果失败: {data.get('errorDescription')}")
                return None

            status = data.get("status")
            if status == "ready":
                token = data.get("solution", {}).get("token")
                if token:
                    return token
                print("[!] YesCaptcha 返回结果中没有 token")
                return None
            elif status == "processing":
                time.sleep(retry_delay)
            else:
                print(f"[!] YesCaptcha 未知状态: {status}")
                time.sleep(retry_delay)
        except Exception as e:
            print(f"[!] 获取 Turnstile 响应异常: {e}")
            time.sleep(retry_delay)

    return None


def solve_turnstile(site_url: str, site_key: str) -> Optional[str]:
    """一站式解决 Turnstile 验证码：创建任务 + 等待结果"""
    try:
        task_id = captcha_create_task(site_url, site_key)
        return captcha_get_result(task_id)
    except Exception as e:
        print(f"[!] Turnstile 验证码解决失败: {e}")
        return None


# ==========================================
# gRPC 编码辅助函数
# ==========================================


def _encode_grpc_message(field_id: int, string_value: str) -> bytes:
    """编码单字段 gRPC 消息"""
    key = (field_id << 3) | 2
    value_bytes = string_value.encode("utf-8")
    length = len(value_bytes)
    payload = struct.pack("B", key) + struct.pack("B", length) + value_bytes
    return b"\x00" + struct.pack(">I", len(payload)) + payload


def _encode_grpc_verify(email: str, code: str) -> bytes:
    """编码邮箱验证 gRPC 消息（email + code 双字段）"""
    p1 = (
        struct.pack("B", (1 << 3) | 2)
        + struct.pack("B", len(email))
        + email.encode("utf-8")
    )
    p2 = (
        struct.pack("B", (2 << 3) | 2)
        + struct.pack("B", len(code))
        + code.encode("utf-8")
    )
    payload = p1 + p2
    return b"\x00" + struct.pack(">I", len(payload)) + payload


# ==========================================
# 随机数据生成
# ==========================================


def _random_name() -> str:
    """生成随机英文名（首字母大写，4-6位）"""
    length = random.randint(4, 6)
    return random.choice(string.ascii_uppercase) + "".join(
        random.choice(string.ascii_lowercase) for _ in range(length - 1)
    )


def _random_password(length: int = 15) -> str:
    """生成随机密码"""
    return "".join(
        random.choice(string.ascii_lowercase + string.digits) for _ in range(length)
    )


# ==========================================
# Grok gRPC 接口
# ==========================================


def send_email_code(session: Any, email: str) -> bool:
    """通过 gRPC 发送邮箱验证码"""
    url = f"{SITE_URL}/auth_mgmt.AuthManagement/CreateEmailValidationCode"
    data = _encode_grpc_message(1, email)
    headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
        "origin": SITE_URL,
        "referer": f"{SITE_URL}/sign-up?redirect=grok-com",
    }
    try:
        res = session.post(url, data=data, headers=headers, timeout=15)
        return res.status_code == 200
    except Exception as e:
        print(f"[-] {email} 发送验证码异常: {e}")
        return False


def verify_email_code(session: Any, email: str, code: str) -> bool:
    """通过 gRPC 验证邮箱验证码"""
    url = f"{SITE_URL}/auth_mgmt.AuthManagement/VerifyEmailValidationCode"
    data = _encode_grpc_verify(email, code)
    headers = {
        "content-type": "application/grpc-web+proto",
        "x-grpc-web": "1",
        "x-user-agent": "connect-es/2.1.1",
        "origin": SITE_URL,
        "referer": f"{SITE_URL}/sign-up?redirect=grok-com",
    }
    try:
        res = session.post(url, data=data, headers=headers, timeout=15)
        return res.status_code == 200
    except Exception as e:
        print(f"[-] {email} 验证验证码异常: {e}")
        return False


# ==========================================
# 初始化：扫描 Grok 注册页面获取动态参数
# ==========================================


def init_grok_config(proxies: Optional[dict] = None) -> bool:
    """从 Grok 注册页面扫描 site_key、state_tree、action_id"""
    print("[*] 正在扫描 Grok 注册页面参数...")
    start_url = f"{SITE_URL}/sign-up"

    with requests.Session(impersonate="chrome120", proxies=proxies or {}) as s:
        try:
            html = s.get(start_url, timeout=15).text

            # 提取 Turnstile site_key
            key_match = re.search(r'sitekey":"(0x4[a-zA-Z0-9_-]+)"', html)
            if key_match:
                grok_config["site_key"] = key_match.group(1)
                print(f"[*] Site Key: {grok_config['site_key']}")

            # 提取 Next.js state_tree
            tree_match = re.search(r'next-router-state-tree":"([^"]+)"', html)
            if tree_match:
                grok_config["state_tree"] = tree_match.group(1)

            # 从 JS 文件中提取 action_id
            js_urls = [
                urljoin(start_url, m.group(0))
                for m in re.finditer(
                    r"/_next/static/chunks/[^\"'\s>]+\.js", html
                )
            ]
            if not js_urls:
                print(f"[!] 未解析出 JS 文件，HTML 长度: {len(html)}")

            for js_url in js_urls:
                try:
                    js_content = s.get(js_url, timeout=15).text
                except Exception:
                    continue
                match = re.search(r"7f[a-fA-F0-9]{40}", js_content)
                if match:
                    grok_config["action_id"] = match.group(0)
                    print(f"[*] Action ID: {grok_config['action_id']}")
                    break

        except Exception as e:
            print(f"[错误] 初始化扫描失败: {e}")
            return False

    if not grok_config["action_id"]:
        print("[错误] 未找到 Action ID，无法继续")
        return False

    return True


# ==========================================
# 核心注册逻辑（单次）
# ==========================================


def run(proxy: Optional[str]) -> Optional[str]:
    """执行一次 Grok 注册流程，成功返回 "email:password:sso"，失败返回 None"""
    global success_count

    proxies: Any = {}
    if proxy:
        proxies = {"http": proxy, "https": proxy}

    action_id = grok_config.get("action_id")
    if not action_id:
        print("[错误] 缺少 Action ID")
        return None

    with requests.Session(impersonate="chrome120", proxies=proxies) as session:
        # 预热连接
        try:
            session.get(SITE_URL, timeout=10)
        except Exception:
            pass

        password = _random_password()

        # ==========================================
        # 第一步：通过 LuckMail SDK 购买邮箱
        # ==========================================
        print("[*] 通过 LuckMail 购买邮箱...")
        try:
            purchases = luckmail_client.user.purchase_email(
                project_code=LUCKMAIL_PROJECT_CODE,
                email_type=LUCKMAIL_EMAIL_TYPE,
                quantity=1,
            )
            if not purchases:
                print("[错误] LuckMail 购买邮箱返回为空")
                return None
            purchase = purchases[0]
            email = purchase.email_address
            email_token = purchase.token
            print(f"[*] 购买邮箱: {email}")
            print(f"[*] Token: {email_token[:16]}...")
        except Exception as e:
            print(f"[错误] LuckMail 购买邮箱失败: {e}")
            return None

        # ==========================================
        # 第二步：通过 gRPC 发送邮箱验证码
        # ==========================================
        print(f"[*] 发送邮箱验证码: {email}")
        if not send_email_code(session, email):
            print(f"[-] {email} 发送验证码失败")
            return None

        # ==========================================
        # 第三步：通过 LuckMail SDK 轮询等待验证码
        # （通过已购邮箱 token 读取收件箱）
        # ==========================================
        print(f"[*] 通过 LuckMail 已购邮箱 token 等待验证码...")

        def on_poll(result):
            """每次轮询的回调"""
            status = "有新邮件" if result.has_new_mail else "等待中"
            print(f"  轮询中... 状态: {status}")

        code_result = luckmail_client.user.wait_for_code(
            token=email_token,
            timeout=120,
            interval=3.0,
            on_poll=on_poll,
        )

        verify_code = ""
        if code_result.verification_code:
            # Grok 验证码格式为 XXX-XXX，需要去掉横杠
            raw_code = code_result.verification_code
            verify_code = raw_code.replace("-", "")
            print(f"[*] 收到验证码: {raw_code} -> {verify_code}")
        else:
            print(f"[!] 未收到验证码")
            return None

        # ==========================================
        # 第四步：通过 gRPC 验证邮箱验证码
        # ==========================================
        print(f"[*] 验证邮箱验证码...")
        if not verify_email_code(session, email, verify_code):
            print(f"[-] {email} 验证码无效")
            return None

        # ==========================================
        # 第五步：解决 Turnstile 验证码并提交注册
        # ==========================================
        for attempt in range(3):
            print(f"[*] 解决 Turnstile 验证码 (尝试 {attempt + 1}/3)...")
            token = solve_turnstile(SITE_URL, grok_config["site_key"])

            if not token:
                print(f"[-] {email} Turnstile 验证码失败，重试...")
                continue

            # 构建注册请求
            headers = {
                "user-agent": USER_AGENT,
                "accept": "text/x-component",
                "content-type": "text/plain;charset=UTF-8",
                "origin": SITE_URL,
                "referer": f"{SITE_URL}/sign-up",
                "cookie": f"__cf_bm={session.cookies.get('__cf_bm', '')}",
                "next-router-state-tree": grok_config["state_tree"],
                "next-action": action_id,
            }
            payload = [
                {
                    "emailValidationCode": verify_code,
                    "createUserAndSessionRequest": {
                        "email": email,
                        "givenName": _random_name(),
                        "familyName": _random_name(),
                        "clearTextPassword": password,
                        "tosAcceptedVersion": "$undefined",
                    },
                    "turnstileToken": token,
                    "promptOnDuplicateEmail": True,
                }
            ]

            with post_lock:
                res = session.post(
                    f"{SITE_URL}/sign-up", json=payload, headers=headers, timeout=30
                )

            if res.status_code == 200:
                # 从响应中提取 set-cookie URL
                match = re.search(
                    r'(https://[^" \s]+set-cookie\?q=[^:" \s]+)1:', res.text
                )
                if match:
                    verify_url = match.group(1)
                    session.get(verify_url, allow_redirects=True)
                    sso = session.cookies.get("sso")
                    if sso:
                        result_line = f"{email}:{password}:{sso}"
                        with file_lock:
                            os.makedirs("keys", exist_ok=True)
                            with open("keys/grok.txt", "a") as f:
                                f.write(sso + "\n")
                            with open("keys/accounts.txt", "a") as f:
                                f.write(result_line + "\n")
                            success_count += 1
                            avg = (time.time() - start_time) / success_count
                            print(
                                f"[✓] 注册成功: {email} | SSO: {sso[:15]}... | 平均: {avg:.1f}s"
                            )
                        return result_line

            print(f"[-] {email} 提交失败 (状态码: {res.status_code})")
            time.sleep(3)

        print(f"[-] {email} 3 次尝试均失败，放弃")
        return None


# ==========================================
# 多线程注册工作函数
# ==========================================


def worker_loop(proxy: Optional[str], sleep_min: int, sleep_max: int) -> None:
    """单个线程的无限注册循环"""
    # 错峰启动，防止瞬时并发过高
    time.sleep(random.uniform(0, 5))

    while True:
        try:
            result = run(proxy)
            if not result:
                print("[-] 本次注册失败")
        except Exception as e:
            print(f"[错误] 发生未捕获异常: {e}")

        wait_time = random.randint(sleep_min, sleep_max)
        print(f"[*] 休息 {wait_time} 秒...")
        time.sleep(wait_time)


# ==========================================
# 主入口
# ==========================================


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Grok 自动注册脚本（使用 LuckMail SDK 接码 + YesCaptcha 验证码）"
    )
    parser.add_argument(
        "--proxy", default=None, help="代理地址，如 http://127.0.0.1:7890"
    )
    parser.add_argument("--once", action="store_true", help="只运行一次")
    parser.add_argument(
        "--threads", type=int, default=1, help="并发线程数（默认 1）"
    )
    parser.add_argument(
        "--sleep-min", type=int, default=5, help="循环模式最短等待秒数"
    )
    parser.add_argument(
        "--sleep-max", type=int, default=30, help="循环模式最长等待秒数"
    )
    args = parser.parse_args()

    sleep_min = max(1, args.sleep_min)
    sleep_max = max(sleep_min, args.sleep_max)

    print("=" * 60)
    print("Grok 自动注册脚本（LuckMail + YesCaptcha）")
    print("=" * 60)

    # 初始化：扫描 Grok 注册页面获取动态参数
    proxies = {}
    if args.proxy:
        proxies = {"http": args.proxy, "https": args.proxy}

    if not init_grok_config(proxies or None):
        return

    if args.once:
        # 单次模式
        print(f"\n[{datetime.now().strftime('%H:%M:%S')}] >>> 开始注册 <<<")
        result = run(args.proxy)
        if result:
            print(f"[*] 成功! 结果: {result}")
        else:
            print("[-] 注册失败。")
        return

    # 多线程循环模式
    thread_count = max(1, args.threads)
    print(f"[*] 启动 {thread_count} 个线程...")

    with concurrent.futures.ThreadPoolExecutor(max_workers=thread_count) as executor:
        futures = [
            executor.submit(worker_loop, args.proxy, sleep_min, sleep_max)
            for _ in range(thread_count)
        ]
        try:
            concurrent.futures.wait(futures)
        except KeyboardInterrupt:
            print("\n[!] 收到中断信号，准备退出...")


if __name__ == "__main__":
    main()
