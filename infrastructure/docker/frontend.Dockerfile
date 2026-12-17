FROM node:22-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
ARG VITE_ENTRA_CLIENT_ID=
ARG VITE_ENTRA_API_SCOPE=
ENV VITE_ENTRA_CLIENT_ID=${VITE_ENTRA_CLIENT_ID} \
    VITE_ENTRA_API_SCOPE=${VITE_ENTRA_API_SCOPE}
RUN npm run build

FROM nginx:1.27-alpine
COPY infrastructure/docker/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
RUN sed -i \
      -e 's|/run/nginx.pid|/tmp/nginx.pid|' \
      -e 's|/etc/nginx/conf.d/\*.conf|/tmp/nginx-conf/*.conf|' \
      /etc/nginx/nginx.conf \
    && rm -f /docker-entrypoint.d/10-listen-on-ipv6-by-default.sh /docker-entrypoint.d/30-tune-worker-processes.sh \
    && mkdir -p /tmp/nginx-conf \
    && chown -R nginx:nginx /var/cache/nginx /usr/share/nginx/html /tmp/nginx-conf
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp/nginx-conf
USER nginx
EXPOSE 8080
