#!/usr/bin/env bash
# Print the Mac's LAN IP + the exact URL the Acer should connect to.
set -euo pipefail

PORT="${JARVIS_PORT:-8000}"

IP=""
for iface in en0 en1 en2 en3; do
  if IP=$(ipconfig getifaddr "$iface" 2>/dev/null) && [ -n "$IP" ]; then
    echo "interface: $iface"
    break
  fi
  IP=""
done

if [ -z "$IP" ]; then
  IP=$(route -n get default 2>/dev/null | awk '/interface:/{print $2}' | xargs -I{} ipconfig getifaddr {} 2>/dev/null || true)
fi

if [ -z "$IP" ]; then
  echo "Could not detect a LAN IP. Check WiFi is on." >&2
  exit 1
fi

echo "Mac LAN IP : $IP"
echo "Backend    : http://$IP:$PORT"
echo "WebSocket  : ws://$IP:$PORT/ws"
echo
echo "On the Acer run:"
echo "  JARVIS_BACKEND=ws://$IP:$PORT/ws python3 -m frontend.main"
