FROM python:3.13-slim
WORKDIR /app
COPY pyproject.toml ./
COPY calendar_mcp ./calendar_mcp
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir /data && chown app /data
USER app
ENV HOST=0.0.0.0 DB_PATH=/data/calendar.db
EXPOSE 8000
CMD ["uvicorn", "calendar_mcp.server:build_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
