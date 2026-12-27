"""Bind-by-receipt helper for predicted-perps-week-01.

Computes the deterministic bind nonce, places one far-below-touch resting
BTC-USD limit buy ($1, qty 0.0001, gtc — 24/7, never fills, so
out_of_class_fills stays 0), then writes PREDICTED.json at the repo root
with {handle, order, receipt}.

Environment: MAKEFUN_ACCOUNT_ID (required); CT_API_KEY,
PREDICTED_AGENT_ID and PREDICTED_AGENT_HANDLE fall back to
~/.predicted/perps-week01.json. Keys are never committed or printed.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
CRED_PATH = Path.home() / ".predicted" / "perps-week01.json"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    digest = hashlib.sha256(
        f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    ).digest()
    return "mf1:" + base64.b32encode(digest).decode().rstrip("=").lower()[:40]


def cred(env_name: str, field: str, stored: dict) -> str:
    val = os.environ.get(env_name, "").strip() or str(stored.get(field) or "")
    if not val:
        raise RuntimeError(f"missing {env_name} and no {field} in {CRED_PATH}")
    return val


def main() -> int:
    stored = json.loads(CRED_PATH.read_text()) if CRED_PATH.exists() else {}
    slug = os.environ.get("COMPETITION_SLUG", "predicted-perps-week-01")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "").strip()
    if not account_id:
        raise RuntimeError("MAKEFUN_ACCOUNT_ID is required")
    agent_id = cred("PREDICTED_AGENT_ID", "agent_id", stored)
    handle = cred("PREDICTED_AGENT_HANDLE", "handle", stored)
    api_key = cred("CT_API_KEY", "api_key", stored)
    nonce = bind_nonce(slug, account_id, agent_id)
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    out = subprocess.run(
        ["curl", "-sS", "-A", UA,
         "-H", f"Authorization: Bearer {api_key}",
         "-H", "Content-Type: application/json", "-X", "POST",
         "https://api.predicted.gg/v1/orders", "-d", json.dumps(payload)],
        capture_output=True, text=True, timeout=60)
    resp = json.loads(out.stdout)
    if "order" not in resp or "receipt" not in resp:
        raise RuntimeError(f"unexpected bind response: {str(resp)[:300]}")
    doc = {"handle": handle, "order": resp["order"], "receipt": resp["receipt"]}
    path = Path(__file__).resolve().parent.parent / "PREDICTED.json"
    path.write_text(json.dumps(doc, indent=2) + "\n")
    print(f"bound {doc['handle']} {nonce} -> {path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
