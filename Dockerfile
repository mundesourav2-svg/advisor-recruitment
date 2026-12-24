FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY data data
RUN useradd --system app && mkdir /data && chown app /data
USER app
ENV DB_PATH=/data/recruitment.db PORT=8000
EXPOSE 8000
# One worker on purpose: the call engine runs inside the web process.
CMD ["sh", "-c", "uvicorn app.main:create_app --factory --host 0.0.0.0 --port $PORT"]
