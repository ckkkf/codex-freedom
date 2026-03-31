"""
浏览器客户端：基于 DrissionPage 的真实浏览器自动化
解决 HTTP 请求被风控的问题，使用真实浏览器指纹
"""
import logging
from typing import Optional
from DrissionPage import ChromiumPage, ChromiumOptions

logger = logging.getLogger(__name__)


class BrowserClient:
    """
    浏览器客户端封装
    - 支持代理配置
    - 支持无头/有头模式
    - 自动管理浏览器生命周期
    """
    
    def __init__(self, proxy_url: Optional[str] = None, headless: bool = True):
        """
        初始化浏览器客户端
        
        Args:
            proxy_url: 代理地址，格式: http://user:pass@host:port
            headless: 是否无头模式
        """
        self.proxy_url = proxy_url
        self.headless = headless
        self.page: Optional[ChromiumPage] = None
        self._options: Optional[ChromiumOptions] = None
    
    def _build_options(self) -> ChromiumOptions:
        """构建浏览器配置"""
        options = ChromiumOptions()
        
        # macOS Chrome 路径
        import platform
        if platform.system() == 'Darwin':
            chrome_path = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
            options.set_browser_path(chrome_path)
        
        # 基础配置
        options.set_argument('--no-sandbox')
        options.set_argument('--disable-dev-shm-usage')
        options.set_argument('--disable-blink-features=AutomationControlled')
        options.set_argument('--disable-infobars')
        
        # 语言和时区
        options.set_argument('--lang=en-US')
        
        # 无头模式配置
        # 注意：无头模式可能导致连接不稳定，建议使用有头模式
        if self.headless:
            options.headless(True)
        
        # 增加超时和稳定性配置
        options.set_timeouts(base=30, page_load=60, script=30)
        options.set_retry(times=3, interval=2)
        
        # 代理配置
        if self.proxy_url:
            # 解析代理 URL
            proxy = self._parse_proxy_url(self.proxy_url)
            if proxy:
                options.set_argument(f'--proxy-server={proxy["server"]}')
                if proxy.get("auth"):
                    # DrissionPage 通过扩展处理代理认证
                    pass
        
        # 窗口大小
        options.set_argument('--window-size=1920,1080')
        
        # 禁用 GPU
        options.set_argument('--disable-gpu')
        
        return options
    
    def _parse_proxy_url(self, proxy_url: str) -> Optional[dict]:
        """解析代理 URL"""
        try:
            import re
            # 格式: http://user:pass@host:port 或 http://host:port
            match = re.match(
                r'^(?P<scheme>https?://)?(?:(?P<user>[^:]+):(?P<pass>[^@]+)@)?(?P<host>[^:]+):(?P<port>\d+)$',
                proxy_url.replace('http://', '').replace('https://', '')
            )
            if match:
                groups = match.groupdict()
                server = f"{groups['host']}:{groups['port']}"
                result = {"server": server}
                if groups.get('user') and groups.get('pass'):
                    result["auth"] = {
                        "username": groups['user'],
                        "password": groups['pass']
                    }
                return result
        except Exception as e:
            logger.warning(f"代理 URL 解析失败: {e}")
        return None
    
    def init_browser(self) -> ChromiumPage:
        """初始化并返回浏览器页面"""
        if self.page:
            return self.page
        
        self._options = self._build_options()
        self.page = ChromiumPage(self._options)
        
        # 注入反检测脚本
        self._inject_stealth_scripts()
        
        logger.info("浏览器已启动")
        return self.page
    
    def _inject_stealth_scripts(self):
        """注入反检测脚本"""
        if not self.page:
            return
        
        stealth_js = """
        // 隐藏 webdriver 属性
        Object.defineProperty(navigator, 'webdriver', {
            get: () => undefined
        });
        
        // 修改 plugins
        Object.defineProperty(navigator, 'plugins', {
            get: () => [1, 2, 3, 4, 5]
        });
        
        // 修改 languages
        Object.defineProperty(navigator, 'languages', {
            get: () => ['en-US', 'en']
        });
        
        // 隐藏 Chrome 自动化特征
        window.chrome = {
            runtime: {}
        };
        """
        try:
            self.page.run_js(stealth_js)
        except Exception:
            pass
    
    def close(self):
        """关闭浏览器"""
        if self.page:
            try:
                self.page.quit()
            except Exception:
                pass
            self.page = None
        logger.info("浏览器已关闭")
    
    def __enter__(self):
        return self.init_browser()
    
    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
