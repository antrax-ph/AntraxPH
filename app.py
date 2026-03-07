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

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger("turnstile")

# ==================== DATABASE SETUP ====================
DB_PATH = "results.db"

def init_db():
    """Initialize SQLite database"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''
        CREATE TABLE IF NOT EXISTS results (
            task_id TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    conn.commit()
    conn.close()
    logger.info("Database initialized")

def save_result(task_id, data):
    """Save result to database"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "REPLACE INTO results (task_id, data) VALUES (?, ?)",
        (task_id, json.dumps(data))
    )
    conn.commit()
    conn.close()

def load_result(task_id):
    """Load result from database"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT data FROM results WHERE task_id = ?", (task_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return json.loads(row[0])
    return None

def cleanup_old_results(days=1):
    """Delete results older than specified days"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM results WHERE created_at < datetime('now', '-{} days')".format(days))
    deleted = c.rowcount
    conn.commit()
    conn.close()
    if deleted > 0:
        logger.info(f"Cleaned up {deleted} old results")
    return deleted

# ==================== QUART APP SETUP ====================
app = Quart(__name__)
browser_pool = asyncio.Queue()

# ==================== BROWSER POOL MANAGEMENT ====================
async def initialize_browsers(count=2):
    """Initialize browser pool on startup"""
    try:
        playwright = await async_playwright().start()
        
        for i in range(count):
            browser = await playwright.chromium.launch(
                headless=True,
                args=[
                    '--no-sandbox',
                    '--disable-setuid-sandbox',
                    '--disable-dev-shm-usage',
                    '--disable-accelerated-2d-canvas',
                    '--disable-gpu',
                    '--window-size=1920,1080'
                ]
            )
            await browser_pool.put((i+1, browser, playwright))
            logger.info(f"Browser {i+1} initialized")
        
        logger.info(f"Browser pool ready with {count} browsers")
        return True
    except Exception as e:
        logger.error(f"Failed to initialize browsers: {e}")
        return False

@app.before_serving
async def startup():
    """Startup tasks"""
    logger.info("Starting application...")
    init_db()
    await initialize_browsers(2)
    
    # Start periodic cleanup
    asyncio.create_task(periodic_cleanup())

async def periodic_cleanup():
    """Run cleanup every hour"""
    while True:
        await asyncio.sleep(3600)  # 1 hour
        cleanup_old_results(1)

# ==================== TURNSTILE SOLVING LOGIC ====================
async def solve_turnstile(task_id, url, sitekey):
    """Main solving function"""
    index, browser, playwright = await browser_pool.get()
    start_time = time.time()
    context = None
    
    try:
        logger.info(f"Browser {index}: Starting task {task_id} for {url}")
        
        # Create context with realistic settings
        context = await browser.new_context(
            viewport={'width': 1920, 'height': 1080},
            user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
        )
        
        # Add anti-detection script
        await context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
            Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
            Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
        """)
        
        page = await context.new_page()
        
        # Navigate to URL
        await page.goto(url, wait_until='domcontentloaded', timeout=30000)
        await asyncio.sleep(3)
        
        # Try to find and click Turnstile
        turnstile_found = False
        
        # Look for iframe
        try:
            iframe_selectors = [
                'iframe[src*="challenges.cloudflare.com"]',
                'iframe[src*="turnstile"]',
                'iframe[title*="widget"]'
            ]
            
            for selector in iframe_selectors:
                iframe = page.locator(selector).first
                if await iframe.count() > 0:
                    logger.info(f"Browser {index}: Found Turnstile iframe")
                    await iframe.click(timeout=5000)
                    await asyncio.sleep(2)
                    turnstile_found = True
                    break
        except Exception as e:
            logger.debug(f"Iframe click error: {e}")
        
        # Look for direct widget
        if not turnstile_found:
            try:
                widget_selectors = ['.cf-turnstile', '[data-sitekey]', 'div[class*="turnstile"]']
                for selector in widget_selectors:
                    widget = page.locator(selector).first
                    if await widget.count() > 0:
                        logger.info(f"Browser {index}: Found Turnstile widget")
                        await widget.click(timeout=5000)
                        await asyncio.sleep(2)
                        turnstile_found = True
                        break
            except Exception as e:
                logger.debug(f"Widget click error: {e}")
        
        # Wait for token
        token = None
        for attempt in range(30):
            try:
                # Check for token in hidden input
                token_input = page.locator('input[name="cf-turnstile-response"]').first
                if await token_input.count() > 0:
                    token = await token_input.input_value(timeout=500)
                    if token and len(token) > 10:
                        elapsed = round(time.time() - start_time, 3)
                        logger.info(f"Browser {index}: Solved in {elapsed}s")
                        break
                
                # Check via JavaScript
                token = await page.evaluate("""
                    () => {
                        const inputs = document.querySelectorAll('input[name="cf-turnstile-response"]');
                        for (const input of inputs) {
                            if (input.value && input.value.length > 10) return input.value;
                        }
                        return null;
                    }
                """)
                if token:
                    elapsed = round(time.time() - start_time, 3)
                    logger.info(f"Browser {index}: Solved via JS in {elapsed}s")
                    break
                    
            except Exception as e:
                logger.debug(f"Attempt {attempt}: {e}")
            
            # Click again every few attempts
            if attempt % 5 == 0 and attempt > 0 and turnstile_found:
                try:
                    iframe = page.locator('iframe[src*="challenges.cloudflare.com"]').first
                    if await iframe.count() > 0:
                        await iframe.click(timeout=2000)
                except:
                    pass
            
            await asyncio.sleep(1)
        
        elapsed = round(time.time() - start_time, 3)
        
        if token:
            save_result(task_id, {
                "status": "success",
                "token": token,
                "elapsed": elapsed
            })
            logger.info(f"Browser {index}: Task {task_id} completed successfully")
        else:
            save_result(task_id, {
                "status": "failed",
                "error": "No token received",
                "elapsed": elapsed
            })
            logger.warning(f"Browser {index}: Task {task_id} failed after {elapsed}s")
        
    except Exception as e:
        elapsed = round(time.time() - start_time, 3)
        logger.error(f"Browser {index}: Error: {str(e)}")
        save_result(task_id, {
            "status": "failed",
            "error": str(e),
            "elapsed": elapsed
        })
    
    finally:
        # Clean up
        if context:
            try:
                await context.close()
            except:
                pass
        
        # Return browser to pool
        await browser_pool.put((index, browser, playwright))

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
        "created": time.time()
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
            "elapsed": result.get("elapsed", 0)
        })
    
    return jsonify({"error": "Unknown result"}), 500

@app.route('/', methods=['GET'])
@app.route('/index.html', methods=['GET'])
async def index():
    """Homepage with API documentation"""
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>Turnstile Solver API</title>
        <style>
            * {
                margin: 0;
                padding: 0;
                box-sizing: border-box;
            }
            body {
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
                min-height: 100vh;
                padding: 40px 20px;
                color: #333;
            }
            .container {
                max-width: 900px;
                margin: 0 auto;
                background: white;
                border-radius: 20px;
                box-shadow: 0 20px 60px rgba(0,0,0,0.3);
                overflow: hidden;
            }
            .header {
                background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
                color: white;
                padding: 40px;
                text-align: center;
            }
            .header h1 {
                font-size: 2.5em;
                margin-bottom: 10px;
            }
            .header p {
                font-size: 1.2em;
                opacity: 0.9;
            }
            .content {
                padding: 40px;
            }
            .section {
                margin-bottom: 30px;
                padding: 20px;
                background: #f8f9fa;
                border-radius: 10px;
            }
            .section h2 {
                color: #667eea;
                margin-bottom: 15px;
            }
            .code-block {
                background: #2d2d2d;
                color: #00ff00;
                padding: 15px;
                border-radius: 8px;
                font-family: 'Courier New', monospace;
                margin: 10px 0;
                overflow-x: auto;
            }
            .endpoint {
                background: #e9ecef;
                padding: 10px;
                border-radius: 5px;
                font-family: monospace;
                margin: 5px 0;
            }
            .status-badge {
                display: inline-block;
                padding: 5px 10px;
                border-radius: 5px;
                font-size: 0.9em;
                font-weight: bold;
            }
            .status-success {
                background: #d4edda;
                color: #155724;
            }
            .status-info {
                background: #cce5ff;
                color: #004085;
            }
            footer {
                text-align: center;
                padding: 20px;
                color: #666;
                border-top: 1px solid #dee2e6;
            }
        </style>
    </head>
    <body>
        <div class="container">
            <div class="header">
                <h1>🚀 Turnstile Solver API</h1>
                <p>Simple, reliable, and ready to use</p>
            </div>
            
            <div class="content">
                <div class="section">
                    <h2>📡 System Status</h2>
                    <p>
                        <span class="status-badge status-success">✅ API Online</span>
                        <span class="status-badge status-info">🔄 2 Browsers Ready</span>
                    </p>
                </div>

                <div class="section">
                    <h2>📝 How to Use</h2>
                    
                    <h3>1. Submit a Task</h3>
                    <div class="endpoint">GET /turnstile?url=YOUR_URL&sitekey=SITEKEY</div>
                    <div class="code-block">
                        curl "https://antraxph-2.onrender.com/turnstile?url=https://example.com&sitekey=0x4AAAAAAAJpP4jRzOq7qLZx"
                    </div>
                    <p>Response:</p>
                    <div class="code-block">
{
  "taskId": "550e8400-e29b-41d4-a716-446655440000",
  "status": "accepted"
}
                    </div>

                    <h3>2. Check Result</h3>
                    <div class="endpoint">GET /result?id=TASK_ID</div>
                    <div class="code-block">
                        curl "https://antraxph-2.onrender.com/result?id=550e8400-e29b-41d4-a716-446655440000"
                    </div>
                    
                    <p>Processing Response:</p>
                    <div class="code-block">
{
  "status": "processing"
}
                    </div>

                    <p>Success Response:</p>
                    <div class="code-block">
{
  "status": "success",
  "token": "0x4AAAAAAA...",
  "elapsed": 12.34
}
                    </div>
                </div>

                <div class="section">
                    <h2>⚡ Features</h2>
                    <ul style="list-style-type: none; padding-left: 0;">
                        <li>✅ ✓ 2 browsers ready to solve</li>
                        <li>✅ ✓ SQLite database for storing results</li>
                        <li>✅ ✓ Auto-cleanup of old results</li>
                        <li>✅ ✓ Anti-detection scripts included</li>
                        <li>✅ ✓ Multiple click strategies</li>
                    </ul>
                </div>
            </div>
            
            <footer>
                Deployed on Render • Free tier (may spin down after inactivity)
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
        "browsers": browser_pool.qsize(),
        "timestamp": time.time()
    })

# ==================== CLEANUP ====================
@app.after_serving
async def shutdown():
    """Cleanup on shutdown"""
    logger.info("Shutting down...")
    while not browser_pool.empty():
        try:
            _, browser, playwright = await browser_pool.get()
            await browser.close()
            await playwright.stop()
        except:
            pass
    logger.info("Cleanup complete")

# ==================== MAIN ====================
if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5072))
    app.run(host='0.0.0.0', port=port)