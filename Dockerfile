FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir 'ccxt>=4.4,<5'
COPY magi-arena/arena.py .
COPY src/flow_wave/engine.py ./src/flow_wave/engine.py
ENV PYTHONUNBUFFERED=1 ARENA_DATA=/data
CMD ["python","arena.py"]
