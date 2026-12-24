FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir 'ccxt>=4.4,<5'
COPY chatgpt_aurora/engine.py .
ENV PYTHONUNBUFFERED=1 AURORA_DATA=/data
CMD ["python","engine.py"]
