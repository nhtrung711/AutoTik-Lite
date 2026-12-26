#!/bin/sh
# Keep Chromium TLS validation and mixed-content protection enabled.
set -eu
for arg do
    shift
    case "$arg" in
        --ignore-certificate-errors*|--ignore-ssl-errors*|--allow-running-insecure-content|--disable-web-security) ;;
        *) set -- "$@" "$arg" ;;
    esac
done
exec /usr/bin/chromium "$@"
