FROM python:3.13-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY templates templates
ENV DATA_DIR=/data PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8099
HEALTHCHECK --interval=60s --timeout=5s --start-period=15s CMD python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8099/health',timeout=4)"
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8099","--no-access-log"]
