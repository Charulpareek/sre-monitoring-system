FROM python:3.10

WORKDIR /app

COPY . .

RUN pip install --no-cache-dir psutil requests rich

CMD ["python", "main.py"]