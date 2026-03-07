import os
import sys
import time
import uuid
import json
import random
import logging
import asyncio
import argparse
from quart import Quart, request, jsonify
from playwright.async_api import async_playwright


COLORS = {
    'MAGENTA': '\033[35m',
    'BLUE': '\033[34m',
    'GREEN': '\033[32m',
    'YELLOW': '\033[33m',
    'RED': '\033[31m',
    'RESET': '\033[0m',
}


class CustomLogger(logging.Logger):
    @staticmethod
    def format_message(level, color, message):
        timestamp = time.strftime('%H:%M:%S')
        return f"[{timestamp}] [{COLORS.get(color)}{level}{COLORS.get('RESET')}] -> {message}"

    def debug(self, message, *args, **kwargs):
        super().debug(self.format_message('DEBUG', 'MAGENTA', message), *args, **kwargs)

    def info(self, message, *args, **kwargs):
        super().info(self.format_message('INFO', 'BLUE', message), *args, **kwargs)

    def success(self, message, *args, **kwargs):
        super().info(self.format_message('SUCCESS', 'GREEN', message), *args, **kwargs)

    def warning(self, message, *args, **kwargs):
        super().warning(self.format_message('WARNING', 'YELLOW', message), *args, **kwargs)

    def error(self, message, *args, **kwargs):
        super().error(self.format_message('ERROR', 'RED', message), *args, **kwargs)


logging.setLoggerClass(CustomLogger)
logger = logging.getLogger("TurnstileAPIServer")
logger.setLevel(logging.DEBUG)
handler = logging.StreamHandler(sys.stdout)
logger.addHandler(handler)


class TurnstileAPIServer:
    HTML_TEMPLATE = """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Turnstile Solver</title>
        <script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async></script>
        <script>
            async function fetchIP() {
                try {
                    const response = await fetch('https://api64.ipify.org?format=json');
                    const data = await response.json();
                    document.getElementById('ip-display').innerText = `Your IP: ${data.ip}`;
                } catch (error) {
                    console.error('Error fetching IP:', error);
                    document.getElementById('ip-display').innerText = 'Failed to fetch IP';
                }
            }
            window.onload = fetchIP;
        </script>
    </head>
    <body>
        <!-- cf turnstile -->
        <p id="ip-display">Fetching your IP...</p>
    </body>
    </html>
    """

    def __init__(self, headless: bool, useragent: str, debug: bool, browser_type: str, thread: int, proxy_support: bool):
        self.app = Quart(__name__)
        self.debug = debug
        self.browser_type = browser_type
        self.headless = headless
        self.useragent = useragent
        self.thread_count = thread
        self.proxy_support = proxy_support
        self.browser_pool = asyncio.Queue()
        self.tasks = {}  # Store task results
        self.browser_args = [
            '--disable-blink-features=AutomationControlled',
            '--disable-dev-shm-usage',
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-web-security',
            '--disable-features=IsolateOrigins,site-per-process',
            '--disable-site-isolation-trials',
            '--disable-features=BlockInsecurePrivateNetworkRequests',
            '--disable-features=OutOfBlinkCors',
        ]
        if useragent:
            self.browser_args.append(f"--user-agent={useragent}")

        self._setup_routes()

    def _setup_routes(self) -> None:
        """Set up the application routes."""
        self.app.before_serving(self._startup)
        # POST method for task-based system
        self.app.route('/turnstile', methods=['POST'])(self.create_task)
        # GET method for direct solving (simple)
        self.app.route('/turnstile', methods=['GET'])(self.direct_solve_turnstile)
        # GET method for task result
        self.app.route('/turnstile/<task_id>', methods=['GET'])(self.get_task_result)
        # Homepage
        self.app.route('/')(self.index)

    async def _startup(self) -> None:
        """Initialize the browser and page pool on startup."""
        logger.info("Starting browser initialization")
        try:
            await self._initialize_browser()
        except Exception as e:
            logger.error(f"Failed to initialize browser: {str(e)}")
            raise

    async def _initialize_browser(self) -> None:
        """Initialize the browser and create the page pool."""
        try:
            logger.info("Starting Playwright...")
            playwright = await async_playwright().start()
            
            for i in range(self.thread_count):
                logger.info(f"Launching browser {i+1}...")
                browser = await playwright.chromium.launch(
                    headless=self.headless,
                    args=self.browser_args
                )
                await self.browser_pool.put((i+1, browser))
                
                if self.debug:
                    logger.success(f"Browser {i+1} initialized successfully")
                    
            logger.success(f"Browser pool initialized with {self.browser_pool.qsize()} browsers")
        except Exception as e:
            logger.error(f"Browser initialization error: {str(e)}")
            raise

    async def direct_solve_turnstile(self):
        """Directly solve Turnstile using GET parameters (simple version)."""
        url = request.args.get('url')
        sitekey = request.args.get('sitekey')
        action = request.args.get('action')
        cdata = request.args.get('cdata')

        if not url or not sitekey:
            return jsonify({
                "status": "error",
                "error": "Both 'url' and 'sitekey' are required"
            }), 400

        logger.info(f"Direct solve request for {url} with sitekey {sitekey}")

        try:
            result = await self._solve_turnstile(url=url, sitekey=sitekey, action=action, cdata=cdata)

            if result["value"] == "CAPTCHA_FAIL":
                return jsonify({
                    "status": "error",
                    "error": "Failed to solve Turnstile",
                    "elapsed_time": result["elapsed_time"]
                }), 422

            logger.success(f"Direct solve successful in {result['elapsed_time']} seconds")
            
            return jsonify({
                "status": "success",
                "token": result["value"],
                "elapsed_time": result["elapsed_time"],
                "cookies": {cookie['name']: cookie['value'] for cookie in result.get('cookies', [])}
            })

        except Exception as e:
            logger.error(f"Direct solve error: {str(e)}")
            return jsonify({
                "status": "error",
                "error": str(e)
            }), 500

    async def create_task(self):
        """Create a new Turnstile solving task."""
        try:
            data = await request.get_json()
            
            url = data.get('url')
            sitekey = data.get('sitekey')
            action = data.get('action')
            cdata = data.get('cdata')

            if not url or not sitekey:
                return jsonify({
                    "error": "Both 'url' and 'sitekey' are required"
                }), 400

            # Generate unique task ID
            task_id = str(uuid.uuid4())
            
            # Store task as pending
            self.tasks[task_id] = {
                "status": "pending",
                "result": None,
                "created_at": time.time()
            }

            logger.info(f"Task {task_id} created for {url}")

            # Start solving in background
            asyncio.create_task(self._process_task(task_id, url, sitekey, action, cdata))

            # Return accepted response
            return jsonify({
                "task_id": task_id,
                "status": "accepted"
            }), 202

        except Exception as e:
            logger.error(f"Error creating task: {str(e)}")
            return jsonify({"error": str(e)}), 500

    async def get_task_result(self, task_id):
        """Get the result of a task."""
        if task_id not in self.tasks:
            return jsonify({"error": "Task not found"}), 404

        task = self.tasks[task_id]
        
        if task["status"] == "pending" or task["status"] == "processing":
            return jsonify({
                "task_id": task_id,
                "status": "processing"
            }), 202
        
        elif task["status"] == "completed":
            result = task["result"]
            # Clean up old task (optional)
            # del self.tasks[task_id]
            
            if result["value"] == "CAPTCHA_FAIL":
                return jsonify({
                    "task_id": task_id,
                    "status": "error",
                    "error": "Failed to solve Turnstile",
                    "elapsed_time": result["elapsed_time"]
                }), 422
            
            return jsonify({
                "task_id": task_id,
                "status": "completed",
                "result": {
                    "token": result["value"],
                    "elapsed_time": result["elapsed_time"],
                    "cookies": {cookie['name']: cookie['value'] for cookie in result.get('cookies', [])}
                }
            })
        
        elif task["status"] == "failed":
            result = task["result"]
            # del self.tasks[task_id]
            return jsonify({
                "task_id": task_id,
                "status": "error",
                "error": result.get("error", "Unknown error"),
                "elapsed_time": result.get("elapsed_time", 0)
            }), 422

    async def _process_task(self, task_id: str, url: str, sitekey: str, action: str = None, cdata: str = None):
        """Process a Turnstile solving task in background."""
        try:
            self.tasks[task_id]["status"] = "processing"
            result = await self._solve_turnstile(url=url, sitekey=sitekey, action=action, cdata=cdata)
            
            if result["value"] == "CAPTCHA_FAIL":
                self.tasks[task_id]["status"] = "failed"
                self.tasks[task_id]["result"] = {
                    "error": "Failed to solve Turnstile",
                    "elapsed_time": result["elapsed_time"]
                }
                logger.warning(f"Task {task_id} failed after {result['elapsed_time']} seconds")
            else:
                self.tasks[task_id]["status"] = "completed"
                self.tasks[task_id]["result"] = result
                logger.success(f"Task {task_id} completed in {result['elapsed_time']} seconds")
                
        except Exception as e:
            logger.error(f"Task {task_id} failed: {str(e)}")
            self.tasks[task_id]["status"] = "failed"
            self.tasks[task_id]["result"] = {
                "error": str(e),
                "elapsed_time": 0
            }

    async def _solve_turnstile(self, url: str, sitekey: str, action: str = None, cdata: str = None):
        """Solve the Turnstile challenge and capture cookies."""
        proxy = None
        index, browser = await self.browser_pool.get()
        context = None
        start_time = time.time()

        try:
            if self.proxy_support:
                proxy_file_path = os.path.join(os.getcwd(), "proxies.txt")
                with open(proxy_file_path) as proxy_file:
                    proxies = [line.strip() for line in proxy_file if line.strip()]
                proxy = random.choice(proxies) if proxies else None

                if proxy:
                    parts = proxy.split(':')
                    if len(parts) == 3:
                        context = await browser.new_context(proxy={"server": f"{proxy}"})
                    elif len(parts) == 5:
                        proxy_scheme, proxy_ip, proxy_port, proxy_user, proxy_pass = parts
                        context = await browser.new_context(proxy={
                            "server": f"{proxy_scheme}://{proxy_ip}:{proxy_port}",
                            "username": proxy_user,
                            "password": proxy_pass
                        })
                    else:
                        raise ValueError("Invalid proxy format")
                else:
                    context = await browser.new_context()
            else:
                context = await browser.new_context()

            # Set extra headers to avoid detection
            await context.set_extra_http_headers({
                'Accept-Language': 'en-US,en;q=0.9',
                'Accept-Encoding': 'gzip, deflate, br',
                'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
                'Connection': 'keep-alive',
                'Upgrade-Insecure-Requests': '1',
                'Sec-Fetch-Dest': 'document',
                'Sec-Fetch-Mode': 'navigate',
                'Sec-Fetch-Site': 'none',
                'Sec-Fetch-User': '?1',
                'Cache-Control': 'max-age=0',
            })

            # Clear all existing cookies before starting
            await context.clear_cookies()
            if self.debug:
                logger.debug(f"Browser {index}: Cleared all existing cookies before starting")

            page = await context.new_page()

            if self.debug:
                logger.debug(f"Browser {index}: Starting Turnstile solve for URL: {url} with Sitekey: {sitekey} | Proxy: {proxy}")

            url_with_slash = url + "/" if not url.endswith("/") else url
            turnstile_div = f'<div class="cf-turnstile" style="background: white;" data-sitekey="{sitekey}"' \
                            + (f' data-action="{action}"' if action else '') \
                            + (f' data-cdata="{cdata}"' if cdata else '') + '></div>'
            page_data = self.HTML_TEMPLATE.replace("<!-- cf turnstile -->", turnstile_div)

            await page.route(url_with_slash, lambda route: route.fulfill(body=page_data, status=200))
            
            # Add random delay to mimic human behavior
            await asyncio.sleep(random.uniform(1, 3))
            
            await page.goto(url_with_slash, wait_until='networkidle')

            # Wait for Turnstile to load
            await page.wait_for_selector('.cf-turnstile', timeout=10000)
            
            result = {
                "value": "CAPTCHA_FAIL",
                "elapsed_time": 0,
                "cookies": []
            }

            # Strategy 1: Click on the turnstile
            try:
                await page.locator('.cf-turnstile').click(timeout=5000)
                await asyncio.sleep(2)
            except:
                pass

            # Strategy 2: Try to find and click iframe
            try:
                frame = page.frame_locator('iframe[src*="challenges.cloudflare.com"]')
                await frame.locator('input[type="checkbox"]').click(timeout=5000)
                await asyncio.sleep(2)
            except:
                pass

            # Wait for response
            for attempt in range(20):
                try:
                    turnstile_check = await page.input_value("[name=cf-turnstile-response]", timeout=3000)
                    if turnstile_check and turnstile_check != "":
                        elapsed_time = round(time.time() - start_time, 3)

                        # Capture all cookies
                        await page.goto(url, wait_until="domcontentloaded")
                        cookies = await context.cookies()

                        logger.success(
                            f"Browser {index}: Successfully solved captcha - "
                            f"{turnstile_check[:20]}... "
                            f"in {elapsed_time} Seconds"
                        )

                        result = {
                            "value": turnstile_check,
                            "elapsed_time": elapsed_time,
                            "cookies": cookies
                        }
                        break
                    else:
                        if self.debug:
                            logger.debug(f"Browser {index}: Attempt {attempt + 1} - Waiting...")
                        
                        # Try clicking again if no response
                        if attempt % 4 == 0:
                            try:
                                await page.locator('.cf-turnstile').click(timeout=2000)
                            except:
                                pass
                        
                        await asyncio.sleep(1)
                        
                except Exception:
                    await asyncio.sleep(1)

            if result["value"] == "CAPTCHA_FAIL":
                elapsed_time = round(time.time() - start_time, 3)
                result["elapsed_time"] = elapsed_time
                if self.debug:
                    logger.error(f"Browser {index}: Failed after {elapsed_time} Seconds")

            return result

        except Exception as e:
            elapsed_time = round(time.time() - start_time, 3)
            logger.error(f"Browser {index}: Error: {str(e)}")
            return {
                "value": "CAPTCHA_FAIL",
                "elapsed_time": elapsed_time,
                "cookies": []
            }

        finally:
            try:
                if context:
                    await context.clear_cookies()
                    await context.close()
            except Exception as e:
                logger.error(f"Browser {index}: Close error: {str(e)}")
            finally:
                await self.browser_pool.put((index, browser))

    @staticmethod
    async def index():
        """Serve the API documentation page."""
        return """
            <!DOCTYPE html>
            <html lang="en">
            <head>
                <meta charset="UTF-8">
                <meta name="viewport" content="width=device-width, initial-scale=1.0">
                <title>Turnstile Solver API - Dual Mode</title>
                <script src="https://cdn.tailwindcss.com"></script>
            </head>
            <body class="bg-gray-900 text-gray-200 min-h-screen">
                <div class="container mx-auto px-4 py-8">
                    <div class="bg-gray-800 p-8 rounded-lg shadow-md max-w-4xl mx-auto border border-green-500">
                        <h1 class="text-3xl font-bold mb-6 text-center text-green-500">🔄 Turnstile Solver API - Dual Mode</h1>
                        
                        <div class="bg-green-900 border-l-4 border-green-600 p-4 mb-6">
                            <p class="text-green-200">✅ Supports BOTH Simple GET and Task-based POST methods!</p>
                        </div>

                        <h2 class="text-xl font-bold mb-4 text-green-400">Option 1: Simple Mode (GET)</h2>
                        <div class="bg-gray-700 p-4 rounded-lg mb-6">
                            <p class="font-semibold mb-2 text-green-400">Endpoint:</p>
                            <code class="text-sm break-all text-green-300">GET /turnstile?url=URL&sitekey=SITEKEY</code>
                            
                            <p class="font-semibold mb-2 mt-4 text-green-400">Example:</p>
                            <code class="text-sm break-all text-green-300">/turnstile?url=https://example.com&sitekey=0x4AAAAAAAJpP4jRzOq7qLZx</code>
                            
                            <p class="font-semibold mb-2 mt-4 text-green-400">Response:</p>
                            <pre class="text-xs bg-gray-900 p-3 rounded text-green-300">{
  "status": "success",
  "token": "0x4AAAAAAA...",
  "elapsed_time": 5.23,
  "cookies": {}
}</pre>
                        </div>

                        <h2 class="text-xl font-bold mb-4 text-green-400">Option 2: Task-Based Mode (POST) - More Reliable</h2>
                        <div class="bg-gray-700 p-4 rounded-lg mb-6">
                            <p class="font-semibold mb-2 text-green-400">Submit Task:</p>
                            <code class="text-sm break-all text-green-300">POST /turnstile</code>
                            <pre class="text-xs bg-gray-900 p-3 rounded text-green-300 mt-2">{
  "url": "https://example.com",
  "sitekey": "0x4AAAAAAA..."
}</pre>
                            
                            <p class="font-semibold mb-2 mt-4 text-green-400">Response:</p>
                            <pre class="text-xs bg-gray-900 p-3 rounded text-green-300">{
  "task_id": "061579ea-7974-4475-a29d-950d036ca912",
  "status": "accepted"
}</pre>
                            
                            <p class="font-semibold mb-2 mt-4 text-green-400">Get Result:</p>
                            <code class="text-sm break-all text-green-300">GET /turnstile/{task_id}</code>
                        </div>

                        <div class="bg-gray-900 border-l-4 border-green-600 p-4">
                            <p class="text-gray-300 font-semibold">Tips:</p>
                            <ul class="list-disc pl-6 mt-2 text-gray-400 text-sm">
                                <li class="mb-2">Use <span class="text-green-400">GET</span> for quick, simple tests</li>
                                <li class="mb-2">Use <span class="text-green-400">POST + task_id</span> for production (no timeouts)</li>
                                <li>Both methods use the same powerful solving engine</li>
                            </ul>
                        </div>
                    </div>
                </div>
            </body>
            </html>
        """


def parse_args():
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(description="Turnstile API Server - Dual Mode")
    
    parser.add_argument('--headless', type=bool, default=True, help='Run browser in headless mode')
    parser.add_argument('--useragent', type=str, default="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36", help='Custom User-Agent')
    parser.add_argument('--debug', type=bool, default=False, help='Enable debug mode')
    parser.add_argument('--browser_type', type=str, default='chromium', help='Browser type')
    parser.add_argument('--thread', type=int, default=2, help='Number of browser threads')
    parser.add_argument('--proxy', type=bool, default=False, help='Enable proxy support')
    parser.add_argument('--host', type=str, default='0.0.0.0', help='Host to bind to')
    parser.add_argument('--port', type=int, default=10000, help='Port to bind to')
    return parser.parse_args()


def create_app(headless: bool, useragent: str, debug: bool, browser_type: str, thread: int, proxy_support: bool) -> Quart:
    server = TurnstileAPIServer(
        headless=headless, 
        useragent=useragent, 
        debug=debug, 
        browser_type=browser_type, 
        thread=thread, 
        proxy_support=proxy_support
    )
    return server.app


if __name__ == '__main__':
    args = parse_args()
    browser_types = ['chromium']
    
    if args.browser_type not in browser_types:
        logger.error(f"Unknown browser type: {args.browser_type}")
    else:
        app = create_app(
            headless=args.headless, 
            useragent=args.useragent,
            debug=args.debug, 
            browser_type=args.browser_type, 
            thread=args.thread, 
            proxy_support=args.proxy
        )
        app.run(host=args.host, port=args.port)