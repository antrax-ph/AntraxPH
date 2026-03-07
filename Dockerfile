FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements first for better caching
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# Install browsers
RUN playwright install chromium
RUN playwright install firefox
RUN playwright install webkit

# Copy all Python files
COPY *.py ./

# Create directory for database
RUN mkdir -p /app/data

# Expose port
EXPOSE 5072

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/app/data/results.db

# Run the application (using api_solver_fix.py)
CMD python api_solver_fix.py --host 0.0.0.0 --port 5072 --thread 2 --debug