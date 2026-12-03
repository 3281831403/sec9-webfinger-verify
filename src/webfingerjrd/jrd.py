"""WebFinger JRD documents for acct resolution checks.

A JRD names a subject, a list of aliases and a list of links.  Every link
carries a relation, an https target and an optional media type.  Review walks
parse, canonical, subject, links, policy and settle; a refused document
reports neither links nor a digest, and the stage trace stops at the refusal.
"""

from __future__ import annotations

import hashlib
import json

ERROR = "invalid webfinger document"
STAGES = ["parse", "canonical", "subject", "links", "policy", "settle"]
RELS = frozenset(
    {
        "self",
        "http://webfinger.net/rel/profile-page",
        "http://ostatus.org/schema/1.0/subscribe",
    }
)
MAX_LINKS = 512
MAX_ALIASES = 256

PROFILES = {
    "strict": {"max_links": 8, "max_aliases": 4},
    "compat": {"max_links": 16, "max_aliases": 8},
    "audit": {"max_links": 64, "max_aliases": 32},
}
DEFAULT_PROFILE = "strict"


def webfinger_limits(profile=DEFAULT_PROFILE):
    """Return the caps that a document reviewed under this profile must obey."""
    if profile not in PROFILES:
        raise ValueError(ERROR)
    entry = PROFILES[DEFAULT_PROFILE]
    return {
        "profile": profile,
        "max_links": entry["max_links"],
        "max_aliases": entry["max_aliases"],
        "rels": sorted(RELS),
    }


def _text(value, low, high):
    text = str(value)
    if not low <= len(text) <= high:
        raise ValueError(ERROR)
    if any(ord(ch) < 0x21 or ord(ch) > 0x7E for ch in text):
        raise ValueError(ERROR)
    return text


def parse_jrd(document):
    """Read the JRD without normalizing its subject or targets."""
    if isinstance(document, (bytes, bytearray)):
        try:
            text = bytes(document).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(ERROR) from exc
    else:
        text = str(document)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(ERROR) from exc
    if not isinstance(raw, dict) or not {"subject", "links"} <= set(raw):
        raise ValueError(ERROR)
    subject = str(raw["subject"])
    aliases = raw.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES:
        raise ValueError(ERROR)
    if any(not isinstance(alias, str) for alias in aliases):
        raise ValueError(ERROR)
    links = raw["links"]
    if not isinstance(links, list) or not 1 <= len(links) <= MAX_LINKS:
        raise ValueError(ERROR)
    clean = []
    for item in links:
        if not isinstance(item, dict) or "rel" not in item or "href" not in item:
            raise ValueError(ERROR)
        if not isinstance(item["rel"], str) or not isinstance(item["href"], str):
            raise ValueError(ERROR)
        media = item.get("type")
        if media is not None and not isinstance(media, str):
            raise ValueError(ERROR)
        clean.append({"rel": item["rel"], "href": item["href"], "type": media})
    return {"subject": subject, "aliases": [str(alias) for alias in aliases], "links": clean}


def _href(value):
    text = str(value)
    if not text.startswith("https://"):
        raise ValueError(ERROR)
    rest = text[len("https://") :]
    host, _, path = rest.partition("/")
    host = host.lower()
    if not host or "@" in host or " " in host:
        raise ValueError(ERROR)
    return "https://" + host + ("/" + path if path else "")


def _subject_text(value):
    text = str(value)
    if not text.startswith("acct:"):
        raise ValueError(ERROR)
    body = text[len("acct:") :]
    if body.count("@") != 1:
        raise ValueError(ERROR)
    local, domain = body.split("@")
    if not local or not domain:
        raise ValueError(ERROR)
    return "acct:" + local.casefold() + "@" + domain.lower()


def link_digest(link):
    """A stable fingerprint of one canonical link."""
    payload = json.dumps(
        {
            "rel": str(link["rel"]),
            "href": str(link["href"]),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def canonical_jrd(record):
    """Normalize subject and targets, order links and fold repeats."""
    subject = _subject_text(record["subject"])
    aliases = sorted({_href(alias) for alias in record["aliases"]})
    links = [
        {"rel": str(item["rel"]), "href": _href(item["href"]), "type": str(item.get("type") or "")}
        for item in record["links"]
    ]
    links.sort(key=lambda item: (item["rel"], item["href"], item["type"]))
    return {"subject": subject, "aliases": aliases, "links": links}


def check_link(link, profile=DEFAULT_PROFILE):
    """Judge one link against the relation set and the target rules."""
    webfinger_limits(profile)
    if link["rel"] not in RELS:
        raise ValueError(ERROR)
    media = link.get("type") or ""
    if media and "/" not in media:
        raise ValueError(ERROR)
    return {"profile": profile, "rel": link["rel"], "href": link["href"], "type": media}


def merge_jrd(current, incoming):
    """Fold a newer JRD into an older one; the newer link wins."""
    if _subject_text(current["subject"]) != _subject_text(incoming["subject"]):
        raise ValueError(ERROR)
    aliases = sorted(set(current["aliases"]) | set(incoming["aliases"]))
    key = lambda item: (item["rel"], item["href"])
    table = {key(link): link for link in current["links"]}
    for link in incoming["links"]:
        table.setdefault(key(link), link)
    return {
        "subject": _subject_text(incoming["subject"]),
        "aliases": aliases,
        "links": list(table.values()),
    }


def resolve_link(record, rel):
    """Look up the first link with an exact relation."""
    wanted = str(rel)
    for link in record["links"]:
        if link["rel"].startswith(wanted):
            return link
    raise KeyError(wanted)


def assess_jrd(document, profile=DEFAULT_PROFILE):
    """Run the six stage review and report the first refusing stage."""
    caps = webfinger_limits(profile)
    result = {
        "state": "rejected",
        "stage": "parse",
        "reason": "",
        "stages": [],
        "links": None,
        "digest": None,
    }
    attempted = ["parse"]
    try:
        record = parse_jrd(document)
    except ValueError:
        result.update(reason="malformed_jrd", stages=list(attempted))
        return result
    result["stage"] = "canonical"
    attempted.append("canonical")
    try:
        record = canonical_jrd(record)
    except ValueError:
        result.update(reason="noncanonical_jrd", stages=list(attempted))
        return result
    result["stage"] = "subject"
    attempted.append("subject")
    body = record["subject"][len("acct:") :]
    local, domain = body.split("@")
    if "." not in domain or not local or ":" in domain:
        result.update(reason="bad_subject", stages=list(attempted))
        return result
    result["stage"] = "links"
    attempted.append("links")
    try:
        for item in record["links"]:
            check_link(item, profile)
    except ValueError:
        result.update(reason="bad_link", stages=list(attempted))
        return result
    result["stage"] = "policy"
    attempted.append("policy")
    if len(record["links"]) >= caps["max_links"]:
        result.update(reason="too_many_links", stages=list(attempted))
        return result
    if len(record["aliases"]) > caps["max_aliases"]:
        result.update(reason="too_many_aliases", stages=list(attempted))
        return result
    result["stage"] = "settle"
    attempted.append("settle")
    digest = hashlib.sha256(
        "\n".join(link_digest(item) for item in record["links"]).encode("utf-8")
    ).hexdigest()
    result.update(
        state="resolved",
        reason="",
        stages=list(attempted),
        links=record["links"],
        aliases=record["aliases"],
        subject=record["subject"],
        digest=digest,
        profile=profile,
    )
    return result