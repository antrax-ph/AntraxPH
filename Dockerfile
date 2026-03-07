FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

RUN playwright install chromium

# I-check kung ano ang actual filename
COPY *.py ./

RUN mkdir -p /app/data

EXPOSE 5072

CMD python api_solver_fix.py --host 0.0.0.0 --port 5072 --thread 2 --debug