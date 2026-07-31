FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml ./
COPY backend ./backend
COPY scripts ./scripts
RUN pip install --no-cache-dir .
RUN groupadd --system waypoint \
    && useradd --system --gid waypoint --home-dir /app waypoint \
    && mkdir -p /data /workspace/demo_workspace \
    && python scripts/create_demo_workspace.py /workspace/demo_workspace \
    && chown -R waypoint:waypoint /data /workspace
ENV PYTHONPATH=/app/backend
ENV DATABASE_URL=sqlite:////data/workflow_history.db
ENV OLLAMA_ENABLED=false
USER waypoint
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
