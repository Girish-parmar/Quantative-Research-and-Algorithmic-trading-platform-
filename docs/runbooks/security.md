# Security review

Last done: 2026-12-28 (T102). Do it again before each new version on a server, and at least once a month.

## The scans

From the project folder:

```sh
# 1. The libraries of the server part and of the pages
cd backend && uv export --frozen --all-groups --no-emit-project -o /tmp/libraries.txt -q
uvx pip-audit -r /tmp/libraries.txt --disable-pip     # torch has its own place, so ask for it by its number:
echo "torch==2.16.0" > /tmp/torch.txt && uvx pip-audit -r /tmp/torch.txt --no-deps --disable-pip
cd ../frontend && npm audit

# 2. The containers (first build them). A scanner gets a saved file, never the control of Docker.
mkdir -p /tmp/scan && docker save quantdesk-api -o /tmp/scan/api.tar        # also: quantdesk-frontend, and the images of postgres and redis
docker run --rm -v /tmp/scan:/scan:ro aquasec/trivy image --input /scan/api.tar --severity HIGH,CRITICAL

# 3. Forgotten secrets in all files and in the whole history (.env stays out of it)
# It says 2 today: see "Gone since this review".
docker run --rm --network none -v "$PWD/..:/code:ro" -e GIT_CONFIG_COUNT=1 -e GIT_CONFIG_KEY_0=safe.directory \
  -e GIT_CONFIG_VALUE_0=/code ghcr.io/gitleaks/gitleaks git /code --redact \
  --log-opts="--all -- . :(exclude).env*"
```

The rest runs with the tests: `test_permissions.py` (every route and every role), `test_access.py` (login),
`test_hostile_input.py` (bad text in every input), `test_planted_secrets.py` (log, database, Redis, files, answers) and
the browser tests, which search the log of every container and the built pages at the end of each run.

## What to do with a finding

1. Is there a repaired version? Take it, run the tests, build again.
2. Is it in something that the app never uses? Remove that.
3. Otherwise find out whether anybody can reach it here. Write the reason in the table below. If it can be reached,
   stop the server until there is a repair.

## High and critical findings that are left (2026-12-28)

For none of them is there a repaired version. None can be reached in this app. An attacker would first need to run
own programs inside a container, and there every container of the server has no rights, cannot get new ones and cannot
change its own files.

| Where | Finding | Why it cannot be used here |
|---|---|---|
| App: `libc6`, `libc-bin` | CVE-2026-146838: too little room for letters of the character sets CP1255 and CP1258 | Only with the language setting yi_US. The containers use C.UTF-8. |
| App: `libkrb5` (4 packages) | CVE-2026-137717, -144713, -144715: faults of a Kerberos server | There is no Kerberos. The backup program only brings the library with it. |
| App: `libuuid1` | CVE-2026-76642, -78408, -78409, -78410: faults of `mount` and `nsenter` | Both programs were removed. Only the library for random numbers is left. |
| App: `libtinfo6`, `ncurses-base` | CVE-2025-69720: fault of the program `infocmp` | The program was removed. |
| App: `libacl1` | CVE-2026-54369: a program with more rights can be led to another file | No program with more rights runs, and the files cannot be changed. |
| App: `dpkg` | CVE-2026-91094: unpacking the source code of a Debian package | Never done. The app has no right to install anything. |
| Web server: `go-jose` v3 | CVE-2026-116587: a made-up key costs much computing time | Only when Caddy gives out certificates to others or checks such keys. Here it does neither. |
| PostgreSQL: `gosu` | CVE-2025-68121 (critical) and 29 more in the Go language: encrypted connections, web, pictures | `gosu` only changes the user at the start, and makes no connection. On the server it does not run at all. |
| PostgreSQL, Redis: `busybox` | CVE-2026-124747, -140044, -38754: `wget` over FTP, a small web server, a shell that reads foreign text | None of the three is used, and the stores cannot reach the internet. |

## Gone since this review

- The image of the app had perl, pip, apt, mount and login tools. 73 findings became 22.
- The web server is built again from the newest Caddy (2.11.9) with a repaired Go and two repaired libraries, because no
  newer Caddy exists. 22 findings became 1. When a newer Caddy brings these versions, that part of
  `infra/Dockerfile.frontend` can go.
- The secret scan found two texts. Both are harmless: a made-up page number of a test, and the phone code of a person
  that existed only during one test. Tests do not print such codes any more.

## If a key was seen by somebody else

1. Alpaca: make new keys on its website, which ends the old ones. Then page Brokers: disconnect, and connect again.
2. A person: page Settings, People, "New login". All old sessions of this person end.
3. `MASTER_KEY`: put a new one into `.env` and start the app again. Then nothing stored can be read: connect the brokers
   again, and give each person a new login with the command `reset-login` in place of `create-owner` in step 3 of [server.md](server.md).
4. Look at the page Settings, "Who changed what", for things that nobody of you did.
