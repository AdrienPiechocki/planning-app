#!/usr/bin/env bash
# Envoie une copie cohérente de la base Ludodex au Raspberry Pi.
set -euo pipefail

source_db="$HOME/.local/share/ludodex/games.db"
cible="adrien@192.168.1.20:/mnt/ssd/containers/planning-app/ludodex/games.db"

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

sleep 5  # laisse Ludodex finir une série d'écritures
sqlite3 "$source_db" ".timeout 10000" ".backup '$tmp/games.db'"
# Sans WAL : le Pi lit la base depuis un dossier en lecture seule
sqlite3 "$tmp/games.db" "PRAGMA journal_mode=DELETE" >/dev/null
chmod 644 "$tmp/games.db"
rsync -p -e "ssh -o BatchMode=yes -o ConnectTimeout=10" "$tmp/games.db" "$cible"
