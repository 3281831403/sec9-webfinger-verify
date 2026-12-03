"""Public smoke tests for WebFinger JRD review."""

from __future__ import annotations

import json

import pytest

from webfingerjrd import (
    assess_jrd,
    canonical_jrd,
    check_link,
    link_digest,
    merge_jrd,
    parse_jrd,
    resolve_link,
    webfinger_limits,
)

SUBJECT = "acct:Alice@Example.COM"
SELF = "self"
PROFILE_PAGE = "http://webfinger.net/rel/profile-page"


def link(rel=SELF, href="https://example.com/actor", media="application/activity+json"):
    item = {"rel": rel, "href": href}
    if media is not None:
        item["type"] = media
    return item


def jrd(subject=SUBJECT, aliases=None, links=None):
    return json.dumps(
        {
            "subject": subject,
            "aliases": list(aliases if aliases is not None else ["https://Example.COM/@alice"]),
            "links": list(links if links is not None else [link()]),
        }
    )


def many_links(count, rel=SELF):
    return [link(rel, "https://example.com/%02d" % index) for index in range(count)]


def test_limits_follow_the_profile() -> None:
    strict = webfinger_limits()
    assert strict["profile"] == "strict"
    assert (strict["max_links"], strict["max_aliases"]) == (8, 4)
    assert webfinger_limits("compat")["max_links"] == 16
    assert webfinger_limits("audit")["max_aliases"] == 32
    assert strict["rels"] == ["http://ostatus.org/schema/1.0/subscribe", PROFILE_PAGE, SELF]
    for bad in ("Strict", "", "public"):
        with pytest.raises(ValueError):
            webfinger_limits(bad)


def test_document_is_ordered_and_the_digest_sees_the_media_type() -> None:
    body = jrd(links=[link(href="https://example.com/b"), link(href="https://example.com/a")])
    loaded = assess_jrd(body)
    assert loaded["state"] == "resolved"
    assert loaded["stage"] == "settle"
    assert loaded["stages"] == ["parse", "canonical", "subject", "links", "policy", "settle"]
    assert [item["href"] for item in loaded["links"]] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert loaded["subject"] == "acct:alice@example.com"
    assert loaded["aliases"] == ["https://example.com/@alice"]
    assert len(loaded["digest"]) == 64
    assert assess_jrd(jrd(links=[link(href="https://example.com/a"), link(href="https://example.com/b")]))[
        "digest"
    ] == loaded["digest"]
    portable = canonical_jrd(parse_jrd(jrd(links=[link(href="https://Example.COM:443/actor")])))
    assert portable["links"][0]["href"] == "https://example.com/actor"
    assert link_digest(link(media="application/activity+json")) != link_digest(link(media="text/html"))


def test_duplicate_links_fold_and_media_conflicts_are_refused() -> None:
    same = jrd(links=[link(), link()])
    folded = assess_jrd(same)
    assert folded["state"] == "resolved"
    assert len(folded["links"]) == 1
    conflict = jrd(links=[link(), link(media="text/html")])
    refused = assess_jrd(conflict)
    assert refused["state"] == "rejected"
    assert refused["stage"] == "canonical"
    assert refused["reason"] == "noncanonical_jrd"
    assert refused["stages"] == ["parse", "canonical"]
    assert refused["links"] is None
    assert refused["digest"] is None
    with pytest.raises(ValueError):
        canonical_jrd(parse_jrd(conflict))


def test_link_rules_and_limits_follow_the_profile() -> None:
    with pytest.raises(ValueError):
        check_link(link(href="http://example.com/actor"))
    assert check_link(link())["href"] == "https://example.com/actor"
    assert assess_jrd(jrd(links=many_links(8)))["state"] == "resolved"
    refused = assess_jrd(jrd(links=many_links(9)))
    assert refused["stage"] == "policy"
    assert refused["reason"] == "too_many_links"
    assert refused["stages"] == ["parse", "canonical", "subject", "links", "policy"]
    assert assess_jrd(jrd(links=many_links(9)), profile="compat")["state"] == "resolved"


def test_subject_parse_and_merge_and_lookup() -> None:
    with pytest.raises(ValueError):
        parse_jrd(jrd(subject="https://example.com/@alice"))
    left = canonical_jrd(
        parse_jrd(jrd(aliases=["https://example.com/@alice"], links=[link(href="https://example.com/b")]))
    )
    right = canonical_jrd(
        parse_jrd(
            jrd(
                aliases=["https://example.com/@alice2"],
                links=[link(href="https://example.com/b", media="text/html"), link(href="https://example.com/a")],
            )
        )
    )
    merged = merge_jrd(left, right)
    assert [item["href"] for item in merged["links"]] == [
        "https://example.com/a",
        "https://example.com/b",
    ]
    assert [item["type"] for item in merged["links"]] == ["application/activity+json", "text/html"]
    assert resolve_link(merged, SELF)["href"] == "https://example.com/a"
    assert resolve_link(merged, SELF)["type"] == "application/activity+json"
    assert merged["aliases"] == ["https://example.com/@alice", "https://example.com/@alice2"]
    for shorter in ("sel", "s"):
        with pytest.raises(KeyError):
            resolve_link(merged, shorter)