FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# База в /data: на Railway туда монтируется Railway Volume,
# в docker compose — том gift-data. Без тома просто живёт в контейнере.
ENV DB_PATH=/data/gifts.db
RUN mkdir -p /data

CMD ["python", "-u", "main.py"]
