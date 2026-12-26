# Authentication rate limiting

Brassfern applies database-backed fixed-window limits to POST requests for:

| Endpoint | Default limit | Window |
| --- | ---: | --- |
| Login | 8 | 15 minutes |
| Signup | 5 | 1 hour |
| Password-reset request | 5 | 1 hour |
| Password-reset confirmation | 10 | 15 minutes |
| Email verification confirmation | 20 | 1 hour |
| Verification resend | 5 | 1 hour |
| Account deletion password recheck | 5 | 15 minutes |

Counters are stored in PostgreSQL, so limits are shared across web workers and restarts.
The database stores HMAC-SHA256 keys, not raw IP addresses, email addresses, usernames,
or verification/reset tokens. A blocked request receives HTTP 429 and a Retry-After header.

The deployment is expected to sit behind the Render reverse proxy. The middleware uses
the rightmost X-Forwarded-For address when BRASSFERN_TRUST_X_FORWARDED_FOR=true. Keep
this enabled only when requests can reach the app through the trusted hosting proxy;
otherwise set it to false and use REMOTE_ADDR.

## Retention

The existing five-minute GitHub Actions production cycle runs the cleanup command after migrations on `main`. If that scheduled workflow is disabled, run the following daily as a Render Cron Job (or equivalent scheduler):

```sh
python manage.py prune_rate_limit_buckets --retention-hours 48
```

The command removes stale counters only. It does not alter users, sessions, subscriptions,
profiles, or opportunity data.

## Tuning

Limits can be overridden with the BRASSFERN_RATE_LIMITS Django setting. Keep the
identity-based and IP-based controls together; removing either weakens protection
against distributed credential attacks or shared-IP abuse.
