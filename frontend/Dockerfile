FROM node:20-alpine AS base

WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

COPY . .
RUN npm run build \
    && mkdir -p .next/cache \
    && chown -R 1000:1000 .next/cache

ENV NODE_ENV=production

# Run as the unprivileged `node` user (UID 1000); app files stay root-owned.
USER 1000:1000

EXPOSE 3000
# Exec form without npm so SIGTERM reaches the server process directly.
CMD ["node_modules/.bin/next", "start"]
