FROM python:3.13-slim

RUN pip install --no-cache-dir uv
WORKDIR /srv

# Copy the dependency list first. Docker then reuses this slow layer
# whenever only our own code has changed.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache

COPY app ./app

# Not root, so a break-in gets fewer permissions. A number, because Kubernetes
# can only confirm "runAsNonRoot" from a number.
USER 10001
EXPOSE 8080
CMD [".venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
