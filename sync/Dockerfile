FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY schema.sql sync.py aplicar_prioridade_zoho.py ./
CMD ["python", "-u", "sync.py"]
