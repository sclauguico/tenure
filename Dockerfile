FROM python:3.12-slim
RUN pip install --no-cache-dir uv==0.5.*
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY . .
RUN uv sync --frozen --no-dev && useradd -m app
USER app
ENV PATH="/app/.venv/bin:$PATH"
