FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

RUN playwright install chromium

# Check kung ano ang actual filename
# Pwedeng api_solver.py or api_solver_fix.py
COPY api_solver_fix.py .  # Baguhin ito sa actual filename

RUN mkdir -p /app/data

EXPOSE 5072

ENV PYTHONUNBUFFERED=1
ENV DB_PATH=/app/data/results.db

CMD python api_solver_fix.py --host 0.0.0.0 --port 5072 --thread 2 --debug