import os
import sys
import time
import uuid
import random
import logging
import asyncio
from typing import Optional
import argparse
from quart import Quart, request, jsonify
from playwright.async_api import async_playwright
import aiosqlite
import json
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from rich.align import Align
from rich import box

# ================== DATABASE FUNCTIONS ==================
DB_PATH = "results.db"

PRAGMA_SETTINGS = [
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL", 
    "PRAGMA cache_size=10000",
    "PRAGMA temp_store=MEMORY",
    "PRAGMA busy_timeout=30000"
]

async def _apply_pragma_settings(db):
    for pragma in PRAGMA_SETTINGS:
        await db.execute(pragma)

async def init_db():
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await _apply_pragma_settings(db)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS results (
                    task_id TEXT PRIMARY KEY,
                    type TEXT NOT NULL,
                    data TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            await db.commit()
            logging.getLogger("TurnstileAPIServer").info(f"Database initialized: {DB_PATH}")
    except Exception as e:
        logging.getLogger("TurnstileAPIServer").error(f"Database error: {e}")
        raise

async def save_result(task_id: str, task_type: str, data: dict):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await _apply_pragma_settings(db)
            data_json = json.dumps(data)
            await db.execute(
                "REPLACE INTO results (task_id, type, data) VALUES (?, ?, ?)",
                (task_id, task_type, data_json)
            )
            await db.commit()
    except Exception as e:
        logging.getLogger("TurnstileAPIServer").error(f"Error saving: {e}")

async def load_result(task_id: str):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await _apply_pragma_settings(db)
            async with db.execute("SELECT data FROM results WHERE task_id = ?", (task_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    return json.loads(row[0])
        return None
    except Exception as e:
        logging.getLogger("TurnstileAPIServer").error(f"Error loading: {e}")
        return None

async def cleanup_old_results(days_old: int = 1):
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await _apply_pragma_settings(db)
            async with db.execute(
                f"DELETE FROM results WHERE created_at < datetime('now', '-{days_old} days')"
            ) as cursor:
                deleted = cursor.rowcount
                await db.commit()
                return deleted
    except Exception as e:
        logging.getLogger("TurnstileAPIServer").error(f"Error cleaning: {e}")
        return 0

# ================== BROWSER CONFIG ==================
class BrowserConfig:
    SEC_CH_UA_CONFIGS = {
        "chrome": {
            "139": "\"Not;A=Brand\";v=\"99\", \"Google Chrome\";v=\"139\", \"Chromium\";v=\"139\"",
            "138": "\"Not)A;Brand\";v=\"8\", \"Chromium\";v=\"138\", \"Google Chrome\";v=\"138\"",
            "137": "\"Google Chrome\";v=\"137\", \"Chromium\";v=\"137\", \"Not/A)Brand\";v=\"24\"",
        },
        "edge": {
            "139": "\"Not;A=Brand\";v=\"99\", \"Microsoft Edge\";v=\"139\", \"Chromium\";v=\"139\"",
            "138": "\"Not)A;Brand\";v=\"8\", \"Chromium\";v=\"138\", \"Microsoft Edge\";v=\"138\"",
            "137": "\"Microsoft Edge\";v=\"137\", \"Chromium\";v=\"137\", \"Not/A)Brand\";v=\"24\"",
        }
    }
    
    USER_AGENT_CONFIGS = {
        "chrome": {
            "139": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36",
            "138": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36",
            "137": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
        },
        "edge": {
            "139": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36 Edg/139.0.0.0",
            "138": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36 Edg/138.0.0.0",
            "137": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36 Edg/137.0.0.0",
        }
    }
    
    def __init__(self):
        self.available_browsers = list(self.USER_AGENT_CONFIGS.keys())
    
    def get_random_browser_config(self, browser_type=None):
        if browser_type in ['chrome', 'chromium', 'msedge']:
            chromium_browsers = ['chrome', 'edge']
            browser = random.choice(chromium_browsers)
        else:
            browser = random.choice(self.available_browsers)
            
        versions = list(self.USER_AGENT_CONFIGS[browser].keys())
        version = random.choice(versions)
        
        user_agent = self.USER_AGENT_CONFIGS[browser][version]
        sec_ch_ua = self.SEC_CH_UA_CONFIGS.get(browser, {}).get(version, "")
            
        return browser, version, user_agent, sec_ch_ua
    
    def get_browser_config(self, browser: str, version: str):
        try:
            user_agent = self.USER_AGENT_CONFIGS[browser][version]
            sec_ch_ua = self.SEC_CH_UA_CONFIGS.get(browser, {}).get(version, "")
            return user_agent, sec_ch_ua
        except KeyError:
            return None

browser_config = BrowserConfig()

# ================== LOGGER ==================
COLORS = {
    'MAGENTA': '\033[35m', 'BLUE': '\033[34m', 'GREEN': '\033[32m',
    'YELLOW': '\033[33m', 'RED': '\033[31m', 'RESET': '\033[0m',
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
logger: CustomLogger = logging.getLogger("TurnstileAPIServer")
logger.setLevel(logging.DEBUG)
handler = logging.StreamHandler(sys.stdout)
logger.addHandler(handler)

# ================== MAIN SERVER ==================
class TurnstileAPIServer:
    def __init__(self, headless: bool, useragent: Optional[str], debug: bool, browser_type: str, thread: int, proxy_support: bool, use_random_config: bool = False, browser_name: Optional[str] = None, browser_version: Optional[str] = None):
        self.app = Quart(__name__)
        self.debug = debug
        self.browser_type = browser_type
        self.headless = headless
        self.thread_count = thread
        self.proxy_support = proxy_support
        self.browser_pool = asyncio.Queue()
        self.use_random_config = use_random_config
        self.browser_name = browser_name
        self.browser_version = browser_version
        self.console = Console()
        
        self.useragent = useragent
        self.sec_ch_ua = None
        
        if self.browser_type in ['chromium', 'chrome', 'msedge']:
            if browser_name and browser_version:
                config = browser_config.get_browser_config(browser_name, browser_version)
                if config:
                    useragent, sec_ch_ua = config
                    self.useragent = useragent
                    self.sec_ch_ua = sec_ch_ua
            elif useragent:
                self.useragent = useragent
            else:
                browser, version, useragent, sec_ch_ua = browser_config.get_random_browser_config(self.browser_type)
                self.browser_name = browser
                self.browser_version = version
                self.useragent = useragent
                self.sec_ch_ua = sec_ch_ua
        
        self.browser_args = []
        if self.useragent:
            self.browser_args.append(f"--user-agent={self.useragent}")

        self._setup_routes()

    def display_welcome(self):
        self.console.clear()
        combined_text = Text()
        combined_text.append("\n📢 Channel: ", style="bold white")
        combined_text.append("https://t.me/antraxchannel", style="cyan")
        combined_text.append("\n💬 Chat: ", style="bold white")
        combined_text.append("https://t.me/ToJidc", style="cyan")
        combined_text.append("\n📁 Version: ", style="bold white")
        combined_text.append("2.0 - FINAL FIX", style="green")
        combined_text.append("\n")

        info_panel = Panel(
            Align.left(combined_text),
            title="[bold blue]Turnstile Solver - FINAL FIX[/bold blue]",
            subtitle="[bold magenta]Dev by Antrax[/bold magenta]",
            box=box.ROUNDED,
            border_style="bright_blue",
            padding=(0, 1),
            width=50
        )
        self.console.print(info_panel)
        self.console.print()

    def _setup_routes(self) -> None:
        self.app.before_serving(self._startup)
        self.app.route('/turnstile', methods=['GET'])(self.process_turnstile)
        self.app.route('/result', methods=['GET'])(self.get_result)
        self.app.route('/', methods=['GET'])(self.index)
        self.app.route('/index.html', methods=['GET'])(self.index)

    async def _startup(self) -> None:
        self.display_welcome()
        logger.info("Starting browser initialization")
        try:
            await init_db()
            await self._initialize_browser()
            asyncio.create_task(self._periodic_cleanup())
        except Exception as e:
            logger.error(f"Failed to initialize browser: {str(e)}")
            raise

    async def _initialize_browser(self) -> None:
        playwright = await async_playwright().start()
        browser_configs = []

        for _ in range(self.thread_count):
            if self.browser_type in ['chromium', 'chrome', 'msedge']:
                if self.use_random_config:
                    browser, version, useragent, sec_ch_ua = browser_config.get_random_browser_config(self.browser_type)
                elif self.browser_name and self.browser_version:
                    config = browser_config.get_browser_config(self.browser_name, self.browser_version)
                    if config:
                        useragent, sec_ch_ua = config
                        browser = self.browser_name
                        version = self.browser_version
                    else:
                        browser, version, useragent, sec_ch_ua = browser_config.get_random_browser_config(self.browser_type)
                else:
                    browser = getattr(self, 'browser_name', 'custom')
                    version = getattr(self, 'browser_version', 'custom')
                    useragent = self.useragent
                    sec_ch_ua = getattr(self, 'sec_ch_ua', '')
            else:
                browser = self.browser_type
                version = 'custom'
                useragent = self.useragent
                sec_ch_ua = getattr(self, 'sec_ch_ua', '')

            browser_configs.append({
                'browser_name': browser,
                'browser_version': version,
                'useragent': useragent,
                'sec_ch_ua': sec_ch_ua
            })

        for i in range(self.thread_count):
            config = browser_configs[i]
            browser_args = [
                "--window-position=0,0",
                "--force-device-scale-factor=1",
                "--disable-blink-features=AutomationControlled",
                "--disable-web-security",
                "--no-sandbox",
                "--disable-setuid-sandbox"
            ]
            if config['useragent']:
                browser_args.append(f"--user-agent={config['useragent']}")
            
            browser = None
            if self.browser_type in ['chromium', 'chrome', 'msedge'] and playwright:
                browser = await playwright.chromium.launch(
                    channel=self.browser_type if self.browser_type != 'chromium' else None,
                    headless=self.headless,
                    args=browser_args
                )

            if browser:
                await self.browser_pool.put((i+1, browser, config))
            if self.debug:
                logger.info(f"Browser {i+1} initialized with {config['browser_name']} {config['browser_version']}")

        logger.info(f"Browser pool initialized with {self.browser_pool.qsize()} browsers")

    async def _periodic_cleanup(self):
        while True:
            try:
                await asyncio.sleep(3600)
                deleted = await cleanup_old_results(days_old=7)
                if deleted > 0:
                    logger.info(f"Cleaned up {deleted} old results")
            except Exception as e:
                logger.error(f"Cleanup error: {e}")

    async def _find_and_solve_turnstile(self, page, index: int):
        iframe_selectors = [
            'iframe[src*="challenges.cloudflare.com"]',
            'iframe[src*="turnstile"]',
            'iframe[title*="widget"]'
        ]
        
        for selector in iframe_selectors:
            try:
                iframe = page.locator(selector).first
                if await iframe.count() > 0:
                    if self.debug:
                        logger.debug(f"Browser {index}: Found Turnstile iframe")
                    
                    await iframe.click(timeout=3000)
                    await asyncio.sleep(2)
                    
                    try:
                        frame_element = await iframe.element_handle()
                        frame = await frame_element.content_frame()
                        if frame:
                            checkbox = frame.locator('input[type="checkbox"]').first
                            if await checkbox.count() > 0:
                                await checkbox.click(timeout=2000)
                                await asyncio.sleep(2)
                    except:
                        pass
                    return True
            except:
                continue
        
        widget_selectors = ['.cf-turnstile', '[data-sitekey]']
        for selector in widget_selectors:
            try:
                widget = page.locator(selector).first
                if await widget.count() > 0:
                    await widget.click(timeout=2000)
                    await asyncio.sleep(2)
                    return True
            except:
                continue
        
        return False

    async def _solve_turnstile(self, task_id: str, url: str, sitekey: str, action: Optional[str] = None, cdata: Optional[str] = None):
        index, browser, browser_config = await self.browser_pool.get()
        context = None
        start_time = time.time()

        try:
            context_options = {
                "user_agent": browser_config['useragent'],
                "viewport": {"width": 1280, "height": 720}
            }
            if browser_config['sec_ch_ua']:
                context_options['extra_http_headers'] = {'sec-ch-ua': browser_config['sec_ch_ua']}
            
            context = await browser.new_context(**context_options)
            page = await context.new_page()
            
            await page.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
            """)

            if self.debug:
                logger.debug(f"Browser {index}: Loading {url}")

            await page.goto(url, wait_until='domcontentloaded', timeout=30000)
            await asyncio.sleep(3)

            await self._find_and_solve_turnstile(page, index)

            token_selectors = [
                'input[name="cf-turnstile-response"]',
                'textarea[name="cf-turnstile-response"]'
            ]

            for attempt in range(30):
                for selector in token_selectors:
                    try:
                        token_input = page.locator(selector).first
                        if await token_input.count() > 0:
                            token = await token_input.input_value(timeout=500)
                            if token and len(token) > 10:
                                elapsed = round(time.time() - start_time, 3)
                                logger.success(f"Browser {index}: Solved in {elapsed}s")
                                await save_result(task_id, "turnstile", {"value": token, "elapsed_time": elapsed})
                                return
                    except:
                        pass

                if attempt % 5 == 0:
                    await self._find_and_solve_turnstile(page, index)
                await asyncio.sleep(1)

            elapsed = round(time.time() - start_time, 3)
            await save_result(task_id, "turnstile", {"value": "CAPTCHA_FAIL", "elapsed_time": elapsed})
            logger.error(f"Browser {index}: Failed after {elapsed}s")

        except Exception as e:
            elapsed = round(time.time() - start_time, 3)
            await save_result(task_id, "turnstile", {"value": "CAPTCHA_FAIL", "elapsed_time": elapsed})
            logger.error(f"Browser {index}: Error: {str(e)}")
        finally:
            if context:
                await context.close()
            await self.browser_pool.put((index, browser, browser_config))

    async def process_turnstile(self):
        url = request.args.get('url')
        sitekey = request.args.get('sitekey')
        if not url or not sitekey:
            return jsonify({"errorId": 1, "errorCode": "ERROR_WRONG_PAGEURL", "errorDescription": "Both 'url' and 'sitekey' are required"}), 200

        task_id = str(uuid.uuid4())
        await save_result(task_id, "turnstile", {"status": "CAPTCHA_NOT_READY", "createTime": int(time.time())})

        try:
            asyncio.create_task(self._solve_turnstile(task_id=task_id, url=url, sitekey=sitekey))
            return jsonify({"errorId": 0, "taskId": task_id}), 200
        except Exception as e:
            return jsonify({"errorId": 1, "errorCode": "ERROR_UNKNOWN", "errorDescription": str(e)}), 200

    async def get_result(self):
        task_id = request.args.get('id')
        if not task_id:
            return jsonify({"errorId": 1, "errorCode": "ERROR_WRONG_CAPTCHA_ID", "errorDescription": "Invalid task ID"}), 200

        result = await load_result(task_id)
        if not result:
            return jsonify({"errorId": 1, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE", "errorDescription": "Task not found"}), 200

        if isinstance(result, dict) and result.get("status") == "CAPTCHA_NOT_READY":
            return jsonify({"status": "processing"}), 200

        if isinstance(result, dict) and result.get("value") == "CAPTCHA_FAIL":
            return jsonify({"errorId": 1, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE", "errorDescription": "Could not solve Captcha"}), 200

        if isinstance(result, dict) and result.get("value"):
            return jsonify({"errorId": 0, "status": "ready", "solution": {"token": result["value"]}}), 200

        return jsonify({"errorId": 1, "errorCode": "ERROR_CAPTCHA_UNSOLVABLE", "errorDescription": "Unknown error"}), 200

    async def index(self):
        return """
        <!DOCTYPE html>
        <html>
        <head>
            <title>Turnstile Solver API - FINAL FIX</title>
            <style>
                body { background: #1a1a1a; color: #fff; font-family: Arial, sans-serif; padding: 40px; }
                .container { max-width: 800px; margin: 0 auto; }
                h1 { color: #00ff00; }
                code { background: #333; padding: 2px 6px; border-radius: 4px; }
                .endpoint { background: #2a2a2a; padding: 20px; border-radius: 8px; margin: 20px 0; }
                .success { color: #00ff00; }
                .error { color: #ff5555; }
            </style>
        </head>
        <body>
            <div class="container">
                <h1>🚀 Turnstile Solver API - FINAL FIX</h1>
                <p>✅ Successfully deployed! Index route is working.</p>
                
                <div class="endpoint">
                    <h2>📝 Submit Task:</h2>
                    <code>GET /turnstile?url=URL&sitekey=SITEKEY</code>
                    <p>Example:</p>
                    <code>/turnstile?url=https://example.com&sitekey=0x4AAAAAAAJpP4jRzOq7qLZx</code>
                    <p>Response:</p>
                    <pre class="success">{"errorId":0,"taskId":"550e8400-e29b-41d4-a716-446655440000"}</pre>
                </div>

                <div class="endpoint">
                    <h2>🔍 Check Result:</h2>
                    <code>GET /result?id=TASK_ID</code>
                    <p>Processing response:</p>
                    <pre class="success">{"status":"processing"}</pre>
                    <p>Success response:</p>
                    <pre class="success">{"errorId":0,"status":"ready","solution":{"token":"0x4AAAAAAA..."}}</pre>
                </div>

                <div class="endpoint">
                    <h2>📊 Status:</h2>
                    <p>✅ Browser Pool: Active</p>
                    <p>✅ Database: Connected</p>
                    <p>✅ Routes: /turnstile, /result, / (index)</p>
                </div>
            </div>
        </body>
        </html>
        """

def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument('--no-headless', action='store_true')
    parser.add_argument('--useragent', type=str)
    parser.add_argument('--debug', action='store_true')
    parser.add_argument('--browser_type', type=str, default='chromium')
    parser.add_argument('--thread', type=int, default=2)
    parser.add_argument('--proxy', action='store_true')
    parser.add_argument('--random', action='store_true')
    parser.add_argument('--browser', type=str)
    parser.add_argument('--version', type=str)
    parser.add_argument('--host', type=str, default='0.0.0.0')
    parser.add_argument('--port', type=str, default='5072')
    return parser.parse_args()

def create_app(headless: bool, useragent: str, debug: bool, browser_type: str, thread: int, proxy_support: bool, use_random_config: bool, browser_name: str, browser_version: str) -> Quart:
    server = TurnstileAPIServer(
        headless=headless, 
        useragent=useragent, 
        debug=debug, 
        browser_type=browser_type, 
        thread=thread, 
        proxy_support=proxy_support,
        use_random_config=use_random_config,
        browser_name=browser_name,
        browser_version=browser_version
    )
    return server.app

if __name__ == '__main__':
    args = parse_args()
    app = create_app(
        headless=not args.no_headless, 
        debug=args.debug, 
        useragent=args.useragent, 
        browser_type=args.browser_type, 
        thread=args.thread, 
        proxy_support=args.proxy,
        use_random_config=args.random,
        browser_name=args.browser,
        browser_version=args.version
    )
    app.run(host=args.host, port=int(args.port))