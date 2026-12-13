FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /bin/uv
WORKDIR /app
COPY . .
RUN uv sync --frozen
CMD ["sh", "-c", "uv run streamlit run app.py --server.port ${PORT:-8501} --server.address 0.0.0.0"]
