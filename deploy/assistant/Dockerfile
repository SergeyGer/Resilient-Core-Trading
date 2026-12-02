FROM python:3.12-slim

WORKDIR /app
COPY services/assistant/assistant.py /app/assistant.py
COPY contracts/assistant /app/contracts/assistant
COPY fixtures/v2_incidents/corpus-v1.json /app/fixtures/corpus-v1.json

RUN useradd --uid 65532 --no-create-home --shell /usr/sbin/nologin assistant \
    && chmod -R a+rX /app

EXPOSE 8080
CMD ["python", "/app/assistant.py"]
