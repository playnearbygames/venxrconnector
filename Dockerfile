# venxr: one image with the FastAPI backend, the tool services and the built React frontend.

# ---- Frontend build ----
FROM node:22-bookworm-slim AS frontend
WORKDIR /app/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
ARG VITE_PUBLIC_URL=https://mcp.venxr.ai
ARG VITE_PALETTE=graphite
ENV VITE_PUBLIC_URL=$VITE_PUBLIC_URL VITE_PALETTE=$VITE_PALETTE
RUN npm run build

# ---- Backend ----
FROM python:3.11-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 NODE_ENV=production PIP_NO_CACHE_DIR=1
WORKDIR /app/backend

COPY backend/pyproject.toml ./
COPY backend/tools/meta_tools/requirements.txt tools/meta_tools/requirements.txt
COPY backend/tools/google_tools/requirements.txt tools/google_tools/requirements.txt
COPY backend/tools/connectors/requirements.txt tools/connectors/requirements.txt
RUN pip install . -r tools/meta_tools/requirements.txt -r tools/google_tools/requirements.txt \
    -r tools/connectors/requirements.txt \
 && pip uninstall -y venxr-backend

COPY backend/ ./
COPY --from=frontend /app/frontend/dist /app/frontend/dist

RUN useradd --create-home --uid 10001 venxr && chown -R venxr /app
USER venxr

EXPOSE 8000
# --proxy-headers: trust X-Forwarded-For from the platform's load balancer for real client IPs (rate limits).
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*' --no-server-header"]
