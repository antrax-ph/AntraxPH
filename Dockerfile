# Use an image with Python 3.11 and Playwright pre-installed
FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

# No need to install Python, it's already 3.11 in this image
WORKDIR /app

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Copy the rest of the application
COPY . .

# Command to run the application
CMD hypercorn --bind 0.0.0.0:10000 'turnstile_solver:create_app(headless=True, useragent="Mozilla/5.0", debug=False, browser_type="chromium", thread=1, proxy_support=False)'