FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# I-verify na naka-install ang playwright browsers
RUN python -m playwright install chromium

COPY . .

CMD hypercorn --bind 0.0.0.0:10000 'turnstile_solver:create_app(headless=True, useragent="Mozilla/5.0", debug=False, browser_type="chromium", thread=1, proxy_support=False)'