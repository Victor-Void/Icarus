"""Smoke/regression checks. No framework: python test_icarus.py"""

import os
import random
import sys
import tempfile
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
os.chdir(REPO)

import config as config_mod
import dedup
import fetcher
import filter as filter_mod
import main as main_mod

# kept for the webhook tests below, which the end-to-end section stubs out
REAL_POST_WEBHOOK = main_mod.discord_mod.post_webhook

failures = []


def check(name, cond):
    print(f"{'PASS' if cond else 'FAIL'}: {name}")
    if not cond:
        failures.append(name)


def matches(text, cats):
    return filter_mod.matches_categories(fetcher.Entry("s", "f", "g", text, "http://x"), cats)


# 1. keyword stems match full words
check("filter matches 'exfiltration'", matches("data exfiltration via malware", ["security"]))
check("filter matches AI 'capability'", matches("OpenAI shows new capability", ["ai"]))
check("filter matches 'fine-tuning'", matches("fine-tuning a model on new data", ["ai"]))
check("filter matches 'pretraining'", matches("pretraining run costs millions", ["ai"]))
check("bare 'capability' is not AI on its own", not matches("the capability of the team", ["ai"]))
check("filter rejects noise", not matches("local bakery opens", ["security", "ai"]))

# 1b. hardware/market words need an AI signal next to them
check("hardware benchmark is not AI", not matches("AMD Ryzen 9 9950X benchmark results leak", ["ai"]))
check("Nvidia stock is not AI", not matches("Nvidia stock hits record high", ["ai"]))
check("statistical inference is not AI", not matches("Statistical inference for clinical trials", ["ai"]))
check("power transformer is not AI", not matches("Power transformer market grows 4%", ["ai"]))
check("'benchmark' next to 'AI' is AI", matches("the AI benchmark results are in", ["ai"]))

# 1c. a keyword in the URL slug is not a story
slug = fetcher.Entry("s", "f", "g", "Local bakery opens", "http://x/cve-2024-1234-exploit")
check("filter ignores the URL slug", not filter_mod.matches_categories(slug, ["security"]))

# 2. config category validation
try:
    config_mod.validate_config({"sites": [{"name": "x", "feed_url": "u"}], "categories": ["nonsense"]})
    check("config rejects bad category", False)
except config_mod.ConfigError:
    check("config rejects bad category", True)

config_mod.validate_config({"sites": [{"name": "x", "feed_url": "u"}],
                            "categories": ["security"], "max_post_per_feed": 2, "max_post_per_run": 3})

# 3. dedup: guid-only key, and an old two-column database migrates
import sqlite3

db = tempfile.mktemp(suffix=".db")
dedup.mark_posted_many([("g1", "f1"), ("g2", "f1"), ("g3", "f2")], db_path=db)
check("posted_guids spans feeds", dedup.posted_guids(db_path=db) == {"g1", "g2", "g3"})

old_db = tempfile.mktemp(suffix=".db")
raw = sqlite3.connect(old_db)
raw.executescript(
    "CREATE TABLE posted (guid TEXT NOT NULL, feed_url TEXT NOT NULL, posted_at TEXT NOT NULL,"
    " PRIMARY KEY (guid, feed_url));"
)
raw.execute("INSERT INTO posted VALUES ('g1', 'f1', '2026-01-01T00:00:00+00:00')")
raw.execute("INSERT INTO posted VALUES ('g1', 'f2', '2026-01-01T00:00:00+00:00')")
raw.commit()
raw.close()
dedup.mark_posted("g2", "f1", db_path=old_db)
check("old two-column dedup db migrates", dedup.posted_guids(db_path=old_db) == {"g1", "g2"})

# 4. fetch_feed parses bytes and passes the timeout through
RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Feed</title>
<item><title>OpenAI ships GPT-6</title><link>http://a/1</link><guid>a1</guid>
<description>OpenAI announced a new model today with big benchmarks.</description></item>
<item><title>Plain story</title><link>http://a/2</link><guid>a2</guid>
<description>Nothing relevant here about baking bread.</description></item>
</channel></rss>"""

calls = {}


class FakeResp:
    content = RSS


def fake_fetch(url, timeout=15, **kw):
    calls["timeout"] = timeout
    return FakeResp()


fetcher.fetch = fake_fetch
entries = fetcher.fetch_feed("http://feed", timeout=7)
check("fetch_feed passes timeout to requests", calls.get("timeout") == 7)
check("fetch_feed parses entries", {e.guid for e in entries} == {"a1", "a2"})

# 4b. retry/error handling
import requests

import discovery

fetcher.time.sleep = lambda s: None
attempts = {"n": 0}


def flaky_fetch(url, timeout=15, **kw):
    attempts["n"] += 1
    if attempts["n"] == 1:
        raise requests.ConnectionError("boom")
    return FakeResp()


fetcher.fetch = flaky_fetch
entries = fetcher.fetch_feed("http://feed")
check("fetch_feed retries transient HTTP error", attempts["n"] == 2 and len(entries) == 2)


def dead_fetch(url, timeout=15, **kw):
    raise requests.ConnectionError("down")


fetcher.fetch = dead_fetch
try:
    fetcher.fetch_feed("http://feed")
    check("fetch_feed raises when unreachable", False)
except ValueError:
    check("fetch_feed raises when unreachable", True)

discovery.fetch = dead_fetch
check("validate_feed returns False on request error", discovery.validate_feed("http://x") is False)

# 4c. real config + workflow parse
import yaml

try:
    config_mod.validate_config(config_mod.load_config(os.path.join(REPO, "config.yaml")))
    check("real config.yaml validates", True)
except Exception as exc:  # noqa: BLE001
    check(f"real config.yaml validates ({exc})", False)

workflow = os.path.join(REPO, ".github/workflows/rss.yml")
if os.path.exists(workflow):  # absent inside the Docker image (.dockerignore)
    with open(workflow, encoding="utf-8") as fh:
        wf = yaml.safe_load(fh)
    check("workflow yaml parses with a poll job", "poll" in wf.get("jobs", {}))

# 5. end-to-end run_once: budget, fairness, no loss, no reposts
def mk(feed, guid, title):
    return fetcher.Entry("site", feed, guid, title, f"http://x/{guid}",
                         published=datetime.now(timezone.utc))


def make_feed(feed_url):
    if "sec" in feed_url:
        return [mk(feed_url, f"s{i}", f"exploit number {i}") for i in range(5)]
    return [mk(feed_url, f"a{i}", f"OpenAI model {i}") for i in range(5)]


main_mod.fetcher.fetch_feed = lambda url, timeout=15: make_feed(url)
posted = []
main_mod.discord_mod.post_webhook = lambda url, payload, timeout=15: posted.append(payload["embeds"][0]["title"])
main_mod.resolve_preview = lambda entry, timeout=12: (None, "")
main_mod.time.sleep = lambda s: None
dedup.DB_PATH = db

random.seed(0)
os.environ["WEBHOOK_URL"] = "https://example.invalid/webhook"
cfg = {
    "sites": [
        {"name": "sec", "feed_url": "http://sec", "categories": ["security"]},
        {"name": "ai", "feed_url": "http://ai", "categories": ["ai"]},
    ],
    "categories": ["security", "ai"],
    "max_post_per_feed": 5,
    "max_post_per_run": 4,
}

main_mod.run_once(cfg)
check("run1 posts full budget", len(posted) == 4)
check("run1 fair split across feeds",
      sum(t.startswith("exploit") for t in posted) == 2 and sum(t.startswith("OpenAI") for t in posted) == 2)

for _ in range(2):
    main_mod.run_once(cfg)
check("all 10 entries eventually posted, none lost", len(posted) == 10)
posted.clear()
main_mod.run_once(cfg)
check("no reposts once drained", len(posted) == 0)

# 6. per-feed cap marks the excess as seen
db2 = tempfile.mktemp(suffix=".db")
dedup.DB_PATH = db2
site = {"name": "sec", "feed_url": "http://sec", "categories": ["security"], "max": 2}
queue = main_mod._candidates(cfg, site, make_feed("http://sec"))
check("per-feed cap trims queue", len(queue) == 2)
check("excess marked seen", dedup.posted_guids(db_path=db2) == {"s2", "s3", "s4"})

# 7. the Discord path: retries, and a failed post is not recorded
import types

import discord as discord_mod


def fake_post(codes):
    state = {"calls": 0}

    def post(url, json=None, timeout=15):
        state["calls"] += 1
        code = codes.pop(0) if codes else 204
        return types.SimpleNamespace(status_code=code, text="err", json=lambda: {"retry_after": 0})

    post.state = state
    return post


orig_post = discord_mod.requests.post
discord_mod.time.sleep = lambda s: None
discord_mod.post_webhook = REAL_POST_WEBHOOK

fake = fake_post([429, 204])
discord_mod.requests.post = fake
discord_mod.post_webhook("http://hook", {"embeds": []})
check("webhook retries after 429", fake.state["calls"] == 2)

fake = fake_post([500, 502, 204])
discord_mod.requests.post = fake
discord_mod.post_webhook("http://hook", {"embeds": []})
check("webhook retries after 5xx", fake.state["calls"] == 3)


def dead_post(url, json=None, timeout=15):
    raise requests.ConnectionError("reset")


discord_mod.requests.post = dead_post
try:
    discord_mod.post_webhook("http://hook", {"embeds": []})
    check("webhook gives up cleanly on network errors", False)
except RuntimeError:
    check("webhook gives up cleanly on network errors", True)

discord_mod.requests.post = orig_post

db3 = tempfile.mktemp(suffix=".db")
dedup.DB_PATH = db3
main_mod.discord_mod.post_webhook = dead_post
failed = main_mod._post(cfg, {"name": "sec"}, "http://hook", mk("http://sec", "z1", "exploit z"))
check("failed post is not marked posted",
      failed is False and dedup.posted_guids(db_path=db3) == set())

main_mod.discord_mod.post_webhook = lambda url, payload, timeout=15: None
ok = main_mod._post(cfg, {"name": "sec"}, "http://hook", mk("http://sec", "z2", "exploit z"))
check("successful post is marked posted",
      ok is True and dedup.posted_guids(db_path=db3) == {"z2"})

# 7b. a per-site logo fills in when the post has no image of its own
captured = []
main_mod.discord_mod.post_webhook = lambda url, payload, timeout=15: captured.append(payload["embeds"][0])
hn = {"name": "Hacker News", "logo": "http://logo/x.png"}
main_mod.resolve_preview = lambda entry, timeout=12: (None, "")
main_mod._post(cfg, hn, "http://hook", mk("http://hn", "l1", "exploit logo"))
check("site logo used when nothing else has an image",
      captured[-1].get("image", {}).get("url") == "http://logo/x.png")

main_mod.resolve_preview = lambda entry, timeout=12: ("http://own/x.png", "")
main_mod._post(cfg, hn, "http://hook", mk("http://hn", "l2", "exploit own image"))
check("site logo never overrides a real image",
      captured[-1].get("image", {}).get("url") == "http://own/x.png")
main_mod.resolve_preview = lambda entry, timeout=12: (None, "")

# 8. preview: one request, and the feed's own image needs none
import socket

import image_resolver

scraped = []
orig_scrape = image_resolver._scrape
image_resolver._scrape = lambda url, timeout: scraped.append(url) or None
with_image = fetcher.Entry("s", "f", "g", "t", "http://site/a",
                           summary="x" * 30, image_urls=["http://img/x.png"])
check("preview uses the feed and skips the scrape",
      image_resolver.resolve_preview(with_image) == ("http://img/x.png", "x" * 30)
      and not scraped)
image_resolver._scrape = orig_scrape

# 8b. the scrape dials the address it validated, never a fresh lookup
orig_gai = socket.getaddrinfo
orig_connect = socket.create_connection
dialed = []


def fake_connect(address, *a, **kw):
    dialed.append(address)
    raise OSError("stop here")


socket.getaddrinfo = lambda host, port, **kw: [(2, 1, 6, "", ("93.184.216.34", 0))]
socket.create_connection = fake_connect
image_resolver._scrape("http://example.com/x", 1)
check("scrape dials the validated IP", dialed == [("93.184.216.34", 80)])

socket.getaddrinfo = lambda host, port, **kw: [(2, 1, 6, "", ("10.0.0.5", 0))]
check("scrape refuses a private answer", image_resolver._scrape("http://evil.example/x", 1) is None)

socket.getaddrinfo = orig_gai
socket.create_connection = orig_connect

for path in (db, db2, db3, old_db):
    if os.path.exists(path):
        os.remove(path)

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("ALL CHECKS PASSED")
