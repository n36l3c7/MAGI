# syntax=docker/dockerfile:1

FROM docker.io/library/node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

# Unprivileged nginx: runs as the `nginx` user and listens on 8080 (and on 8443
# when a certificate is mounted).
FROM docker.io/nginxinc/nginx-unprivileged:stable-alpine AS runtime
ENV MAGI_API_UPSTREAM=http://api:8000 \
    MAGI_MAX_UPLOAD_MB=50 \
    MAGI_WEB_TRUSTED_PROXIES= \
    NGINX_ENVSUBST_FILTER=^MAGI_
COPY nginx/security-headers.conf /etc/nginx/snippets/security-headers.conf
COPY --chmod=755 nginx/10-magi-trusted-proxies.sh /docker-entrypoint.d/10-magi-trusted-proxies.sh
COPY --chmod=755 nginx/11-magi-tls.sh /docker-entrypoint.d/11-magi-tls.sh
COPY nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1
