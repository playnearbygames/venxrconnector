FROM node:22-bookworm-slim AS build
WORKDIR /app
COPY package*.json ./
RUN npm ci
COPY tsconfig.json ./
COPY src ./src
RUN npm run build && npm prune --omit=dev

FROM node:22-bookworm-slim
WORKDIR /app
ENV NODE_ENV=production

# Python 3.11 (Debian bookworm) for the Meta and Google tools helpers (meta_tools/, google_tools/),
# both installed into the one .venv-meta-mcp folder the app looks for.
RUN apt-get update && apt-get install -y --no-install-recommends python3 python3-venv \
  && rm -rf /var/lib/apt/lists/*
COPY meta_tools/requirements.txt ./meta_tools/requirements.txt
COPY google_tools/requirements.txt ./google_tools/requirements.txt
RUN python3 -m venv .venv-meta-mcp \
  && .venv-meta-mcp/bin/pip install --no-cache-dir \
       -r meta_tools/requirements.txt -r google_tools/requirements.txt

COPY --from=build /app/node_modules ./node_modules
COPY --from=build /app/dist ./dist
COPY package.json ./
COPY migrations ./migrations
COPY meta_tools ./meta_tools
COPY google_tools ./google_tools
EXPOSE 3000
CMD ["node", "dist/index.js"]
