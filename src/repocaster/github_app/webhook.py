from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
from typing import Any

from repocaster.commands import parse_podcast_command
from repocaster.config import Settings, repo_allowed, user_allowed


def verify_signature(payload: str, signature: str, secret: str) -> bool:
    if not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def event_body(event: dict[str, Any]) -> str:
    body = event.get("body") or "{}"
    if event.get("isBase64Encoded"):
        return base64.b64decode(body, validate=True).decode("utf-8")
    return body


def _header(headers: dict[str, Any], name: str) -> str:
    """Return a single header value without trusting gateway-specific casing."""

    needle = name.lower()
    matches = [str(value) for key, value in headers.items() if key.lower() == needle]
    if len(matches) != 1:
        return ""
    return matches[0]


def handle_issue_comment(payload: dict[str, Any], settings: Settings) -> dict[str, Any] | None:
    action = payload.get("action")
    if action is not None and action != "created":
        return None
    repo = payload.get("repository", {}).get("full_name", "")
    user = payload.get("comment", {}).get("user", {}).get("login", "")
    body = payload.get("comment", {}).get("body", "")
    command = parse_podcast_command(body)
    if command is None:
        return None
    if not repo_allowed(repo, settings):
        return {"accepted": False, "reason": "repo not allowed", "repo": repo}
    if not user_allowed(user, settings):
        return {"accepted": False, "reason": "user not allowed", "user": user}
    result: dict[str, Any] = {
        "accepted": True,
        "repo": repo,
        "user": user,
        "command": command.__dict__,
    }
    issue = payload.get("issue", {})
    if issue.get("pull_request") and issue.get("number"):
        result["pull_request"] = str(issue["number"])
    return result


def lambda_handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    try:
        body = event_body(event)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return {
            "statusCode": 400,
            "body": json.dumps({"error": "invalid request body"}),
        }
    headers = event.get("headers") or {}
    event_name = _header(headers, "x-github-event")
    signature = _header(headers, "x-hub-signature-256")
    webhook_secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
    if not webhook_secret:
        return {
            "statusCode": 500,
            "body": json.dumps({"error": "webhook secret not configured"}),
        }
    if not verify_signature(body, signature, webhook_secret):
        return {"statusCode": 401, "body": json.dumps({"error": "invalid signature"})}
    if event_name != "issue_comment":
        return {"statusCode": 202, "body": json.dumps({"message": "ignored event"})}
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return {
            "statusCode": 400,
            "body": json.dumps({"error": "invalid JSON payload"}),
        }
    if not isinstance(payload, dict):
        return {"statusCode": 400, "body": json.dumps({"error": "invalid JSON payload"})}
    action = payload.get("action")
    if action != "created":
        return {
            "statusCode": 202,
            "body": json.dumps({"message": "ignored event action", "action": action}),
        }
    if (
        not isinstance(payload.get("repository"), dict)
        or not isinstance(payload.get("comment"), dict)
        or not isinstance(payload["comment"].get("user"), dict)
        or not isinstance(payload["repository"].get("full_name"), str)
        or not isinstance(payload["comment"].get("body"), str)
        or not isinstance(payload["comment"]["user"].get("login"), str)
        or ("issue" in payload and not isinstance(payload["issue"], dict))
    ):
        return {"statusCode": 400, "body": json.dumps({"error": "invalid JSON payload"})}
    result = handle_issue_comment(payload, Settings.from_env())
    if result and result.get("accepted"):
        # TODO: enqueue to SQS after CDK stack is added.
        return {
            "statusCode": 202,
            "body": json.dumps({"message": "accepted", "job": result}),
        }
    return {
        "statusCode": 202,
        "body": json.dumps({"message": "ignored", "result": result}),
    }
