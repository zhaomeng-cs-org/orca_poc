# Shared proxy headers for both upstreams. Every location that proxies must
# include this file so identity, tracing and client IP are consistent between
# admin-svc and query-svc.
#
# 不能动：the Authorization header is forwarded by default. Do not add a
# proxy_set_header for it with an empty value — that would strip the bearer
# token and turn every request into 401.
proxy_http_version 1.1;
proxy_set_header Connection        "";

proxy_set_header Host              $host;
proxy_set_header X-Real-IP         $remote_addr;
proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto $scheme;

# Propagate the request id we resolved with the map (client value or $request_id).
proxy_set_header X-Request-ID      $smq_request_id;

# W3C trace context. Pass it through untouched; if there is no tracing backend
# yet the headers are simply ignored by the app.
proxy_set_header traceparent       $http_traceparent;
proxy_set_header tracestate        $http_tracestate;
