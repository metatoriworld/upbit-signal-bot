FROM python:3.12-slim
WORKDIR /app
COPY requirements-bot.txt .
RUN pip install --no-cache-dir -r requirements-bot.txt
COPY telegram_bot.py .
ENV TURTLE_DB=/state/turtle.sqlite3
ENV PYTHONUNBUFFERED=1
VOLUME ["/state"]
CMD ["python", "telegram_bot.py"]
