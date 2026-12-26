FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY data ./data
COPY app ./app
COPY evals ./evals
COPY tests ./tests
COPY scripts ./scripts
COPY README.md ARCHITECTURE.md SUBMISSION_GUIDE.md VERIFICATION.md SUBMISSION_REVIEW.md ./

ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT}"]
