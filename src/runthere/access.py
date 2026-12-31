"""How long a token lasts, and the renewal of a paired token while it is in use.

A token made by pairing ends after `token_days` without use, and at `max_days` after it was
made however much it is used. A token from `new-token` keeps the date it was given. Only a
successful authentication renews, and an expired or revoked token stays that way. Times
are the worker's own clock; every function that depends on the time is told it.
"""

from __future__ import annotations

import datetime
import math
from pathlib import Path

from .store import locked, read_json, write_json

DAY = 86400
DEFAULT_TOKEN_DAYS = 30
DEFAULT_MAX_DAYS = 180
WRITE_INTERVAL = 3600  # record the use of a token at most this often
MIN_GAIN = 60  # unless it is about to end and this much later (less for very short windows)
WARN_SECONDS = 7 * DAY
WARN_CAP_SECONDS = 14 * DAY


def new_fields(how: str, token_days: float, max_days: float = DEFAULT_MAX_DAYS,
               renew: bool = True, *, now: float) -> dict:
    """The dates of a new token, to be stored beside its hash and label.

    `how` is "pair" or "new-token". `window` and `hard_expires` are None unless pairing
    made a token with an end date and renewal left on. With `token_days` above `max_days`
    the two dates are equal, so it is never renewed.
    """
    if how not in ("pair", "new-token"):
        raise ValueError(f"unknown kind of token: {how!r}")
    if not math.isfinite(token_days):
        raise ValueError("token_days must be a finite number")
    expires = now + token_days * DAY if token_days > 0 else None
    window = hard = None
    if how == "pair" and renew and expires is not None and math.isfinite(max_days):
        window = token_days * DAY
        hard = max(expires, now + max_days * DAY)
    return {"created": now, "expires": expires, "window": window, "hard_expires": hard,
            "how": how, "last_used": None, "last_from": None}


def is_live(entry: dict, now: float) -> bool:
    if "expires" not in entry:
        return False
    expires, hard = entry["expires"], entry.get("hard_expires")
    if expires is not None and not expires > now:
        return False
    return hard is None or hard > now


def touched(entry: dict, now: float, address: str | None,
            extend: bool = True) -> tuple[dict, bool]:
    """The entry after an authenticated request, and whether it has to be written.

    Uses within an hour of the last recorded one are not written, except where the token
    is within an hour of ending and this use moves that date. Without `extend` (the
    owner has paused the worker) the use is recorded and no date moves.
    """
    if not is_live(entry, now):
        return entry, False
    expires = entry["expires"]
    window = _number(entry.get("window"))
    hard = _number(entry.get("hard_expires"))
    later = expires
    if extend and entry.get("how") == "pair" and expires is not None and window is not None \
            and hard is not None:
        later = max(expires, min(now + window, hard))  # never earlier, never past the cap
    last = _number(entry.get("last_used"))
    due = last is None or abs(now - last) >= WRITE_INTERVAL
    urgent = False
    if later != expires and window is not None:
        urgent = (expires - now <= WRITE_INTERVAL
                  and later - expires >= min(MIN_GAIN, window / 10))
    if not (due or urgent):
        return entry, False
    source = _clean(address)[:64] if address else None
    return {**entry, "expires": later, "last_used": now, "last_from": source}, True


def use(tokens_path: Path, lock_path: Path, token_id: str, entry: dict, now: float,
        address: str | None, extend: bool = True) -> bool:
    """Record that `token_id`, read as `entry`, authenticated. False if it may not be used.

    The tokens are read again under the lock, so a revocation that arrived meanwhile wins
    and is not written over. Failing to save (a full disk) refuses nobody.
    """
    if not is_live(entry, now):
        return False
    if not touched(entry, now, address, extend)[1]:
        return True
    try:
        with locked(lock_path):
            tokens = read_json(tokens_path, {})
            current = tokens.get(token_id)
            if not current or current["hash"] != entry["hash"] or not is_live(current, now):
                return False
            tokens[token_id], changed = touched(current, now, address, extend)
            if changed:
                write_json(tokens_path, tokens)
    except (OSError, ValueError):  # a damaged list is for `authenticate` to report
        pass
    return True


def lifetime(entry: dict) -> dict:
    """What the holder of a token may learn about it."""
    return {"expires": entry.get("expires"), "hard_expires": entry.get("hard_expires")}


# --- what people and agents are told -----------------------------------------
# The client passes in whatever a worker sent, so nothing here trusts its types.

def terms(expires, hard_expires, window) -> str:
    """Completes "access ..." in the message shown when a token is made."""
    if expires is None:
        return "does not expire; it lasts until revoked"
    end, hard, span = _number(expires), _number(hard_expires), _number(window)
    if end is not None and hard is not None and span and hard > end:
        days = f"{span / DAY:g}"
        return (f"ends after {days} day{'' if days == '1' else 's'} without use, "
                f"at the latest {_date(hard)}")
    return f"ends on {_date(end)}"


def until(expires, hard_expires) -> str:
    """When the access of a token ends, as `check` shows it."""
    end, hard = _number(expires), _number(hard_expires)
    if expires is None:
        return "does not expire; it lasts until revoked"
    if end is not None and hard is not None and hard > end:
        return f"until {_date(end)}; use renews it, up to {_date(hard)}"
    return f"until {_date(end)}"


def warning(expires, hard_expires, now: float) -> str | None:
    """What to say about a token that is close to its end, else None."""
    end, hard = _number(expires), _number(hard_expires)
    if end is None:
        return None
    at_cap = hard is not None and hard - now <= WARN_CAP_SECONDS
    if not at_cap and end - now >= WARN_SECONDS:
        return None
    if not at_cap and hard is not None and hard > end:
        return (f"access to this worker ends {_date(end)} ({_left(end - now)}) "
                "unless it is used again before then")
    final = hard if at_cap and hard is not None else end
    return (f"access to this worker ends {_date(final)} ({_left(final - now)}) and will not be "
            "renewed past that. Download the results you need, then pair again: `runthere code` "
            "on the worker, `runthere pair` here")


def token_report(reply, now: float) -> dict | None:
    """The `token` part of a status reply with its warning, for output and --json."""
    token = reply.get("token") if isinstance(reply, dict) else None
    if not isinstance(token, dict):
        return None
    expires, hard = _number(token.get("expires")), _number(token.get("hard_expires"))
    return {"expires": expires, "hard_expires": hard, "warning": warning(expires, hard, now)}


def same_client(tokens: dict) -> dict:
    """For each token that a computer paired, the other tokens of that computer."""
    groups: dict = {}
    for token_id, entry in tokens.items():
        client = entry.get("client") if isinstance(entry, dict) else None
        if isinstance(client, str) and client:
            groups.setdefault(client, []).append(token_id)
    return {token_id: [other for other in group if other != token_id]
            for group in groups.values() for token_id in group}


def token_rows(tokens: dict, now: float) -> list[dict]:
    """Only the public fields shared by the table and tokens --json."""
    rows, others = [], same_client(tokens)
    for token_id, entry in tokens.items():
        expires, hard = _number(entry.get("expires")), _number(entry.get("hard_expires"))
        renews = bool(entry.get("window")) and hard is not None and expires is not None
        rows.append({
            "id": _clean(token_id),
            "state": "active" if is_live(entry, now) else "expired",
            "created": _number(entry.get("created")),
            "expires": expires,
            "renews_until": (
                hard if renews and hard is not None and expires is not None and hard > expires
                else None
            ),
            "how": _clean(entry.get("how") or "-"),
            "last_used": _number(entry.get("last_used")),
            "last_from": _clean(entry["last_from"]) if entry.get("last_from") else None,
            "label": _clean(entry.get("label") or ""),
            "same_client": [_clean(other) for other in others.get(token_id, [])],
        })
    return rows


def table(tokens: dict, now: float) -> str:
    """The issued tokens, for the owner of the worker."""
    rows = [["ID", "STATE", "CREATED", "EXPIRES", "RENEWABLE TO", "HOW", "LAST USED", "FROM",
             "LABEL"]]
    items = token_rows(tokens, now)
    for item in items:
        rows.append([
            item["id"], item["state"], _date(item["created"]),
            "never" if item["expires"] is None else _date(item["expires"]),
            "-" if item["renews_until"] is None else _date(item["renews_until"]),
            item["how"],
            "-" if item["last_used"] is None else _date(item["last_used"]),
            item["last_from"] or "-", item["label"],
        ])
    numbers: dict = {}  # one for each computer that has several tokens
    for item in items:
        if item["same_client"]:
            group = frozenset([item["id"], *item["same_client"]])
            numbers.setdefault(group, len(numbers) + 1)
    if numbers:  # a column before the label
        rows[0].insert(-1, "COMPUTER")
        for row, item in zip(rows[1:], items):
            group = frozenset([item["id"], *item["same_client"]])
            row.insert(-1, str(numbers.get(group, "-")))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    text = "\n".join(
        "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip() for row in rows
    )
    if numbers:
        text += ("\n\nTokens with the same number under COMPUTER were paired by one computer. "
                 "`runthere revoke ID --same-client` revokes them together.")
    return text


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _date(timestamp) -> str:
    number = _number(timestamp)
    if number is not None:
        try:
            return datetime.datetime.fromtimestamp(number).strftime("%Y-%m-%d %H:%M")
        except (OverflowError, ValueError, OSError):
            pass
    return "(unknown date)"


def _left(seconds: float) -> str:
    days = int(seconds // DAY)
    if days < 1:
        return "less than a day left"
    return f"{days} day{'' if days == 1 else 's'} left"


def _clean(text) -> str:
    """Without control or other unprintable characters: these reach a terminal."""
    return "".join(ch for ch in str(text) if ch.isprintable())
