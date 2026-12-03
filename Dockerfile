FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN python -m scripts.generate_data && useradd -m app && chown -R app /app
USER app
CMD exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}
