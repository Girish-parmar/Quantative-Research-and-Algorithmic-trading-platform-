#!/usr/bin/env bash
# Encrypted copies of everything: the database, the price files, the simulated accounts and the emergency state.
#
#   infra/backup.sh save             make a copy, check it, and put it where BACKUP_TO says
#   infra/backup.sh check FILE       is this copy whole, and does the password fit?
#   infra/backup.sh restore FILE     only into an empty app; it starts no trading
#
# Settings, as environment variables:
#   BACKUP_KEY_FILE   a file with the password for the copies. Default: ~/.quantdesk-backup-key
#   BACKUP_DIR        where new copies are kept on this computer. Default: ~/quantdesk-backups
#   BACKUP_TO         a second place: a folder (another disk), or name@computer:folder for scp
#   BACKUP_KEEP       how many copies stay in BACKUP_DIR. Default: 14
#   BACKUP_PING       an address to open after success. An outside monitor then notices when a copy is missing.
#   COMPOSE_FILES     the compose files, with a space between them. Default: infra/docker-compose.yml
#
# MASTER_KEY and the password file are NOT in the copy. Keep both somewhere else, such as a password manager.
# Without them, nobody can use the copy: a thief cannot, and you cannot either.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

key_file=${BACKUP_KEY_FILE:-$HOME/.quantdesk-backup-key}
folder=${BACKUP_DIR:-$HOME/quantdesk-backups}
read -r -a files <<<"${COMPOSE_FILES:-infra/docker-compose.yml}"
compose=(docker compose --env-file "${ENV_FILE:-.env}")
for file in "${files[@]}"; do compose+=(-f "$file"); done

fail() {
	echo "$1" >&2
	exit 1
}

in_app() { "${compose[@]}" run --rm --no-deps --interactive --no-TTY backup python -m quantdesk.apps.scheduler "$1"; }
encrypt() { gpg --batch --yes --quiet --pinentry-mode loopback --passphrase-file "$key_file" --symmetric --cipher-algo AES256; }
decrypt() { gpg --batch --quiet --pinentry-mode loopback --passphrase-file "$key_file" --decrypt "$1"; }

check_key() {
	[ -s "$key_file" ] || fail "There is no password for the copies. Make one with:
  (umask 077; openssl rand -base64 32 > $key_file)
Then keep it somewhere else too."
	[ -z "$(find -L "$key_file" -perm /077)" ] || fail "Other people can read $key_file. Close it with: chmod 600 $key_file"
}

check_file() {
	[ -f "$1" ] || fail "There is no such file: $1"
	decrypt "$1" | in_app check
}

send() {
	case $1 in
	*:*) scp -q -o BatchMode=yes "$2" "$1/" ;;
	*) [ -d "$1" ] || fail "The second place is not there: $1" && cp "$2" "$1/" && cmp "$2" "$1/$(basename "$2")" ;;
	esac
}

save() {
	mkdir -p "$folder"
	exec 9>"$folder/.lock"
	flock -n 9 || fail "Another copy is being made now."
	local name file
	name=quantdesk-$(date -u +%Y%m%d-%H%M%S).tar.gpg
	file=$folder/$name
	trap 'rm -f "$folder"/*.part' EXIT
	in_app copy | encrypt >"$file.part"
	check_file "$file.part"
	mv "$file.part" "$file"
	[ -z "${BACKUP_TO:-}" ] || send "$BACKUP_TO" "$file"
	find "$folder" -maxdepth 1 -name 'quantdesk-*.tar.gpg' | sort -r | tail -n +$((${BACKUP_KEEP:-14} + 1)) | xargs -r -d '\n' rm --
	[ -z "${BACKUP_PING:-}" ] || curl --fail --silent --show-error --max-time 20 --output /dev/null "$BACKUP_PING"
	echo "Saved: $file"
	[ -n "${BACKUP_TO:-}" ] || echo "It is only on this computer. Set BACKUP_TO to keep it in a second place too."
}

restore() {
	[ -f "$1" ] || fail "There is no such file: $1"
	if [ -n "$("${compose[@]}" ps --quiet --status running api scheduler marketdata trader research watchdog)" ]; then
		fail "The app is running. Restore only into an empty app that is not running."
	fi
	"${compose[@]}" up --detach --wait postgres redis
	# The first time makes the user of the database, the second brings an older copy to this version.
	"${compose[@]}" run --rm --no-deps --no-TTY migrate </dev/null
	decrypt "$1" | in_app restore
	"${compose[@]}" run --rm --no-deps --no-TTY migrate </dev/null
	in_app prove </dev/null || fail "Do not start the app before every line above is explained."
	echo "Before you start this app, turn the old computer off for good: two of them must never trade one account."
}

# First, because what Docker says while it builds would end up in the copy.
build() { "${compose[@]}" build --quiet backup migrate >&2; }

check_key
case "${1:-} $#" in
"save 1") build && save ;;
"check 2") build && check_file "$2" ;;
"restore 2") build && restore "$2" ;;
*) fail "Use: infra/backup.sh save | check FILE | restore FILE" ;;
esac
