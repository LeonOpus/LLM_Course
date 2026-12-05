FROM python:3.11.7-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 BANK_DB_PATH=/var/lib/bank-rag/bank.sqlite3
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 bank \
    && useradd --uid 10001 --gid bank --no-create-home bank \
    && install -d -o bank -g bank /var/lib/bank-rag
COPY app app
COPY web web
COPY data data
USER bank
