# papaia Flow shipped providers

## Tests against real servers

The unit tests run with `make test`. The server tests of `mail` (IMAP), `mqtt`
and `sql` (also with `verify-full` TLS) need real servers and skip without
them. `make test-providers-live` starts throw-away servers pinned by digest
(`deploy/compose/providers`), makes a CA, the server certificates and every
password per run, runs `test_mail_inbox.py`, `test_mqtt.py`, `test_sql.py`
and `test_sql_tls.py` and fails when a single test is skipped. It needs
Docker; ports bind to `127.0.0.1` only and everything is removed at the end.
CI runs it nightly and on every push to `releases/**`
(`.github/workflows/providers.yml`).

On a shared host, `FLOW_PROVIDER_PROJECT`, `FLOW_PROVIDER_PORT_BASE` (four
ports from there) and `FLOW_PROVIDER_SUBNET` fix the compose project name,
the host ports and the subnet.
