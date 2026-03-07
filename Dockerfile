FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

RUN playwright install chromium

COPY *.py ./

RUN mkdir -p /app/data

EXPOSE 5072

CMD python api_solver_final.py --host 0.0.0.0 --port 5072 --thread 2 --debug