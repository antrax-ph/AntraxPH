import os
import sys
import time
import json
import random
import logging
import asyncio
import argparse
from typing import Optional, Dict, Any, List, Tuple
from urllib.parse import urlparse
from datetime import datetime

from quart import Quart, request, jsonify
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
import aiohttp
from fake_useragent import UserAgent

# Configuration
COLORS = {
    'MAGENTA': '\033[35m',
    'BLUE': '\033[34m',
    'GREEN': '\033[32m',
    'YELLOW': '\033[33m',
    'RED': '\033[31m',
    'RESET': '\033[0m',
}

class CustomLogger(logging.Logger):
    """Custom logger with colored output"""
    def _format_message(self, level: str, color: str, message: str) -> str:
        timestamp = datetime.now().strftime('%H:%M:%S')
        return f"[{timestamp}] [{COLORS.get(color)}{level}{COLORS.get('RESET')}] {message}"

    def debug(self, message: str, *args, **kwargs):
        super().debug(self._format_message('DEBUG', 'MAGENTA', message), *args, **kwargs)

    def info(self, message: str, *args, **kwargs):
        super().info(self._format_message('INFO', 'BLUE', message), *args, **kwargs)

    def success(self, message: str, *args, **kwargs):
        super().info(self._format_message('SUCCESS', 'GREEN', message), *args, **kwargs)

    def warning(self, message: str, *args, **kwargs):
        super().warning(self._format_message('WARNING', 'YELLOW', message), *args, **kwargs)

    def error(self, message: str, *args, **kwargs):
        super().error(self._format_message('ERROR', 'RED', message), *args, **kwargs)

# Setup logging
logging.setLoggerClass(CustomLogger)
logger = logging.getLogger("TurnstileSolver")
logger.setLevel(logging.DEBUG)
handler = logging.StreamHandler(sys.stdout)
logger.addHandler(handler)

class ProxyManager:
    """Manages proxy rotation and validation"""
    
    def __init__(self, proxy_file: str = "proxies.txt"):
        self.proxy_file = proxy_file
        self.proxies: List[Dict[str, str]] = []
        self.load_proxies()
    
    def load_proxies(self) -> None:
        """Load proxies from file"""
        if not os.path.exists(self.proxy_file):
            logger.warning(f"Proxy file {self.proxy_file} not found. Running without proxies.")
            return
        
        try:
            with open(self.proxy_file, 'r') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#'):
                        proxy = self.parse_proxy_string(line)
                        if proxy:
                            self.proxies.append(proxy)
            
            logger.success(f"Loaded {len(self.proxies)} proxies")
        except Exception as e:
            logger.error(f"Error loading proxies: {e}")
    
    def parse_proxy_string(self, proxy_str: str) -> Optional[Dict[str, str]]:
        """Parse different proxy formats"""
        parts = proxy_str.split(':')
        
        try:
            # Format: protocol:host:port
            if len(parts) == 3:
                return {
                    'server': f"{parts[0]}://{parts[1]}:{parts[2]}"
                }
            # Format: protocol:host:port:username:password
            elif len(parts) == 5:
                return {
                    'server': f"{parts[0]}://{parts[1]}:{parts[2]}",
                    'username': parts[3],
                    'password': parts[4]
                }
            # Format: host:port
            elif len(parts) == 2:
                return {
                    'server': f"http://{parts[0]}:{parts[1]}"
                }
            # Format: host:port:username:password
            elif len(parts) == 4:
                return {
                    'server': f"http://{parts[0]}:{parts[1]}",
                    'username': parts[2],
                    'password': parts[3]
                }
            else:
                logger.warning(f"Invalid proxy format: {proxy_str}")
                return None
        except Exception as e:
            logger.warning(f"Error parsing proxy {proxy_str}: {e}")
            return None
    
    def get_random_proxy(self) -> Optional[Dict[str, str]]:
        """Get a random proxy from the pool"""
        return random.choice(self.proxies) if self.proxies else None

class BrowserManager:
    """Manages browser instances and contexts"""
    
    def __init__(self, browser_type: str = 'chromium', headless: bool = False, 
                 useragent: Optional[str] = None, proxy_manager: Optional[ProxyManager] = None):
        self.browser_type = browser_type
        self.headless = headless
        self.useragent = useragent
        self.proxy_manager = proxy_manager
        self.playwright = None
        self.browsers: List[Browser] = []
        self.browser_queue: asyncio.Queue = asyncio.Queue()
        self.ua = UserAgent()
    
    async def initialize(self, count: int = 1) -> None:
        """Initialize browser instances"""
        self.playwright = await async_playwright().start()
        
        browser_launchers = {
            'chromium': self.playwright.chromium,
            'chrome': self.playwright.chromium,
            'msedge': self.playwright.chromium,
            'firefox': self.playwright.firefox,
            'webkit': self.playwright.webkit
        }
        
        if self.browser_type not in browser_launchers:
            raise ValueError(f"Unsupported browser type: {self.browser_type}")
        
        launcher = browser_launchers[self.browser_type]
        
        for i in range(count):
            try:
                browser_args = []
                
                # Set user agent if provided
                if self.useragent:
                    browser_args.append(f'--user-agent={self.useragent}')
                
                # Additional stealth arguments
                if not self.headless:
                    browser_args.extend([
                        '--disable-blink-features=AutomationControlled',
                        '--disable-automation',
                        '--no-sandbox',
                        '--disable-web-security',
                        '--disable-features=IsolateOrigins,site-per-process',
                        '--disable-site-isolation-trials'
                    ])
                
                browser = await launcher.launch(
                    headless=self.headless,
                    args=browser_args
                )
                
                self.browsers.append(browser)
                await self.browser_queue.put((i + 1, browser))
                logger.success(f"Browser {i + 1} initialized successfully")
                
            except Exception as e:
                logger.error(f"Failed to initialize browser {i + 1}: {e}")
        
        logger.success(f"Browser pool initialized with {self.browser_queue.qsize()} browsers")
    
    async def get_browser(self) -> Tuple[int, Browser]:
        """Get a browser from the pool"""
        return await self.browser_queue.get()
    
    async def return_browser(self, index: int, browser: Browser) -> None:
        """Return a browser to the pool"""
        await self.browser_queue.put((index, browser))
    
    async def create_context(self, browser: Browser, use_proxy: bool = False) -> BrowserContext:
        """Create a new browser context with optional proxy"""
        context_options = {
            'viewport': {'width': 1920, 'height': 1080},
            'user_agent': self.useragent or self.ua.random,
            'locale': 'en-US',
            'timezone_id': 'America/New_York',
            'permissions': ['geolocation'],
            'device_scale_factor': 1,
        }
        
        # Add proxy if requested
        if use_proxy and self.proxy_manager:
            proxy = self.proxy_manager.get_random_proxy()
            if proxy:
                context_options['proxy'] = proxy
                logger.debug(f"Using proxy: {proxy.get('server')}")
        
        return await browser.new_context(**context_options)
    
    async def close_all(self) -> None:
        """Close all browser instances"""
        for browser in self.browsers:
            await browser.close()
        
        if self.playwright:
            await self.playwright.stop()

class TurnstileSolver:
    """Main Turnstile solver implementation"""
    
    HTML_TEMPLATE = """
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>
        <style>
            body {{
                margin: 0;
                padding: 20px;
                display: flex;
                justify-content: center;
                align-items: center;
                min-height: 100vh;
                background: #f5f5f5;
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            }}
            .container {{
                background: white;
                padding: 30px;
                border-radius: 10px;
                box-shadow: 0 2px 10px rgba(0,0,0,0.1);
                text-align: center;
            }}
            .cf-turnstile {{
                margin: 20px auto;
                display: inline-block;
            }}
            #status {{
                margin-top: 20px;
                padding: 10px;
                border-radius: 5px;
                font-size: 14px;
            }}
            .loading {{
                color: #666;
            }}
            .success {{
                background: #d4edda;
                color: #155724;
            }}
            .error {{
                background: #f8d7da;
                color: #721c24;
            }}
        </style>
    </head>
    <body>
        <div class="container">
            <h2>Turnstile Verification</h2>
            <div class="cf-turnstile" data-sitekey="{sitekey}" {action_attr} {cdata_attr}></div>
            <div id="status" class="loading">Initializing Turnstile...</div>
        </div>
        
        <script>
            // Monitor Turnstile events
            window.addEventListener('turnstile-ready', function() {{
                document.getElementById('status').textContent = 'Turnstile loaded, please complete the challenge...';
            }});
            
            window.addEventListener('turnstile-success', function(e) {{
                document.getElementById('status').className = 'success';
                document.getElementById('status').textContent = 'Verification successful!';
            }});
            
            window.addEventListener('turnstile-error', function(e) {{
                document.getElementById('status').className = 'error';
                document.getElementById('status').textContent = 'Verification failed: ' + (e.detail || 'Unknown error');
            }});
            
            // Check for token periodically
            function checkToken() {{
                const tokenInput = document.querySelector('[name="cf-turnstile-response"]');
                if (tokenInput && tokenInput.value) {{
                    document.getElementById('status').className = 'success';
                    document.getElementById('status').textContent = 'Token generated successfully!';
                }}
            }}
            setInterval(checkToken, 500);
        </script>
    </body>
    </html>
    """
    
    def __init__(self, browser_manager: BrowserManager, debug: bool = False):
        self.browser_manager = browser_manager
        self.debug = debug
    
    async def solve(self, url: str, sitekey: str, action: Optional[str] = None, 
                    cdata: Optional[str] = None, use_proxy: bool = False) -> Dict[str, Any]:
        """Solve Turnstile challenge"""
        start_time = time.time()
        index, browser = await self.browser_manager.get_browser()
        context = None
        page = None
        
        try:
            # Create context
            context = await self.browser_manager.create_context(browser, use_proxy)
            page = await context.new_page()
            
            # Clear cookies
            await context.clear_cookies()
            
            if self.debug:
                logger.debug(f"Browser {index}: Solving Turnstile for {url}")
            
            # Prepare the page content
            action_attr = f'data-action="{action}"' if action else ''
            cdata_attr = f'data-cdata="{cdata}"' if cdata else ''
            
            page_content = self.HTML_TEMPLATE.format(
                sitekey=sitekey,
                action_attr=action_attr,
                cdata_attr=cdata_attr
            )
            
            # Navigate to the page
            parsed_url = urlparse(url)
            base_url = f"{parsed_url.scheme}://{parsed_url.netloc}"
            
            # Intercept and modify the page
            await page.route("**/*", lambda route: route.continue_())
            
            # Set up route for the main page
            await page.route(base_url, lambda route: route.fulfill(
                body=page_content,
                status=200,
                headers={'Content-Type': 'text/html'}
            ))
            
            # Navigate to the page
            response = await page.goto(base_url, wait_until='networkidle', timeout=30000)
            
            if not response:
                raise Exception("Failed to load page")
            
            # Wait for Turnstile to initialize
            await asyncio.sleep(2)
            
            # Try to interact with Turnstile
            max_attempts = 30
            for attempt in range(max_attempts):
                try:
                    # Check if token is generated
                    token = await page.input_value('[name="cf-turnstile-response"]', timeout=1000)
                    
                    if token and token != "":
                        elapsed_time = round(time.time() - start_time, 3)
                        
                        # Navigate to original URL to capture cookies
                        await page.goto(url, wait_until='domcontentloaded', timeout=10000)
                        await asyncio.sleep(1)
                        
                        # Get cookies
                        cookies = await context.cookies()
                        
                        logger.success(
                            f"Browser {index}: Solved in {elapsed_time}s - Token: {token[:20]}..."
                        )
                        
                        return {
                            'success': True,
                            'token': token,
                            'elapsed_time': elapsed_time,
                            'cookies': cookies,
                            'user_agent': await page.evaluate('navigator.userAgent')
                        }
                    
                    # Click on Turnstile if no token yet
                    turnstile_frame = page.frame_locator('iframe[src*="challenges.cloudflare.com"]').first
                    if turnstile_frame:
                        checkbox = turnstile_frame.locator('input[type="checkbox"]').first
                        if await checkbox.count() > 0:
                            await checkbox.click(timeout=1000)
                            logger.debug(f"Browser {index}: Clicked Turnstile checkbox")
                    
                    await asyncio.sleep(1)
                    
                except Exception as e:
                    if self.debug:
                        logger.debug(f"Browser {index}: Attempt {attempt + 1} - {str(e)}")
                    await asyncio.sleep(1)
            
            # Timeout reached
            elapsed_time = round(time.time() - start_time, 3)
            logger.error(f"Browser {index}: Failed to solve in {elapsed_time}s")
            
            return {
                'success': False,
                'error': 'Timeout reached',
                'elapsed_time': elapsed_time,
                'cookies': []
            }
            
        except Exception as e:
            elapsed_time = round(time.time() - start_time, 3)
            logger.error(f"Browser {index}: Error - {str(e)}")
            
            return {
                'success': False,
                'error': str(e),
                'elapsed_time': elapsed_time,
                'cookies': []
            }
            
        finally:
            # Clean up
            if page:
                await page.close()
            if context:
                await context.close()
            
            await self.browser_manager.return_browser(index, browser)

class TurnstileAPI:
    """Quart API server for Turnstile solving"""
    
    def __init__(self, host: str = '127.0.0.1', port: int = 5000, 
                 browser_type: str = 'chromium', headless: bool = False,
                 useragent: Optional[str] = None, thread_count: int = 1,
                 proxy_support: bool = False, debug: bool = False):
        
        self.host = host
        self.port = port
        self.debug = debug
        self.proxy_support = proxy_support
        
        # Initialize components
        self.proxy_manager = ProxyManager() if proxy_support else None
        self.browser_manager = BrowserManager(
            browser_type=browser_type,
            headless=headless,
            useragent=useragent,
            proxy_manager=self.proxy_manager
        )
        self.solver = TurnstileSolver(self.browser_manager, debug)
        self.thread_count = thread_count
        
        # Create Quart app
        self.app = Quart(__name__)
        self._setup_routes()
    
    def _setup_routes(self) -> None:
        """Setup API routes"""
        self.app.before_serving(self._startup)
        self.app.route('/', methods=['GET'])(self.index)
        self.app.route('/health', methods=['GET'])(self.health)
        self.app.route('/solve', methods=['GET', 'POST'])(self.solve_endpoint)
        self.app.route('/stats', methods=['GET'])(self.stats)
    
    async def _startup(self) -> None:
        """Initialize on startup"""
        logger.info("Starting Turnstile API Server...")
        await self.browser_manager.initialize(self.thread_count)
        logger.success(f"Server ready on http://{self.host}:{self.port}")
    
    async def _shutdown(self) -> None:
        """Cleanup on shutdown"""
        logger.info("Shutting down...")
        await self.browser_manager.close_all()
    
    async def index(self):
        """Home page"""
        return """
        <!DOCTYPE html>
        <html>
        <head>
            <title>Turnstile Solver API</title>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <script src="https://cdn.tailwindcss.com"></script>
        </head>
        <body class="bg-gray-900 text-gray-200 min-h-screen">
            <div class="container mx-auto px-4 py-8">
                <div class="max-w-4xl mx-auto">
                    <div class="bg-gray-800 rounded-lg shadow-xl p-6 mb-8">
                        <h1 class="text-3xl font-bold text-center mb-2">🛡️ Turnstile Solver API</h1>
                        <p class="text-gray-400 text-center mb-6">Cloudflare Turnstile solving service</p>
                        
                        <div class="grid md:grid-cols-2 gap-6">
                            <div class="bg-gray-700 p-4 rounded-lg">
                                <h2 class="text-xl font-semibold mb-3 text-blue-400">GET /solve</h2>
                                <p class="text-sm text-gray-300 mb-2">Query parameters:</p>
                                <ul class="space-y-1 text-sm">
                                    <li><span class="text-yellow-400">url</span> - Target URL (required)</li>
                                    <li><span class="text-yellow-400">sitekey</span> - Turnstile sitekey (required)</li>
                                    <li><span class="text-yellow-400">action</span> - Optional action parameter</li>
                                    <li><span class="text-yellow-400">cdata</span> - Optional cdata parameter</li>
                                    <li><span class="text-yellow-400">proxy</span> - Use proxy (true/false)</li>
                                </ul>
                            </div>
                            
                            <div class="bg-gray-700 p-4 rounded-lg">
                                <h2 class="text-xl font-semibold mb-3 text-green-400">POST /solve</h2>
                                <p class="text-sm text-gray-300 mb-2">JSON body:</p>
                                <pre class="bg-gray-900 p-2 rounded text-xs">
{
    "url": "https://example.com",
    "sitekey": "0x4AAAAAA...",
    "action": "login",
    "cdata": "custom-data",
    "use_proxy": false
}
                                </pre>
                            </div>
                        </div>
                        
                        <div class="mt-6 bg-gray-700 p-4 rounded-lg">
                            <h2 class="text-xl font-semibold mb-3 text-purple-400">Example Usage</h2>
                            <pre class="bg-gray-900 p-3 rounded text-sm overflow-x-auto">
# GET request
curl "http://{host}:{port}/solve?url=https://example.com&sitekey=0x4AAAAAAA..."

# POST request
curl -X POST "http://{host}:{port}/solve" \\
     -H "Content-Type: application/json" \\
     -d '{{"url": "https://example.com", "sitekey": "0x4AAAAAAA..."}}'
                            </pre>
                        </div>
                        
                        <div class="mt-6 text-center text-sm text-gray-500">
                            <p>Other endpoints: <a href="/health" class="text-blue-400 hover:underline">/health</a> | <a href="/stats" class="text-blue-400 hover:underline">/stats</a></p>
                        </div>
                    </div>
                </div>
            </div>
        </body>
        </html>
        """.replace("{host}", self.host).replace("{port}", str(self.port))
    
    async def health(self):
        """Health check endpoint"""
        return jsonify({
            'status': 'healthy',
            'timestamp': datetime.now().isoformat(),
            'browsers_available': self.browser_manager.browser_queue.qsize(),
            'proxy_support': self.proxy_support
        })
    
    async def stats(self):
        """Statistics endpoint"""
        return jsonify({
            'browsers': {
                'total': len(self.browser_manager.browsers),
                'available': self.browser_manager.browser_queue.qsize(),
                'type': self.browser_manager.browser_type,
                'headless': self.browser_manager.headless
            },
            'proxy': {
                'enabled': self.proxy_support,
                'available': len(self.proxy_manager.proxies) if self.proxy_manager else 0
            },
            'debug': self.debug
        })
    
    async def solve_endpoint(self):
        """Main solving endpoint"""
        # Parse request
        if request.method == 'GET':
            url = request.args.get('url')
            sitekey = request.args.get('sitekey')
            action = request.args.get('action')
            cdata = request.args.get('cdata')
            use_proxy = request.args.get('proxy', '').lower() == 'true'
        else:
            data = await request.get_json()
            url = data.get('url')
            sitekey = data.get('sitekey')
            action = data.get('action')
            cdata = data.get('cdata')
            use_proxy = data.get('use_proxy', False)
        
        # Validate
        if not url or not sitekey:
            return jsonify({
                'success': False,
                'error': 'Missing required parameters: url and sitekey'
            }), 400
        
        try:
            # Solve Turnstile
            result = await self.solver.solve(
                url=url,
                sitekey=sitekey,
                action=action,
                cdata=cdata,
                use_proxy=use_proxy and self.proxy_support
            )
            
            if result['success']:
                # Create response with token
                response = jsonify({
                    'success': True,
                    'token': result['token'],
                    'elapsed_time': result['elapsed_time'],
                    'user_agent': result.get('user_agent'),
                    'cookies': {
                        cookie['name']: cookie['value'] 
                        for cookie in result.get('cookies', [])
                    }
                })
                
                # Add token header
                response.headers['X-Turnstile-Token'] = result['token']
                
                # Set cookies
                for cookie in result.get('cookies', []):
                    response.set_cookie(
                        key=cookie['name'],
                        value=cookie['value'],
                        domain=cookie.get('domain'),
                        path=cookie.get('path', '/'),
                        expires=cookie.get('expires'),
                        secure=cookie.get('secure', True),
                        httponly=cookie.get('httpOnly', True),
                        samesite='Lax'
                    )
                
                return response
            else:
                return jsonify({
                    'success': False,
                    'error': result.get('error', 'Unknown error'),
                    'elapsed_time': result.get('elapsed_time')
                }), 422
                
        except Exception as e:
            logger.error(f"Endpoint error: {e}")
            return jsonify({
                'success': False,
                'error': str(e)
            }), 500
    
    def run(self):
        """Run the API server"""
        self.app.run(host=self.host, port=self.port, debug=self.debug)

def parse_args():
    """Parse command line arguments"""
    parser = argparse.ArgumentParser(description='Turnstile Solver API Server')
    
    parser.add_argument('--host', type=str, default='127.0.0.1',
                       help='Host to bind to (default: 127.0.0.1)')
    parser.add_argument('--port', type=int, default=5000,
                       help='Port to bind to (default: 5000)')
    parser.add_argument('--browser', type=str, default='chromium',
                       choices=['chromium', 'chrome', 'firefox', 'webkit'],
                       help='Browser type (default: chromium)')
    parser.add_argument('--headless', action='store_true',
                       help='Run browser in headless mode')
    parser.add_argument('--useragent', type=str,
                       help='Custom user agent string')
    parser.add_argument('--threads', type=int, default=5,
                       help='Number of browser threads (default: 5)')
    parser.add_argument('--proxy', action='store_true',
                       help='Enable proxy support')
    parser.add_argument('--proxy-file', type=str, default='proxies.txt',
                       help='Proxy file path (default: proxies.txt)')
    parser.add_argument('--debug', action='store_true',
                       help='Enable debug mode')
    
    return parser.parse_args()

def main():
    """Main entry point"""
    args = parse_args()
    
    # Validate headless mode
    if args.headless and not args.useragent and args.browser != 'firefox':
        logger.error("Headless mode requires a user agent or Firefox browser")
        sys.exit(1)
    
    # Create and run API server
    api = TurnstileAPI(
        host=args.host,
        port=args.port,
        browser_type=args.browser,
        headless=args.headless,
        useragent=args.useragent,
        thread_count=args.threads,
        proxy_support=args.proxy,
        debug=args.debug
    )
    
    try:
        api.run()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
    except Exception as e:
        logger.error(f"Fatal error: {e}")
        sys.exit(1)

if __name__ == '__main__':
    main()