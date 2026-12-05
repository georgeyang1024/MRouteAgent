FROM node:22-bookworm-slim AS panel
WORKDIR /build/frontend
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends git libgomp1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /opt/mrouteagent
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
COPY --from=panel /build/src/mrouteagent/static/ src/mrouteagent/static/
RUN pip install --no-cache-dir .

ENV MROUTEAGENT_HOME=/var/lib/mrouteagent
RUN useradd --create-home --user-group agent \
    && install -d -m 0700 -o agent -g agent "$MROUTEAGENT_HOME" /workspace
USER agent
WORKDIR /workspace
CMD ["mrouteagent", "serve", "--host", "0.0.0.0", "--port", "8730"]
