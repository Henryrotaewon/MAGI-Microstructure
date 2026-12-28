FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir 'ccxt>=4.4,<5'
COPY chatgpt_aurora/engine.py .
COPY chatgpt_aurora/research/forward.py chatgpt_aurora/research/observer.py chatgpt_aurora/research/autonomous.py ./
ENV PYTHONUNBUFFERED=1 AURORA_DATA=/data
CMD ["python","engine.py"]
