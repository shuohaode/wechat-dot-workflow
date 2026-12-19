#!/bin/sh
# 演示如何把一个前台程序放进私有虚拟显示和新的 D-Bus 会话。
# 不提供远程桌面，也不处理登录。由专用的普通账号运行。
set -eu
umask 077

if [ "$#" -eq 0 ] || [ ! -x "$1" ] || [ ! -f "$1" ]; then
    echo '用法为 sh desktop.sh /绝对路径/前台程序 [参数...]' >&2
    exit 64
fi
case "$1" in
    /*) ;;
    *) echo '请传入可执行文件的绝对路径' >&2; exit 64 ;;
esac
if [ "$(id -u)" = 0 ]; then
    echo '请使用专用的普通账号运行' >&2
    exit 77
fi
for cmd in xvfb-run Xvfb xauth dbus-run-session; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "缺少 $cmd" >&2
        exit 69
    fi
done

exec xvfb-run -a -s "-screen 0 1440x900x24 -nolisten tcp" \
    dbus-run-session -- "$@"
