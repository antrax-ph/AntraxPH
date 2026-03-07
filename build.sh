#!/bin/bash
apt-get update
apt-get install -y libnss3 libnspr4 libatk-bridge2.0-0 libdrm2 libxkbcommon0 libgbm1 libasound2
pip install -r requirements.txt
playwright install chromium
playwright install-deps