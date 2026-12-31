# E-mail

MAGI sends e-mail for two things only: password recovery and alerts. It is off until an
administrator sets it up.

**What never leaves by mail.** Nothing of a session or a document: no title, no question, no
answer, no tool argument, no name of another user or of a provider, nothing marked with a TLP
level. An alert says what kind of thing happened in words, gives a link into MAGI and the time.
Following the link needs a login.

**Setup.** Set `MAGI_PUBLIC_URL` (without it there is no recovery and no alert). Then, as an
administrator holding every permission (who says where mail goes can read recovery links),
confirming with your password or MFA code, set the SMTP server (`PATCH /api/v1/settings/mail`): host, port, security
(`starttls`, `tls`, or `none` for a server on the same machine unless `allow_insecure` is
set), optional username and password, sender. TLS certificates are always verified. Send a
test message (`POST /api/v1/settings/mail/test`), then enable. The password is stored
encrypted with `MAGI_SECRET_KEY` and `rotate-secret-key` encrypts it again. Each account needs
an e-mail address: an administrator sets it, or the user changes their own with their password
(both the old and the new address are told).

**Limits.** Recovery: 5 requests per 15 minutes and client address (IPv6: per /64); per
username 3 per hour from one address and 10 per day in all; 10 recovery mails per day and
account.
Alerts: one per kind and user every 10 minutes (the others are not mailed; they stay in MAGI),
20 per user and day, `mail_max_per_hour` (default 200) in all; over it, they wait. Recovery
mails and security notices do not share that cap: they have their own, 30 per hour. A mail
that fails is retried after 1, 5 and 30 minutes, then dropped; a recovery mail expires with
its link, the others after a day.

**Several processes.** Every API process sends from the same queue, each mail by one of them.
If a process is killed while sending, that mail is not sent again (it may already have gone
out): ask again. A server that times out after accepting a message can receive it twice.

What users see (password recovery and alerts) is under
[Notifications and e-mail](../guide/notifications.md).
