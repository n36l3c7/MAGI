# syntax=docker/dockerfile:1

FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# Unprivileged nginx: runs as the `nginx` user and listens on 8080.
FROM nginxinc/nginx-unprivileged:stable-alpine AS runtime
ENV MAGI_API_UPSTREAM=http://api:8000 \
    MAGI_MAX_UPLOAD_MB=50 \
    NGINX_ENVSUBST_FILTER=^MAGI_
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
