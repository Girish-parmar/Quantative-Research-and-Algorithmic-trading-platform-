# Copies: save, check and restore

One copy holds everything: the database, the price files (also your own), the simulated accounts and the state of
the emergency stop. It is encrypted. It does **not** hold `MASTER_KEY` or the password for the copies.

## Once

```
(umask 077; openssl rand -base64 32 > ~/.quantdesk-backup-key)
```

Put this password **and** `MASTER_KEY` into your password manager. Without them, nobody can use a copy: a thief
cannot, and you cannot either.

## Every night

On a server, first tell the script which files it uses. Run `crontab -e` and add (the time is the time of the server;
choose one when the US market is closed):

```
COMPOSE_FILES=infra/docker-compose.yml infra/docker-compose.prod.yml
BACKUP_TO=copies@another-computer:quantdesk
BACKUP_PING=https://the-address-your-monitor-gave-you
30 5 * * * /path/to/project/infra/backup.sh save
```

- `BACKUP_TO` is a second place: another computer (with an SSH key), or the folder of another disk. A copy on the same
  disk is lost together with the disk.
- Give the server only the right to add files there, not to delete them. Then somebody who breaks into the server
  cannot remove your copies.
- `BACKUP_PING` is opened after each good copy. A monitor that waits for it tells you when a copy is missing.

## Every month: does it really work?

```
infra/backup.sh check FILE
```

Better: do a whole restore on another computer, as below, but without connecting it to a broker.

## Restore

1. **Turn the old computer off for good.** Two of them must never trade the same account.
2. On the new computer: the same version of the project, `.env` with the **old** `MASTER_KEY` and new passwords, and the
   file with the password for the copies. The app must be empty and not running.
3. `COMPOSE_FILES="infra/docker-compose.yml infra/docker-compose.prod.yml" infra/backup.sh restore FILE`
   (on your own computer, leave out `COMPOSE_FILES`)
4. It must end with: `The ledger, the broker and the stored secrets agree.` Then start the app.

It only restores into an empty app, and it starts no trading.

| It says | It means | Do this |
|---|---|---|
| `already has data` | The app on this computer is not empty. | Check that you are on the right computer. To begin again there: `docker compose ... down --volumes` deletes everything of it. |
| `cannot be read: is MASTER_KEY the old one?` | Another key was used. | Put the old key into `.env`. If it is lost: connect the brokers again and make a new login with `reset-login`. |
| `not in our records`, or cash that is different | The broker went on after the copy was made. | This is normal when you traded after the copy. New entries stay blocked. Compare with the broker's own page and add what is missing on the page Portfolio. |
| `This copy is not whole`, `damaged` | The file was cut or changed. | Use the copy of the day before, or the one in the second place. |

Trades between the copy and the crash: the app asks the broker for them. Alpaca keeps them. Interactive Brokers shows
only the trades since midnight, so older ones must be added by hand.
