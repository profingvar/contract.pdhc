FROM nginx:alpine
# Build context is the app dir (#998), so paths are relative to it.
COPY web/nginx.conf /etc/nginx/conf.d/default.conf
COPY web/dist/ /usr/share/nginx/html/
# The manuals served at /docs/ (nginx.conf: alias /usr/share/nginx/docs/).
COPY docs/ /usr/share/nginx/docs/
