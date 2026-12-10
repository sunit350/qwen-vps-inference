FROM python:3.12-slim

WORKDIR /app

COPY gateway/requirements.txt ./gateway-requirements.txt
COPY database/requirements.txt ./database-requirements.txt

RUN pip install --no-cache-dir \
    -r gateway-requirements.txt \
    -r database-requirements.txt

COPY gateway/ ./gateway/
COPY database/ ./database/
COPY alembic.ini ./alembic.ini

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000

CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]