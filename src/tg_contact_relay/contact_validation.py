"""Opt-in syntactic contact policy. Never probes accounts or follows URLs."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit
import idna

DEFAULT_SOCIAL_PROFILES = ("telegram", "bluesky", "vk", "x", "linkedin")
SOCIAL_PROFILES = (*DEFAULT_SOCIAL_PROFILES, "facebook", "instagram", "discord", "teams")
HOSTS = {
    "telegram": {"t.me", "www.t.me", "telegram.me", "www.telegram.me"},
    "bluesky": {"bsky.app"},
    "vk": {"vk.com", "www.vk.com", "m.vk.com", "vk.ru", "www.vk.ru"},
    "x": {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"},
    "linkedin": {"linkedin.com", "www.linkedin.com"},
    "facebook": {"facebook.com", "www.facebook.com", "m.facebook.com"},
    "instagram": {"instagram.com", "www.instagram.com"},
    "discord": {"discord.com", "www.discord.com"},
    "teams": {"teams.microsoft.com"},
}
RESERVED = {
    "telegram": {"share", "joinchat", "addstickers", "addemoji", "proxy", "socks", "login", "iv", "s", "c", "boost", "invoice", "contact", "premium"},
    "vk": {"feed", "im", "video", "videos", "clips", "music", "wall", "photo", "photos", "app", "apps", "away.php", "login", "join", "settings", "search", "groups", "friends", "market", "donut"},
    "x": {"home", "explore", "search", "intent", "share", "i", "settings", "messages", "notifications", "login", "signup", "compose", "tos", "privacy", "jobs", "about", "help", "download", "hashtag"},
    "facebook": {"pages", "groups", "watch", "marketplace", "events", "reel", "stories", "photo.php", "permalink.php", "login", "help", "share", "sharer.php"},
    "instagram": {"reels", "reel", "p", "direct", "stories", "explore", "accounts", "developer", "about", "legal"},
}
TRACKING_KEYS = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"}


def _unsafe(value: str) -> bool:
    return any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in value)


def _word(value: str) -> bool:
    return all(unicodedata.category(c)[0] in "LMN" for c in value)


def _domain(value: str) -> bool:
    value = unicodedata.normalize("NFKC", value)
    if not value or any(not (_word(c) or c in ".-") for c in value):
        return False
    try:
        # Match the browser's non-transitional UTS #46 domain processing.
        ascii_domain = idna.encode(value, uts46=True).decode("ascii")
    except UnicodeError:
        return False
    labels = ascii_domain.split(".")
    return (len(ascii_domain) <= 253 and len(labels) >= 2
            and all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", x) for x in labels)
            and bool(re.fullmatch(r"(?:[A-Za-z]{2,63}|xn--[A-Za-z0-9-]+)", labels[-1])))


def valid_contact_email(value: str) -> bool:
    if len(value) > 254 or value.count("@") != 1:
        return False
    local, domain = value.split("@")
    return (0 < len(local) <= 64 and not local.startswith(".") and not local.endswith(".") and ".." not in local
            and all(_word(c) or c in ".!#$%&'*+/=?^_`{|}~-" for c in local) and _domain(domain))


def valid_reply_contact(value: str, *, allow_email: bool = True, social_profiles: tuple[str, ...] = DEFAULT_SOCIAL_PROFILES) -> bool:
    if not isinstance(value, str) or len(value) > 512 or _unsafe(value):
        return False
    value = value.strip()
    if not value or any(c.isspace() for c in value):
        return False
    if allow_email and valid_contact_email(value):
        return True
    if not re.match(r"^https://", value, re.I) or "\\" in value:
        return False
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if not parsed.netloc.isascii() or parsed.netloc.lower() != host or parsed.fragment:
            return False
        service = next((name for name in social_profiles if host in HOSTS.get(name, set())), None)
        if service is None or re.search(r"%(?![A-Fa-f0-9]{2})", parsed.path + parsed.query):
            return False
        if re.search(r"%(?:2f|5c)", parsed.path, re.I):
            return False
        path = unquote(parsed.path, errors="strict")
        query = unquote(parsed.query.replace("+", " "), errors="strict")
        if _unsafe(path + query) or any(part in {".", ".."} for part in path.split("/")):
            return False
        pairs = parse_qsl(parsed.query, keep_blank_values=True, encoding="utf-8", errors="strict")
        keys = [key for key, _ in pairs]
        extra = {"x": {"s", "t"}, "linkedin": {"trk"}, "facebook": {"id"}, "teams": {"users"}}.get(service, set())
        if len(set(keys)) != len(keys) or any(key not in TRACKING_KEYS | extra for key in keys):
            return False
        slug = path.strip("/")
        if slug.lower() in RESERVED.get(service, set()):
            return False
        if service == "telegram":
            return bool(re.fullmatch(r"/[A-Za-z][A-Za-z0-9_]{4,31}/?", path))
        if service == "bluesky":
            match = re.fullmatch(r"/profile/([^/]+)/?", path)
            return bool(match and (_domain(match[1]) or re.fullmatch(r"did:plc:[a-z2-7]{24}", match[1])))
        if service == "vk":
            return bool(re.fullmatch(r"/(?:id[1-9][0-9]*|[A-Za-z][A-Za-z0-9_.]{2,31})/?", path)
                        and not re.fullmatch(r"(?:club|public|event)[0-9]+|(?:wall|photo|video|album|topic|app|market)-?[0-9]+(?:_[0-9]+)?", slug, re.I))
        if service == "x":
            return bool(re.fullmatch(r"/[A-Za-z0-9_]{1,15}/?", path))
        if service == "linkedin":
            match = re.fullmatch(r"/in/([^/]+)/?", path)
            return bool(match and 1 <= len(match[1]) <= 100 and all(_word(c) or c == "-" for c in match[1]))
        if service == "facebook":
            return (path == "/profile.php" and bool(re.fullmatch(r"[1-9][0-9]*", dict(pairs).get("id", "")))) or bool(re.fullmatch(r"/[A-Za-z0-9.]{3,50}/?", path) and "id" not in keys)
        if service == "instagram":
            return bool(re.fullmatch(r"/[A-Za-z0-9_.]{1,30}/?", path))
        if service == "discord":
            return bool(re.fullmatch(r"/users/[0-9]{17,20}/?", path))
        if service == "teams":
            return path.rstrip("/") == "/l/chat/0/0" and valid_contact_email(dict(pairs).get("users", ""))
    except (ValueError, UnicodeError):
        return False
    return False
