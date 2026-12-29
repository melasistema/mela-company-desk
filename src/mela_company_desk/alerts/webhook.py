"""Sends one message to the webhook of a chat. The address is a secret, and no error names it."""

from __future__ import annotations

import hashlib

import httpx2

from ..config.notify import Webhook

_TIMEOUT = httpx2.Timeout(20, connect=10)


class NotSent(Exception):
    """Why, in words that are safe to log."""


def name(hook: Webhook) -> str:
    """What the audit calls it. It stays the same as long as the address does."""
    return hashlib.sha256(address(hook).encode()).hexdigest()[:12]


def address(hook: Webhook) -> str:
    found = hook.url.get_secret_value()
    if found.startswith("${"):
        raise NotSent(f"{found[2:-1]} is not set")
    if not found.startswith(("https://", "http://")):
        raise NotSent("its address should start with https://")
    return found


def post(hook: Webhook, text: str) -> None:
    where = address(hook)
    try:
        # A redirect would hand the message to somebody else.
        with httpx2.Client(timeout=_TIMEOUT, follow_redirects=False) as client:
            response = client.post(where, json={"text": text})
    except (httpx2.HTTPError, httpx2.InvalidURL, ValueError, UnicodeError) as e:
        raise NotSent(f"it cannot be reached ({type(e).__name__})") from None
    if not response.is_success:
        raise NotSent(f"it answered {response.status_code}")
