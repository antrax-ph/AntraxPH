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

# Optional imports - magti-try lang, hindi mag-e-error kung wala
try:
    from camoufox.async_api import AsyncCamoufox
    CAMOFOX_AVAILABLE = True
    logging.info("✅ Camoufox loaded successfully")
except ImportError:
    CAMOFOX_AVAILABLE = False
    logging.warning("⚠️ Camoufox not available, using regular browsers")

try:
    from fake_useragent import UserAgent
    UA_GENERATOR = UserAgent()
    FAKE_UA_AVAILABLE = True
except:
    FAKE_UA_AVAILABLE = False
    logging.warning("⚠️ Fake-UserAgent not available")

# ==================== CONFIGURATION ====================
DB_PATH = "results.db"
BROWSER_COUNT = 2  # Adjust based on Render free tier (512MB RAM)
HEADLESS = True
USE_CAMOFOX = CAMOFOX_AVAILABLE  # Auto-detect kung available

# ==================== LOGGING SETUP ====================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("turnstile")

# ==================== DATABASE SETUP ====================
def init_db():
    """Initialize SQLite database"""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''
            CREATE TABLE IF NOT EXISTS results (
                task_id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        c.execute('''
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
        c.execute('''
            INSERT OR IGNORE INTO stats (id, total_tasks, successful_tasks, failed_tasks, avg_time)
            VALUES (1, 0, 0, 0, 0)
        ''')
        conn.commit()
        conn.close()
        logger.info("✅ Database initialized")
        return True
    except Exception as e:
        logger.error(f"❌ Database initialization error: {e}")
        return False

def save_result(task_id, data):
    """Save result to database"""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute(
            "REPLACE INTO results (task_id, data) VALUES (?, ?)",
            (task_id, json.dumps(data))
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"❌ Error saving result: {e}")

def load_result(task_id):
    """Load result from database"""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT data FROM results WHERE task_id = ?", (task_id,))
        row = c.fetchone()
        conn.close()
        if row:
            return json.loads(row[0])
        return None
    except Exception as e:
        logger.error(f"❌ Error loading result: {e}")
        return None

def update_stats(success, elapsed_time):
    """Update statistics"""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT total_tasks, successful_tasks, failed_tasks, avg_time FROM stats WHERE id = 1")
        row = c.fetchone()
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
            
            c.execute('''
                UPDATE stats 
                SET total_tasks = ?, successful_tasks = ?, failed_tasks = ?, avg_time = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = 1
            ''', (total, successful, failed, avg))
            conn.commit()
        conn.close()
    except Exception as e:
        logger.error(f"❌ Error updating stats: {e}")

def cleanup_old_results(days=1):
    """Delete results older than specified days"""
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("DELETE FROM results WHERE created_at < datetime('now', '-{} days')".format(days))
        deleted = c.rowcount
        conn.commit()
        conn.close()
        if deleted > 0:
            logger.info(f"🧹 Cleaned up {deleted} old results")
        return deleted
    except Exception as e:
        logger.error(f"❌ Error cleaning up: {e}")
        return 0

# ==================== BROWSER FINGERPRINT GENERATOR ====================
class FingerprintGenerator:
    def __init__(self):
        # Fallback user agents kung walang fake-useragent
        self.fallback_agents = [
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
            'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/119.0.0.0 Safari/537.36',
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0',
            'Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:121.0) Gecko/20100101 Firefox/121.0'
        ]
        self.screen_resolutions = [
            (1920, 1080), (1366, 768), (1536, 864), 
            (1440, 900), (1280, 720), (1600, 900)
        ]
        self.timezones = ['America/New_York', 'Europe/London', 'Asia/Tokyo', 'Australia/Sydney', 'America/Los_Angeles']
        self.languages = ['en-US,en;q=0.9', 'en-GB,en;q=0.8', 'en-CA,en;q=0.7', 'en-AU,en;q=0.6']
        self.platforms = ['Win32', 'MacIntel', 'Linux x86_64']
        
    def get_user_agent(self):
        """Get random user agent"""
        if FAKE_UA_AVAILABLE:
            try:
                return UA_GENERATOR.random
            except:
                return random.choice(self.fallback_agents)
        return random.choice(self.fallback_agents)
    
    def get_random_fingerprint(self):
        """Generate random browser fingerprint"""
        width, height = random.choice(self.screen_resolutions)
        return {
            'viewport': {'width': width, 'height': height},
            'user_agent': self.get_user_agent(),
            'timezone': random.choice(self.timezones),
            'language': random.choice(self.languages),
            'platform': random.choice(self.platforms)
        }

fingerprint_gen = FingerprintGenerator()

# ==================== BROWSER POOL MANAGEMENT ====================
class BrowserPool:
    def __init__(self, size=2):
        self.size = size
        self.pool = asyncio.Queue()
        self.playwright = None
        self.camofox_instances = []
        
    async def initialize(self):
        """Initialize browser pool with mix of browsers"""
        try:
            self.playwright = await async_playwright().start()
            browsers_initialized = 0
            
            for i in range(self.size):
                fingerprint = fingerprint_gen.get_random_fingerprint()
                
                # Try Camoufox for every other browser
                if USE_CAMOFOX and i % 2 == 0:
                    try:
                        logger.info(f"Attempting to start Camoufox browser {i+1}...")
                        camoufox = await AsyncCamoufox(
                            headless=HEADLESS,
                            viewport=fingerprint['viewport'],
                            humanize=True,
                            geoip=True,
                            timezone_id=fingerprint['timezone'],
                            locale=fingerprint['language'][:5],
                            args=[
                                '--no-sandbox',
                                '--disable-setuid-sandbox',
                                '--disable-dev-shm-usage'
                            ]
                        ).start()
                        self.camofox_instances.append(camoufox)
                        await self.pool.put((i+1, camoufox, 'camoufox', fingerprint))
                        logger.info(f"✅ Browser {i+1} (Camoufox) initialized")
                        browsers_initialized += 1
                        continue
                    except Exception as e:
                        logger.warning(f"⚠️ Camoufox failed, falling back to regular browser: {e}")
                
                # Regular Playwright browser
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
                logger.info(f"✅ Browser {i+1} (Playwright) initialized")
                browsers_initialized += 1
            
            logger.info(f"✅ Browser pool initialized with {browsers_initialized} browsers")
            return True
            
        except Exception as e:
            logger.error(f"❌ Failed to initialize browser pool: {e}")
            return False
    
    async def get_browser(self):
        """Get a browser from the pool"""
        return await self.pool.get()
    
    async def return_browser(self, item):
        """Return browser to pool"""
        await self.pool.put(item)
    
    async def cleanup(self):
        """Cleanup all browsers"""
        logger.info("🧹 Cleaning up browser pool...")
        while not self.pool.empty():
            try:
                _, browser, btype, _ = await self.pool.get()
                try:
                    await browser.close()
                except:
                    pass
            except:
                pass
        
        if self.playwright:
            await self.playwright.stop()
        
        for camoufox in self.camofox_instances:
            try:
                await camoufox.close()
            except:
                pass
        
        logger.info("✅ Browser pool cleanup complete")

# ==================== QUART APP SETUP ====================
app = Quart(__name__)
browser_pool = BrowserPool(BROWSER_COUNT)

@app.before_serving
async def startup():
    """Startup tasks"""
    logger.info("🚀 Starting Turnstile Solver API...")
    logger.info(f"📊 Camoufox Available: {CAMOFOX_AVAILABLE}")
    logger.info(f"📊 Fake-UA Available: {FAKE_UA_AVAILABLE}")
    
    # Initialize database
    if not init_db():
        logger.error("❌ Failed to initialize database")
    
    # Initialize browser pool
    success = await browser_pool.initialize()
    if not success:
        logger.warning("⚠️ Browser pool initialization had issues, but continuing...")
    
    # Start periodic cleanup
    asyncio.create_task(periodic_cleanup())
    
    logger.info("✅ Startup complete. Ready to accept requests!")

async def periodic_cleanup():
    """Run cleanup every hour"""
    while True:
        await asyncio.sleep(3600)  # 1 hour
        cleanup_old_results(1)

# ==================== TURNSTILE SOLVING LOGIC ====================
async def solve_turnstile(task_id, url, sitekey):
    """Main solving function"""
    try:
        index, browser, browser_type, fingerprint = await browser_pool.get_browser()
    except Exception as e:
        logger.error(f"❌ Failed to get browser from pool: {e}")
        save_result(task_id, {
            "status": "failed",
            "error": "No browsers available",
            "elapsed": 0
        })
        return
    
    start_time = time.time()
    context = None
    
    try:
        logger.info(f"🌐 Browser {index} ({browser_type}): Starting task {task_id} for {url}")
        
        # Create context with fingerprint
        if browser_type == 'camoufox':
            # Camoufox already has context
            context = browser
            page = await context.new_page()
        else:
            context = await browser.new_context(
                viewport=fingerprint['viewport'],
                user_agent=fingerprint['user_agent'],
                locale=fingerprint['language'][:5],
                timezone_id=fingerprint['timezone']
            )
            
            # Add anti-detection scripts
            await context.add_init_script("""
                Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
                
                // WebGL fingerprint spoofing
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
        await asyncio.sleep(3)
        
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
                    logger.info(f"Browser {index}: Found Turnstile iframe")
                    await iframe.click(timeout=5000)
                    await asyncio.sleep(2)
                    turnstile_triggered = True
                    break
            except:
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
                        logger.info(f"Browser {index}: Found Turnstile widget")
                        await widget.click(timeout=5000)
                        await asyncio.sleep(2)
                        turnstile_triggered = True
                        break
                except:
                    continue
        
        # Wait for token with exponential backoff
        token = None
        for attempt in range(30):
            try:
                # Check for token in hidden input
                token_input = page.locator('input[name="cf-turnstile-response"]').first
                if await token_input.count() > 0:
                    token = await token_input.input_value(timeout=500)
                    if token and len(token) > 20:
                        elapsed = round(time.time() - start_time, 2)
                        logger.info(f"Browser {index}: ✅ Token found after {elapsed}s")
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
                    logger.info(f"Browser {index}: ✅ Token found via JS after {elapsed}s")
                    break
                
                # Click again every few attempts
                if attempt > 5 and attempt % 3 == 0 and turnstile_triggered:
                    try:
                        iframe = page.locator('iframe[src*="challenges.cloudflare.com"]').first
                        if await iframe.count() > 0:
                            await iframe.click(timeout=2000)
                    except:
                        pass
                
                await asyncio.sleep(1)
                
            except Exception as e:
                logger.debug(f"Attempt {attempt}: {e}")
                await asyncio.sleep(1)
        
        elapsed = round(time.time() - start_time, 2)
        
        if token:
            # Get cookies
            cookies = await context.cookies()
            cookie_dict = {c['name']: c['value'] for c in cookies if c['name'] in ['cf_clearance', '__cf_bm']}
            
            result = {
                "status": "success",
                "token": token,
                "elapsed": elapsed,
                "cookies": cookie_dict,
                "browser": browser_type
            }
            save_result(task_id, result)
            update_stats(True, elapsed)
            logger.info(f"Browser {index}: ✅ Task {task_id} completed in {elapsed}s")
        else:
            result = {
                "status": "failed",
                "error": "No token received",
                "elapsed": elapsed,
                "browser": browser_type
            }
            save_result(task_id, result)
            update_stats(False, elapsed)
            logger.warning(f"Browser {index}: ❌ Task {task_id} failed after {elapsed}s")
        
    except Exception as e:
        elapsed = round(time.time() - start_time, 2)
        logger.error(f"Browser {index}: ❌ Error: {str(e)}")
        result = {
            "status": "failed",
            "error": str(e),
            "elapsed": elapsed,
            "browser": browser_type
        }
        save_result(task_id, result)
        update_stats(False, elapsed)
    
    finally:
        # Clean up context for playwright browsers only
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
    
    if not url or not sitekey:
        return jsonify({
            "error": "Missing parameters",
            "message": "Both 'url' and 'sitekey' are required"
        }), 400
    
    task_id = str(uuid.uuid4())
    
    # Save initial status
    save_result(task_id, {
        "status": "processing",
        "created": time.time(),
        "url": url,
        "sitekey": sitekey
    })
    
    # Start solving in background
    asyncio.create_task(solve_turnstile(task_id, url, sitekey))
    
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
    
    result = load_result(task_id)
    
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
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT total_tasks, successful_tasks, failed_tasks, avg_time FROM stats WHERE id = 1")
        row = c.fetchone()
        conn.close()
        if row:
            success_rate = (row[1]/row[0]*100) if row[0] > 0 else 0
            return jsonify({
                "total": row[0],
                "successful": row[1],
                "failed": row[2],
                "avg_time": round(row[3], 2),
                "success_rate": round(success_rate, 2),
                "camoufox_available": CAMOFOX_AVAILABLE
            })
    except Exception as e:
        logger.error(f"Error getting stats: {e}")
    
    return jsonify({
        "total": 0,
        "successful": 0,
        "failed": 0,
        "avg_time": 0,
        "success_rate": 0,
        "camoufox_available": CAMOFOX_AVAILABLE
    })

@app.route('/', methods=['GET'])
async def index():
    """Homepage with API documentation"""
    # Get quick stats
    stats = {"total": 0, "successful": 0}
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT total_tasks, successful_tasks FROM stats WHERE id = 1")
        row = c.fetchone()
        conn.close()
        if row:
            stats = {"total": row[0], "successful": row[1]}
    except:
        pass
    
    camoufox_status = "✅ Available" if CAMOFOX_AVAILABLE else "❌ Not Available"
    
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
                padding: 20px;
                color: #fff;
            }}
            .container {{
                max-width: 1000px;
                margin: 0 auto;
            }}
            .header {{
                text-align: center;
                margin-bottom: 30px;
            }}
            .header h1 {{
                font-size: 2.5em;
                margin-bottom: 10px;
                background: linear-gradient(45deg, #00ff87, #60efff);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
            }}
            .status-bar {{
                background: rgba(255,255,255,0.1);
                padding: 15px;
                border-radius: 10px;
                margin-bottom: 30px;
                display: flex;
                justify-content: space-around;
                flex-wrap: wrap;
            }}
            .status-item {{
                text-align: center;
                padding: 10px;
            }}
            .status-label {{
                font-size: 0.9em;
                opacity: 0.8;
                margin-bottom: 5px;
            }}
            .status-value {{
                font-size: 1.2em;
                font-weight: bold;
            }}
            .stats-grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
                gap: 20px;
                margin-bottom: 30px;
            }}
            .stat-card {{
                background: rgba(255,255,255,0.1);
                backdrop-filter: blur(10px);
                border-radius: 10px;
                padding: 20px;
                text-align: center;
            }}
            .stat-value {{
                font-size: 2em;
                font-weight: bold;
                color: #00ff87;
            }}
            .endpoint {{
                background: rgba(0,0,0,0.3);
                border-radius: 10px;
                padding: 20px;
                margin: 15px 0;
            }}
            .method {{
                display: inline-block;
                padding: 5px 10px;
                border-radius: 5px;
                background: #61affe;
                color: #fff;
                font-weight: bold;
                margin-right: 10px;
            }}
            .url {{
                font-family: monospace;
                font-size: 1.1em;
            }}
            .code {{
                background: #1e1e1e;
                color: #00ff00;
                padding: 10px;
                border-radius: 5px;
                font-family: monospace;
                margin: 10px 0;
                overflow-x: auto;
            }}
            .success {{ color: #00ff87; }}
            .warning {{ color: #ffd700; }}
            .error {{ color: #ff6b6b; }}
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>🚀 Turnstile Solver API</h1>
                <p>Full Version with All Dependencies</p>
            </div>
            
            <div class="status-bar">
                <div class="status-item">
                    <div class="status-label">Camoufox</div>
                    <div class="status-value { 'success' if CAMOFOX_AVAILABLE else 'warning' }">{camoufox_status}</div>
                </div>
                <div class="status-item">
                    <div class="status-label">Fake-UA</div>
                    <div class="status-value {'success' if FAKE_UA_AVAILABLE else 'warning'}">{'✅ Available' if FAKE_UA_AVAILABLE else '⚠️ Fallback'}</div>
                </div>
                <div class="status-item">
                    <div class="status-label">Browsers</div>
                    <div class="status-value success">{BROWSER_COUNT} Active</div>
                </div>
            </div>
            
            <div class="stats-grid">
                <div class="stat-card">
                    <div class="stat-value">{stats['total']}</div>
                    <div>Total Tasks</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{stats['successful']}</div>
                    <div>Successful</div>
                </div>
                <div class="stat-card">
                    <div class="stat-value">{BROWSER_COUNT}</div>
                    <div>Browser Pool</div>
                </div>
            </div>
            
            <h2>📡 API Endpoints</h2>
            
            <div class="endpoint">
                <span class="method">GET</span>
                <span class="url">/turnstile?url=URL&sitekey=SITEKEY</span>
                <div class="code">curl "https://antraxph-2.onrender.com/turnstile?url=https://example.com&sitekey=0x4AAAAAAAJpP4jRzOq7qLZx"</div>
                <div>Response: {{"taskId": "uuid", "status": "accepted"}}</div>
            </div>
            
            <div class="endpoint">
                <span class="method">GET</span>
                <span class="url">/result?id=TASK_ID</span>
                <div class="code">curl "https://antraxph-2.onrender.com/result?id=550e8400-e29b-41d4-a716-446655440000"</div>
                <div>Processing: {{"status": "processing"}}</div>
                <div>Success: {{"status": "success", "token": "0x4AAAAAAA..."}}</div>
            </div>
            
            <div class="endpoint">
                <span class="method">GET</span>
                <span class="url">/stats</span>
                <div class="code">curl "https://antraxph-2.onrender.com/stats"</div>
                <div>Response: {{"total": 100, "successful": 85, "success_rate": 85}}</div>
            </div>
        </div>
    </body>
    </html>
    """

@app.route('/health', methods=['GET'])
async def health():
    """Health check endpoint"""
    return jsonify({
        "status": "healthy",
        "browsers": browser_pool.pool.qsize() if browser_pool.pool else 0,
        "camoufox": CAMOFOX_AVAILABLE,
        "fake_ua": FAKE_UA_AVAILABLE,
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