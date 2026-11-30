#!/bin/sh

exec </dev/ttyS0 >/dev/ttyS0 2>&1

echo
echo "Starting IOLAN Recovery..."
echo

if [ ! -x /usr/bin/python3 ]; then
    echo "ERROR: /usr/bin/python3 not found"
    exec /bin/sh
fi

if [ ! -f /usr/lib/python3/dist-packages/vyos/system/image_recovery.py ]; then
    echo "ERROR: /usr/lib/python3/dist-packages/vyos/system/image_recovery.py not found"
    exec /bin/sh
fi

/usr/bin/python3 /usr/lib/python3/dist-packages/vyos/system/image_recovery.py

echo
echo "Recovery script exited unexpectedly."
echo "Dropping to shell."
echo

exec /bin/sh
