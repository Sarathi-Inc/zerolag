FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.7.8 /uv /bin/uv
WORKDIR /agent
COPY pyproject.toml ./
RUN uv pip install --system --no-cache -r pyproject.toml

COPY . .
RUN useradd --uid 10001 --no-create-home agent && mkdir -p data && chown agent data
USER agent

EXPOSE 8000
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]
