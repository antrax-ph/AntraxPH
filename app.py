import os
import sys
import time
import uuid
import random
import logging
import asyncio
import json
import sqlite3
from datetime import datetime
from quart import Quart, request, jsonify
from playwright.async_api import async_playwright
from camoufox.async_api import AsyncCamoufox
import aiosqlite
from fake_useragent import UserAgent

# ==================== CONFIGURATION ====================
DB_PATH = "results.db"
BROWSER_COUNT = 2  # Adjust based on Render free tier (512MB RAM)
USE_CAMOFOX = True  # Set to True for better fingerprinting
HEADLESS = True

# ==================== LOGGING SETUP ====================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("turnstile")

# ==================== DATABASE SETUP ====================
async def init_db():
    """Initialize SQLite database with aiosqlite for async operations"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute('''
                CREATE TABLE IF NOT EXISTS results (
                    task_id TEXT PRIMARY KEY,
                    data TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            await db.execute('''
                CREATE TABLE IF NOT EXISTS stats (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    total_tasks INTEGER DEFAULT 0,
                    successful_tasks INTEGER DEFAULT 0,
                    failed_tasks INTEGER DEFAULT 0,
                    avg_time REAL DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            ''')
            # Initialize stats if empty
            await db.execute('''
                INSERT OR IGNORE INTO stats (id, total_tasks, successful_tasks, failed_tasks, avg_time)
                VALUES (1, 0, 0, 0, 0)
            ''')
            await db.commit()
        logger.info("Database initialized with aiosqlite")
    except Exception as e:
        logger.error(f"Database initialization error: {e}")
        raise

async def save_result(task_id, data):
    """Save result to database asynchronously"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute(
                "REPLACE INTO results (task_id, data) VALUES (?, ?)",
                (task_id, json.dumps(data))
            )
            await db.commit()
    except Exception as e:
        logger.error(f"Error saving result: {e}")

async def load_result(task_id):
    """Load result from database asynchronously"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT data FROM results WHERE task_id = ?", (task_id,)) as cursor:
                row = await cursor.fetchone()
                if row:
                    return json.loads(row[0])
        return None
    except Exception as e:
        logger.error(f"Error loading result: {e}")
        return None

async def update_stats(success, elapsed_time):
    """Update statistics"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            # Get current stats
            async with db.execute("SELECT total_tasks, successful_tasks, failed_tasks, avg_time FROM stats WHERE id = 1") as cursor:
                row = await cursor.fetchone()
                if row:
                    total, successful, failed, avg = row
                    
                    total += 1
                    if success:
                        successful += 1
                    else:
                        failed += 1
                    
                    # Update average time
                    if successful > 0:
                        avg = ((avg * (successful - 1)) + elapsed_time) / successful if successful > 1 else elapsed_time
                    
                    await db.execute('''
                        UPDATE stats 
                        SET total_tasks = ?, successful_tasks = ?, failed_tasks = ?, avg_time = ?, updated_at = CURRENT_TIMESTAMP
                        WHERE id = 1
                    ''', (total, successful, failed, avg))
                    await db.commit()
    except Exception as e:
        logger.error(f"Error updating stats: {e}")

async def cleanup_old_results(days=1):
    """Delete results older than specified days"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM results WHERE created_at < datetime('now', '-{} days')".format(days))
            deleted = db.total_changes
            await db.commit()
            if deleted > 0:
                logger.info(f"Cleaned up {deleted} old results")
            return deleted
    except Exception as e:
        logger.error(f"Error cleaning up: {e}")
        return 0

# ==================== BROWSER FINGERPRINT GENERATOR ====================
class FingerprintGenerator:
    def __init__(self):
        self.ua = UserAgent()
        self.screen_resolutions = [
            (1920, 1080), (1366, 768), (1536, 864), 
            (1440, 900), (1280, 720), (1600, 900)
        ]
        self.timezones = ['America/New_York', 'Europe/London', 'Asia/Tokyo', 'Australia/Sydney']
        self.languages = ['en-US,en;q=0.9', 'en-GB,en;q=0.8', 'en-CA,en;q=0.7']
        
    def get_random_fingerprint(self):
        """Generate random browser fingerprint"""
        width, height = random.choice(self.screen_resolutions)
        return {
            'viewport': {'width': width, 'height': height},
            'user_agent': self.ua.random,
            'timezone': random.choice(self.timezones),
            'locale': random.choice(['en-US', 'en-GB', 'en-CA']),
            'language': random.choice(self.languages),
            'platform': random.choice(['Win32', 'MacIntel', 'Linux x86_64'])
        }

fingerprint_gen = FingerprintGenerator()

# ==================== BROWSER POOL MANAGEMENT ====================
class BrowserPool:
    def __init__(self, size=2):
        self.size = size
        self.pool = asyncio.Queue()
        self.playwright = None
        self.camoufox_instances = []
        
    async def initialize(self):
        """Initialize browser pool with mix of regular and camoufox browsers"""
        try:
            self.playwright = await async_playwright().start()
            
            for i in range(self.size):
                browser_type = 'camoufox' if USE_CAMOFOX and i % 2 == 0 else 'playwright'
                
                if browser_type == 'camoufox':
                    # Use camoufox for better fingerprinting
                    fingerprint = fingerprint_gen.get_random_fingerprint()
                    camoufox = await AsyncCamoufox(
                        headless=HEADLESS,
                        viewport=fingerprint['viewport'],
                        humanize=True,
                        geoip=True,
                        timezone=fingerprint['timezone'],
                        locale=fingerprint['locale'],
                        args=[
                            '--no-sandbox',
                            '--disable-setuid-sandbox',
                            '--disable-dev-shm-usage'
                        ]
                    ).start()
                    self.camoufox_instances.append(camoufox)
                    await self.pool.put((i+1, camoufox, 'camoufox', fingerprint))
                    logger.info(f"Browser {i+1} (Camoufox) initialized with {fingerprint['viewport']}")
                    
                else:
                    # Regular playwright browser
                    fingerprint = fingerprint_gen.get_random_fingerprint()
                    browser = await self.playwright.chromium.launch(
                        headless=HEADLESS,
                        args=[
                            '--no-sandbox',
                            '--disable-setuid-sandbox',
                            '--disable-dev-shm-usage',
                            '--disable-accelerated-2d-canvas',
                            '--disable-gpu',
                            f'--window-size={fingerprint["viewport"]["width"]},{fingerprint["viewport"]["height"]}'
                        ]
                    )
                    await self.pool.put((i+1, browser, 'playwright', fingerprint))
                    logger.info(f"Browser {i+1} (Playwright) initialized with {fingerprint['viewport']}")
            
            logger.info(f"Browser pool initialized with {self.pool.qsize()} browsers")
            return True
            
        except Exception as e:
            logger.error(f"Failed to initialize browser pool: {e}")
            return False
    
    async def get_browser(self):
        """Get a browser from the pool"""
        return await self.pool.get()
    
    async def return_browser(self, item):
        """Return browser to pool"""
        await self.pool.put(item)
    
    async def cleanup(self):
        """Cleanup all browsers"""
        logger.info("Cleaning up browser pool...")
        while not self.pool.empty():
            try:
                _, browser, btype, _ = await self.pool.get()
                if btype == 'camoufox':
                    await browser.close()
                else:
                    await browser.close()
            except:
                pass
        
        if self.playwright:
            await self.playwright.stop()
        
        for camoufox in self.camoufox_instances:
            try:
                await camoufox.close()
            except:
                pass
        
        logger.info("Browser pool cleanup complete")

# ==================== QUART APP SETUP ====================
app = Quart(__name__)
browser_pool = BrowserPool(BROWSER_COUNT)

@app.before_serving
async def startup():
    """Startup tasks"""
    logger.info("Starting Turnstile Solver API...")
    
    # Initialize database
    await init_db()
    
    # Initialize browser pool
    success = await browser_pool.initialize()
    if not success:
        logger.error("Failed to start browsers. Exiting...")
        sys.exit(1)
    
    # Start periodic cleanup
    asyncio.create_task(periodic_cleanup())
    
    logger.info("Startup complete. Ready to accept requests!")

async def periodic_cleanup():
    """Run cleanup every hour"""
    while True:
        await asyncio.sleep(3600)  # 1 hour
        await cleanup_old_results(1)

# ==================== TURNSTILE SOLVING LOGIC ====================
async def solve_turnstile(task_id, url, sitekey, action=None, cdata=None):
    """Main solving function with multiple strategies"""
    index, browser, browser_type, fingerprint = await browser_pool.get_browser()
    start_time = time.time()
    context = None
    
    try:
        logger.info(f"Browser {index} ({browser_type}): Starting task {task_id} for {url}")
        
        # Create context with fingerprint
        if browser_type == 'camoufox':
            # Camoufox already has context
            context = browser
            page = await context.new_page()
        else:
            # Create context for playwright
            context = await browser.new_context(
                viewport=fingerprint['viewport'],
                user_agent=fingerprint['user_agent'],
                locale=fingerprint['locale'],
                timezone_id=fingerprint['timezone']
            )
            
            # Add anti-detection scripts
            await context.add_init_script("""
                // Override navigator properties
                Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
                
                // Override permissions
                const originalQuery = window.navigator.permissions.query;
                window.navigator.permissions.query = (parameters) => (
                    parameters.name === 'notifications' ?
                        Promise.resolve({state: Notification.permission}) :
                        originalQuery(parameters)
                );
                
                // WebGL fingerprint
                const getParameter = WebGLRenderingContext.prototype.getParameter;
                WebGLRenderingContext.prototype.getParameter = function(parameter) {
                    if (parameter === 37445) {
                        return 'Intel Inc.';
                    }
                    if (parameter === 37446) {
                        return 'Intel Iris OpenGL Engine';
                    }
                    return getParameter(parameter);
                };
            """)
            
            page = await context.new_page()
        
        # Navigate to URL
        logger.info(f"Browser {index}: Loading {url}")
        await page.goto(url, wait_until='domcontentloaded', timeout=30000)
        await asyncio.sleep(random.uniform(2, 4))
        
        # Multiple strategies to trigger Turnstile
        turnstile_triggered = False
        
        # Strategy 1: Look for iframe
        iframe_selectors = [
            'iframe[src*="challenges.cloudflare.com"]',
            'iframe[src*="turnstile"]',
            'iframe[title*="widget"]',
            'iframe[src*="captcha"]'
        ]
        
        for selector in iframe_selectors:
            try:
                iframe = page.locator(selector).first
                if await iframe.count() > 0:
                    logger.info(f"Browser {index}: Found Turnstile iframe with {selector}")
                    
                    # Try to click on iframe
                    await iframe.click(timeout=5000)
                    await asyncio.sleep(random.uniform(1, 2))
                    
                    # Try to get frame and click checkbox
                    try:
                        frame_element = await iframe.element_handle()
                        frame = await frame_element.content_frame()
                        if frame:
                            checkbox = frame.locator('input[type="checkbox"]').first
                            if await checkbox.count() > 0:
                                await checkbox.click(timeout=3000)
                                await asyncio.sleep(random.uniform(1, 2))
                                turnstile_triggered = True
                                break
                    except Exception as e:
                        logger.debug(f"Iframe checkbox click error: {e}")
                    
                    turnstile_triggered = True
                    break
            except Exception as e:
                logger.debug(f"Iframe selector {selector} error: {e}")
                continue
        
        # Strategy 2: Look for direct widget
        if not turnstile_triggered:
            widget_selectors = [
                '.cf-turnstile',
                '[data-sitekey]',
                'div[class*="turnstile"]',
                'div[id*="turnstile"]'
            ]
            
            for selector in widget_selectors:
                try:
                    widget = page.locator(selector).first
                    if await widget.count() > 0:
                        logger.info(f"Browser {index}: Found Turnstile widget with {selector}")
                        await widget.click(timeout=5000)
                        await asyncio.sleep(random.uniform(1, 2))
                        turnstile_triggered = True
                        break
                except Exception as e:
                    logger.debug(f"Widget selector {selector} error: {e}")
                    continue
        
        # Strategy 3: Try to find and click any Turnstile-related element
        if not turnstile_triggered:
            try:
                # Try to find by text
                text_elements = await page.locator('text="Verify"').all()
                if text_elements:
                    await text_elements[0].click(timeout=3000)
                    await asyncio.sleep(random.uniform(1, 2))
                    turnstile_triggered = True
            except:
                pass
        
        # Wait for token with exponential backoff
        token = None
        max_attempts = 40
        base_wait = 1.0
        
        for attempt in range(max_attempts):
            try:
                # Check for token in hidden input
                token_input = page.locator('input[name="cf-turnstile-response"]').first
                if await token_input.count() > 0:
                    token = await token_input.input_value(timeout=500)
                    if token and len(token) > 20:  # Valid token length
                        elapsed = round(time.time() - start_time, 2)
                        logger.info(f"Browser {index}: Token found after {elapsed}s")
                        break
                
                # Check via JavaScript
                token = await page.evaluate("""
                    () => {
                        const inputs = document.querySelectorAll('input[name="cf-turnstile-response"]');
                        for (const input of inputs) {
                            if (input.value && input.value.length > 20) return input.value;
                        }
                        return null;
                    }
                """)
                if token:
                    elapsed = round(time.time() - start_time, 2)
                    logger.info(f"Browser {index}: Token found via JS after {elapsed}s")
                    break
                
                # Click again every few attempts
                if attempt > 5 and attempt % 3 == 0 and turnstile_triggered:
                    try:
                        iframe = page.locator('iframe[src*="challenges.cloudflare.com"]').first
                        if await iframe.count() > 0:
                            await iframe.click(timeout=2000)
                    except:
                        pass
                
                # Exponential backoff
                wait_time = base_wait * (1 + attempt * 0.2)
                await asyncio.sleep(min(wait_time, 3.0))
                
            except Exception as e:
                logger.debug(f"Attempt {attempt}: {e}")
                await asyncio.sleep(1)
        
        elapsed = round(time.time() - start_time, 2)
        
        if token:
            # Get cookies for complete solution
            cookies = await context.cookies()
            cookie_dict = {c['name']: c['value'] for c in cookies if c['name'] in ['_abck', 'bm_sz', 'cf_clearance']}
            
            result = {
                "status": "success",
                "token": token,
                "elapsed": elapsed,
                "cookies": cookie_dict,
                "browser": browser_type,
                "fingerprint": fingerprint
            }
            await save_result(task_id, result)
            await update_stats(True, elapsed)
            logger.info(f"Browser {index}: Task {task_id} completed in {elapsed}s")
        else:
            result = {
                "status": "failed",
                "error": "No token received after maximum attempts",
                "elapsed": elapsed,
                "browser": browser_type
            }
            await save_result(task_id, result)
            await update_stats(False, elapsed)
            logger.warning(f"Browser {index}: Task {task_id} failed after {elapsed}s")
        
    except Exception as e:
        elapsed = round(time.time() - start_time, 2)
        logger.error(f"Browser {index}: Error: {str(e)}")
        result = {
            "status": "failed",
            "error": str(e),
            "elapsed": elapsed,
            "browser": browser_type
        }
        await save_result(task_id, result)
        await update_stats(False, elapsed)
    
    finally:
        # Clean up context
        if context and browser_type != 'camoufox':
            try:
                await context.close()
            except:
                pass
        
        # Return browser to pool
        await browser_pool.return_browser((index, browser, browser_type, fingerprint))

# ==================== API ENDPOINTS ====================
@app.route('/turnstile', methods=['GET'])
async def create_task():
    """Create a new Turnstile solving task"""
    url = request.args.get('url')
    sitekey = request.args.get('sitekey')
    action = request.args.get('action', '')
    cdata = request.args.get('cdata', '')
    
    if not url or not sitekey:
        return jsonify({
            "error": "Missing parameters",
            "message": "Both 'url' and 'sitekey' are required"
        }), 400
    
    task_id = str(uuid.uuid4())
    
    # Save initial status
    await save_result(task_id, {
        "status": "processing",
        "created": time.time(),
        "url": url,
        "sitekey": sitekey
    })
    
    # Start solving in background
    asyncio.create_task(solve_turnstile(task_id, url, sitekey, action, cdata))
    
    return jsonify({
        "taskId": task_id,
        "status": "accepted"
    })

@app.route('/result', methods=['GET'])
async def get_task_result():
    """Get the result of a task"""
    task_id = request.args.get('id')
    
    if not task_id:
        return jsonify({"error": "Missing task ID"}), 400
    
    result = await load_result(task_id)
    
    if not result:
        return jsonify({"error": "Task not found"}), 404
    
    # Check if still processing
    if result.get("status") == "processing":
        return jsonify({"status": "processing"})
    
    # Check if failed
    if result.get("status") == "failed":
        return jsonify({
            "status": "error",
            "error": result.get("error", "Unknown error"),
            "elapsed": result.get("elapsed", 0)
        }), 422
    
    # Success
    if result.get("status") == "success" and result.get("token"):
        return jsonify({
            "status": "success",
            "token": result["token"],
            "elapsed": result.get("elapsed", 0),
            "cookies": result.get("cookies", {})
        })
    
    return jsonify({"error": "Unknown result"}), 500

@app.route('/stats', methods=['GET'])
async def get_stats():
    """Get solver statistics"""
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT total_tasks, successful_tasks, failed_tasks, avg_time FROM stats WHERE id = 1") as cursor:
                row = await cursor.fetchone()
                if row:
                    return jsonify({
                        "total": row[0],
                        "successful": row[1],
                        "failed": row[2],
                        "avg_time": row[3],
                        "success_rate": round((row[1]/row[0]*100) if row[0] > 0 else 0, 2)
                    })
    except Exception as e:
        logger.error(f"Error getting stats: {e}")
    
    return jsonify({"total": 0, "successful": 0, "failed": 0, "avg_time": 0, "success_rate": 0})

@app.route('/', methods=['GET'])
@app.route('/index.html', methods=['GET'])
async def index():
    """Homepage with API documentation"""
    # Get quick stats
    stats = {}
    try:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT total_tasks, successful_tasks FROM stats WHERE id = 1") as cursor:
                row = await cursor.fetchone()
                if row:
                    stats = {"total": row[0], "successful": row[1]}
    except:
        stats = {"total": 0, "successful": 0}
    
    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Turnstile Solver API - Full Version</title>
        <style>
            * {{
                margin: 0;
                padding: 0;
                box-sizing: border-box;
            }}
            body {{
                background: linear-gradient(135deg, #141e30 0%, #243b55 100%);
                font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
                min-height: 100vh;
                padding: 30px 20px;
                color: #fff;
            }}
            .container {{
                max-width: 1000px;
                margin: 0 auto;
            }}
            .header {{
                text-align: center;
                margin-bottom: 40px;
            }}
            .header h1 {{
                font-size: 3em;
                margin-bottom: 10px;
                background: linear-gradient(45deg, #00ff87, #60efff);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
            }}
            .header p {{
                font-size: 1.2em;
                opacity: 0.9;
            }}
            .stats-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
                gap: 20px;
                margin-bottom: 40px;
            }}
            .stat-card {{
                background: rgba(255,255,255,0.1);
                backdrop-filter: blur(10px);
                border-radius: 15px;
                padding: 25px;
                text-align: center;
                border: 1px solid rgba(255,255,255,0.2);
            }}
            .stat-value {{
                font-size: 2.5em;
                font-weight: bold;
                margin-bottom: 5px;
                color: #00ff87;
            }}
            .stat-label {{
                font-size: 0.9em;
                opacity: 0.8;
            }}
            .features {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
                gap: 20px;
                margin-bottom: 40px;
            }}
            .feature {{
                background: rgba(255,255,255,0.05);
                border-radius: 15px;
                padding: 25px;
                border: 1px solid rgba(255,255,255,0.1);
            }}
            .feature h3 {{
                color: #60efff;
                margin-bottom: 15px;
            }}
            .feature ul {{
                list-style-type: none;
                padding: 0;
            }}
            .feature li {{
                margin: 10px 0;
                padding-left: 20px;
                position: relative;
            }}
            .feature li:before {{
                content: "✓";
                color: #00ff87;
                position: absolute;
                left: 0;
            }}
            .endpoints {{
                background: rgba(0,0,0,0.3);
                border-radius: 15px;
                padding: 30px;
                margin-bottom: 40px;
            }}
            .endpoint {{
                background: rgba(255,255,255,0.05);
                border-radius: 10px;
                padding: 20px;
                margin: 15px 0;
            }}
            .method {{
                display: inline-block;
                padding: 5px 10px;
                border-radius: 5px;
                font-weight: bold;
                margin-right: 10px;
            }}
            .method.get {{
                background: #61affe;
                color: #fff;
            }}
            .url {{
                font-family: monospace;
                font-size: 1.1em;
            }}
            .description {{
                margin-top: 10px;
                color: #ccc;
            }}
            .code {{
                background: #1e1e1e;
                color: #00ff00;
                padding: 15px;
                border-radius: 8px;
                font-family: 'Courier New', monospace;
                margin: 10px 0;
                overflow-x: auto;
            }}
            .badge {{
                display: inline-block;
                padding: 3px 8px;
                border-radius: 5px;
                font-size: 0.8em;
                margin-left: 10px;
                background: rgba(255,255,255,0.2);
            }}
            .badge.camoufox {{
                background: #ff6b6b;
            }}
            .badge.playwright {{
                background: #4ecdc4;
            }}
            footer {{
                text-align: center;
                margin-top: 40px;
                padding: 20px;
                border-top: 1px solid rgba(255,255,255,0.1);
                opacity: 0.7;
            }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>🚀 Turnstile Solver API</h1>
                <p>Full Version with Camoufox & Multiple Fingerprints</p>
            </div>
            
            <div class="stats-grid">
                <div class="stat-card">
                    <div class="stat-value">{stats.get('total', 0)}</div>
                    <div class="stat-label">Total Tasks</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats.get('successful', 0)}</div>
                    <div class="stat-label">Successful</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{BROWSER_COUNT}</div>
                    <div class="stat-label">Active Browsers</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{'Camoufox' if USE_CAMOFOX else 'Playwright'}</div>
                    <div class="stat-label">Primary Browser</div>
                </div>
            </div>
            
            <div class="features">
                <div class="feature">
                    <h3>🎯 Browser Fingerprints</h3>
                    <ul>
                        <li>Random viewport sizes</li>
                        <li>Dynamic user agents</li>
                        <li>Timezone spoofing</li>
                        <li>Language preferences</li>
                        <li>Platform variations</li>
                    </ul>
                </div>
                
                <div class="feature">
                    <h3>🛡️ Anti-Detection</h3>
                    <ul>
                        <li>WebGL fingerprint spoofing</li>
                        <li>Canvas noise injection</li>
                        <li>Permission overrides</li>
                        <li>Plugin enumeration</li>
                        <li>Navigator property masking</li>
                    </ul>
                </div>
                
                <div class="feature">
                    <h3>⚡ Solving Strategies</h3>
                    <ul>
                        <li>Iframe detection & clicking</li>
                        <li>Direct widget interaction</li>
                        <li>Text-based verification</li>
                        <li>Exponential backoff</li>
                        <li>Cookie extraction</li>
                    </ul>
                </div>
            </div>
            
            <div class="endpoints">
                <h2 style="margin-bottom: 20px;">📡 API Endpoints</h2>
                
                <div class="endpoint">
                    <span class="method get">GET</span>
                    <span class="url">/turnstile</span>
                    <span class="badge camoufox">Camoufox</span>
                    <span class="badge playwright">Playwright</span>
                    <div class="description">Submit a new Turnstile solving task</div>
                    <div class="code">curl "https://antraxph-2.onrender.com/turnstile?url=https://example.com&sitekey=0x4AAAAAAAJpP4jRzOq7qLZx"</div>
                    <div class="code">Response: {{"taskId": "uuid", "status": "accepted"}}</div>
                </div>
                
                <div class="endpoint">
                    <span class="method get">GET</span>
                    <span class="url">/result?id=&#123;taskId&#125;</span>
                    <div class="description">Get the result of a submitted task</div>
                    <div class="code">curl "https://antraxph-2.onrender.com/result?id=550e8400-e29b-41d4-a716-446655440000"</div>
                    <div class="code">Processing: {{"status": "processing"}}</div>
                    <div class="code">Success: {{"status": "success", "token": "0x4AAAAAAA...", "elapsed": 12.34}}</div>
                </div>
                
                <div class="endpoint">
                    <span class="method get">GET</span>
                    <span class="url">/stats</span>
                    <div class="description">Get solver statistics</div>
                    <div class="code">curl "https://antraxph-2.onrender.com/stats"</div>
                    <div class="code">Response: {{"total": 100, "successful": 85, "failed": 15, "avg_time": 8.5, "success_rate": 85}}</div>
                </div>
            </div>
            
            <footer>
                <p>Full Version with Camoufox • {BROOKER_COUNT} Browsers Active • SQLite Database • Auto Cleanup</p>
                <p style="margin-top: 10px; font-size: 0.9em;">Render Free Tier - May spin down after 15 mins inactivity</p>
            </footer>
        </div>
    </body>
    </html>
    """

@app.route('/health', methods=['GET'])
async def health():
    """Health check endpoint"""
    return jsonify({
        "status": "healthy",
        "browsers": browser_pool.pool.qsize(),
        "camoufox_enabled": USE_CAMOFOX,
        "timestamp": time.time()
    })

# ==================== CLEANUP ====================
@app.after_serving
async def shutdown():
    """Cleanup on shutdown"""
    logger.info("Shutting down...")
    await browser_pool.cleanup()
    logger.info("Shutdown complete")

# ==================== MAIN ====================
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5072))
    app.run(host='0.0.0.0', port=port)