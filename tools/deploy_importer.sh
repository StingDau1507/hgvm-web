#!/bin/sh
# Chuyển nhập phim sang Movie/tools/importer: cập nhật dịch vụ + dòng cron 18:35 của root. Chạy bằng sudo.
set -e
M=/opt/docker-stack/HGVM/Movie
[ "$(id -u)" = 0 ] || { echo "Cần chạy bằng sudo"; exit 1; }
if pgrep -f "python3? (-u )?(\S*/)?auto_import\.py" >/dev/null; then echo "auto_import đang chạy – đợi xong rồi chạy lại"; exit 1; fi
# 1) dịch vụ
cp "$M/tools/hgvm-import-runner.service" /etc/systemd/system/
systemctl daemon-reload
systemctl restart hgvm-import-runner
echo "Dịch vụ: $(systemctl is-active hgvm-import-runner) – $(systemctl show -p ExecStart --value hgvm-import-runner | grep -o 'script [^ ;]*')"
# 2) cron (sao lưu trước)
BK="$M/data/import/crontab-root.bak-$(date +%Y%m%d-%H%M%S)"
crontab -l > "$BK"
python3 - "$BK" > /tmp/hgvm-crontab.new <<'PY'
import re, sys
out, n = [], 0
for line in open(sys.argv[1], encoding="utf-8"):
    if "auto_import.py" in line and not line.lstrip().startswith("#") and "/opt/docker-stack/HGVM/Movie/" not in line:
        new = re.sub(r"cd /opt/docker-stack/HGVM\s*&&.*$", "/opt/docker-stack/HGVM/Movie/tools/import_cron.sh", line.rstrip("\n"))
        if new != line.rstrip("\n"):
            n += 1; line = new + "\n"
    out.append(line)
sys.stdout.write("".join(out)); sys.stderr.write(f"Đã đổi {n} dòng cron\n")
PY
crontab /tmp/hgvm-crontab.new && rm -f /tmp/hgvm-crontab.new
echo "Cron (sao lưu ở $BK):"; crontab -l | grep -n "import" || true
