# Headers + short timeouts for ordinary (non-SSE) proxied locations.
#
# Do NOT include this from the SSE location: Nginx rejects a duplicated
# proxy_read_timeout, and the SSE location must use its own longer values.
# The SSE location includes proxy_headers.inc directly instead.
include /etc/nginx/conf.d/proxy_headers.inc;

proxy_connect_timeout 5s;
proxy_read_timeout    30s;
proxy_send_timeout    30s;
