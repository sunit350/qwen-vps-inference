FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

WORKDIR /app

COPY gateway/requirements.txt ./gateway-requirements.txt
COPY database/requirements.txt ./database-requirements.txt
COPY requirements.constraints.txt ./

RUN pip install --no-cache-dir \
    -c requirements.constraints.txt \
    -r gateway-requirements.txt \
    -r database-requirements.txt

COPY gateway/ ./gateway/
COPY database/ ./database/
COPY alembic.ini ./alembic.ini

RUN useradd --create-home appuser
USER appuser

EXPOSE 8000

CMD ["uvicorn", "gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
