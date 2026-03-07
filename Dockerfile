FROM mcr.microsoft.com/playwright/python:v1.40.0-focal

# Install Python 3.11
RUN apt-get update && apt-get install -y software-properties-common curl && \
    add-apt-repository ppa:deadsnakes/ppa -y && \
    apt-get update && apt-get install -y python3.11 python3.11-distutils && \
    update-alternatives --install /usr/bin/python3 python3 /usr/bin/python3.11 1 && \
    curl -sS https://bootstrap.pypa.io/get-pip.py | python3.11

WORKDIR /app

COPY requirements.txt .
RUN pip3 install --upgrade pip && pip3 install -r requirements.txt

COPY . .

CMD hypercorn --bind 0.0.0.0:10000 'turnstile_solver:create_app(headless=True, useragent="Mozilla/5.0", debug=False, browser_type="chromium", thread=1, proxy_support=False)'