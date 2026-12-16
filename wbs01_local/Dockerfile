FROM python:3.13-alpine
RUN apk add --no-cache tzdata && pip install --no-cache-dir "paho-mqtt>=2.1,<3"
COPY wbs01.py /app/wbs01.py
CMD ["python3", "-u", "/app/wbs01.py"]
