#!/bin/sh
# backup-serve.sh -- the ONLY thing the off-site backup key can run.
#
# Installed by `install.sh --add-backup-key` as
# /usr/local/libexec/poolhound-backup-serve (root:root 0755) and named as the
# forced command on every line of the poolhound-backup user's
# authorized_keys:
#
#   command="/usr/local/libexec/poolhound-backup-serve",restrict ssh-ed25519 AAAA...
#
# sshd runs THIS whatever the client asked for, and hands the client's words
# over in SSH_ORIGINAL_COMMAND. They are matched against three exact shapes and
# never handed to a shell, eval or a command line:
#
#   list        the backup tarballs' names, one per line
#   get NAME    the bytes of one tarball, on stdout
#   ack NAME    "a verified copy of NAME now exists off this machine": stamps
#               /var/lib/poolhound/status/offsite-pull, which install.sh
#               --check reads to say when the last off-site pull happened
#
# Anything else is refused. `restrict` turns off the pty, port, agent and X11
# forwarding, so the key cannot be used for a shell or a tunnel either.
#
# IT RUNS AS poolhound-backup, NOT AS ROOT. That user is in the group that owns
# /var/lib/poolhound/backups (gid 1010, the containers' own), which is how it
# reads a directory that is 0750; it has no sudo, no password and an
# authorized_keys file it does not own and cannot edit.
#
# A NAME IS NOT A PATH. The directory is bind-mounted read-write into the
# container, so its names are the container's to choose -- the lesson CLAUDE.md
# has under "a filename out of the data directory is not a shell token". NAME
# must be exactly poolhound-YYYYMMDD-HHMMSS.tgz: no slash, no dot-dot, no
# space, nothing a later reader could take for syntax. A symlink is refused.
# What is left is a race (a file swapped for a link between the test and the
# cat), and it reaches only what this unprivileged user could read anyway.
set -eu
umask 077
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH

DIR=/var/lib/poolhound/backups
STAMP=/var/lib/poolhound/status/offsite-pull

refuse() {
  printf 'poolhound-backup: %s\n' "$1" >&2
  printf 'poolhound-backup: this key can only: list | get NAME | ack NAME\n' >&2
  exit 2
}

req=${SSH_ORIGINAL_COMMAND:-}
case "$req" in
  list)
    for f in "$DIR"/poolhound-*.tgz; do
      if [ -f "$f" ] && [ ! -L "$f" ]; then printf '%s\n' "${f##*/}"; fi
    done
    exit 0 ;;
  "get "*|"ack "*)
    verb=${req%% *}
    name=${req#* } ;;
  *) refuse "not a request this key may make" ;;
esac

case "$name" in
  poolhound-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9].tgz) ;;
  *) refuse "not a backup name" ;;
esac

f="$DIR/$name"
[ -f "$f" ] && [ ! -L "$f" ] || refuse "no such backup"

case "$verb" in
  get) exec cat -- "$f" ;;
  ack)
    # The file is root's, in a directory that is root's, and only its CONTENTS
    # are writable by this user's group: it cannot be replaced with a link, and
    # its mtime can only be set to now. install.sh --check grades the mtime and
    # believes the name only after matching it against the same pattern.
    if [ -f "$STAMP" ] && [ ! -L "$STAMP" ] && [ -w "$STAMP" ]; then
      printf '%s\t%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$name" > "$STAMP"
    else
      printf 'poolhound-backup: %s is missing; re-run install.sh --add-backup-key\n' "$STAMP" >&2
      exit 1
    fi ;;
esac
