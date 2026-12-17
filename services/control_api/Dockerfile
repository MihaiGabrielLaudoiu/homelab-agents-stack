FROM python:3.12-slim

WORKDIR /app
COPY services/control_api/app.py /app/app.py

USER 1000
CMD ["python", "/app/app.py"]
