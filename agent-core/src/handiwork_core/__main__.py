import copy
import logging
import os
import re

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from handiwork_core.settings import load_settings

TOKEN_QUERY = re.compile(r"(?i)([?&]token=)[^&\s\"']*")


def redact(text):
    """Replace the value of any token= query parameter in a logged path."""
    return TOKEN_QUERY.sub(r"\1[redacted]", text)


class RedactTokens(logging.Filter):
    """uvicorn logs every request path with its query string (the access log, and the WebSocket
    "[accepted]" line), including obsolete clients that send query credentials. Rewrite the record's
    message and string arguments in place, keeping the argument tuple that uvicorn's access
    formatter unpacks."""

    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = redact(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: redact(v) if isinstance(v, str) else v for k, v in record.args.items()}
        return True


def log_config():
    """uvicorn's default logging, with RedactTokens on every handler."""
    config = copy.deepcopy(LOGGING_CONFIG)
    config.setdefault("filters", {})["redact_tokens"] = {"()": RedactTokens}
    for handler in config["handlers"].values():
        handler["filters"] = [*handler.get("filters", []), "redact_tokens"]
    return config


def main():
    load_settings()
    # HANDIWORK_HOST lets a daemon inside a local VM reach the core (for example Tart's host-only
    # bridge, 192.168.64.1) while the model key stays on the host. Default: loopback only.
    host = os.getenv("HANDIWORK_HOST") or "127.0.0.1"
    uvicorn.run(
        "handiwork_core.main:app",
        host=host,
        port=int(os.getenv("HANDIWORK_PORT", "18420")),
        log_config=log_config(),
    )


if __name__ == "__main__":
    main()
