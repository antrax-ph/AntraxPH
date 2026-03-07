# Tamang Playwright image na may Python 3.11
FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

# I-install ang Python packages
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# I-install ang browsers
RUN playwright install chromium

COPY . .

CMD hypercorn --bind 0.0.0.0:10000 'turnstile_solver:create_app(headless=True, useragent="Mozilla/5.0", debug=False, browser_type="chromium", thread=1, proxy_support=False)'