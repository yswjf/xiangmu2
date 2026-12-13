# 前端独立部署镜像：静态托管 + API 反向代理（与后端解耦，无需 CORS）
ARG BASE_IMAGE=nginx:alpine
FROM ${BASE_IMAGE}

COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY . /usr/share/nginx/html

EXPOSE 8080

HEALTHCHECK --interval=20s --timeout=5s --retries=5 \
  CMD wget -qO- http://127.0.0.1:8080/ >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
