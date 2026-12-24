#!/bin/sh
set -e

# Dọn socket X11 cũ nếu container restart.
rm -f /tmp/.X11-unix/X99 /tmp/.X99-lock 2>/dev/null || true

# Màn hình ảo 1920x1080x24 để Chromium chạy headed.
Xvfb :99 -screen 0 1920x1080x24 -nolisten tcp &
export DISPLAY=:99

# Chờ Xvfb sẵn sàng.
for i in 1 2 3 4 5 6 7 8 9 10; do
    [ -e /tmp/.X11-unix/X99 ] && break
    sleep 0.2
done

if [ "$#" -eq 0 ]; then
    exec python main.py
fi

case "$1" in
    python|sh|bash) exec "$@" ;;
    *) exec python main.py "$@" ;;
esac