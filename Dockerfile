FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y libpq-dev gcc && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy toàn bộ code vào
COPY . .

# Tạo folder temp và cấp quyền (quan trọng)
RUN mkdir -p /app/app/temp_uploads && chmod 777 /app/app/temp_uploads

# Mở cổng API
EXPOSE 8000