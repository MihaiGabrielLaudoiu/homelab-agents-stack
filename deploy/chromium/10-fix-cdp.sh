#!/bin/bash
# LSIO's wrapped-chromium emits a dangling "--user-data-dir \" before ${WAYLAND},
# which swallows the following flag and breaks --remote-debugging-port.
set -e
sed -i '/^[[:space:]]*--user-data-dir \\$/d' /usr/bin/wrapped-chromium
echo "chromium wrapper patched for CDP"
