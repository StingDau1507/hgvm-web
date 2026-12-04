#!/bin/sh
# Lượt nhập phim hằng ngày (cron 18:35 của root) – chạy bộ nhập phim của HGVM Movie.
# Dòng crontab:  35 18 * * * <script tải phim> && /opt/docker-stack/HGVM/Movie/tools/import_cron.sh
# flock: không cho 2 lượt chạy chồng nhau (cron và nút "Chạy nhập phim").
DIR=/opt/docker-stack/HGVM/Movie
LOG="$DIR/data/import/auto_import_cron.log"
mkdir -p "$DIR/data/import"
cd "$DIR/tools/importer" || exit 1
exec /usr/bin/flock -n /tmp/hgvm-auto-import.lock /usr/bin/python3 -u auto_import.py --auto-full >> "$LOG" 2>&1
