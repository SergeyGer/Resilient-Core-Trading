#!/usr/bin/env python3
"""Issue a signed local HS256 JWT for the demonstrator.

The tokens are synthetic local test credentials: the secret is a local development secret, the
subject is a synthetic principal and the role is trader, viewer or operator. No external identity
provider is involved.

Usage:
    python3 scripts/make_token.py --client B --role trader [--exp-seconds 3600]
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import time


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def main() -> int:
    parser = argparse.ArgumentParser(description="Issue a local demonstrator JWT.")
    parser.add_argument("--client", required=True, help="synthetic principal identifier")
    parser.add_argument("--role", default="trader", choices=["trader", "viewer", "operator"])
    parser.add_argument("--secret", default=os.environ.get("LOCAL_JWT_SECRET", "local-development-secret"))
    parser.add_argument("--exp-seconds", type=int, default=3600)
    args = parser.parse_args()
    issued = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"sub": args.client, "role": args.role, "iat": issued, "exp": issued + args.exp_seconds}
    signing_input = (
        b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    )
    signature = hmac.new(args.secret.encode(), signing_input.encode(), hashlib.sha256).digest()
    print(signing_input + "." + b64url(signature))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
