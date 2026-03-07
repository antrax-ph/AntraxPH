FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir --prefer-binary -r requirements.txt

# Fix: chromeium -> chromium
RUN playwright install chromium
RUN playwright install firefox
RUN playwright install webkit

COPY app.py .

ENV PORT=5072

CMD python app.py