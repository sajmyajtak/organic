import json
from datetime import datetime, timedelta, timezone

import pytest

from igbot import content, klapka, scheduler

T0 = datetime(2026, 11, 9, 13, 7, tzinfo=timezone.utc)   # 8:07 in New York


def at_hour(h: float) -> datetime:
    return T0 + timedelta(hours=h)


def z(h: float) -> str:
    return klapka._utc(at_hour(h))


class Net:
    """requests.head stand-in: a URL is online once the test says so."""

    def __init__(self):
        self.online: set[str] = set()
        self.calls: list[str] = []

    def head(self, url, **kw):
        self.calls.append(url)
        return type("R", (), {"status_code": 200 if url in self.online else 404})()


@pytest.fixture
def net(monkeypatch):
    net = Net()
    monkeypatch.setattr(klapka.requests, "head", net.head)   # tests never touch the network
    return net


@pytest.fixture
def queue(tmp_path, monkeypatch, net):
    monkeypatch.setattr(content, "CONTENT_DIR", tmp_path / "content")
    monkeypatch.setattr(klapka, "load_config",
                        lambda: {"account": {"timezone": "America/New_York", "handle": "naturizz"}})
    monkeypatch.setattr(scheduler, "DATA_DIR", tmp_path / "data")  # our real stats would move the slots
    monkeypatch.setattr(klapka, "_reachable", {})
    monkeypatch.setattr(klapka, "_known_public", set())
    return tmp_path


def post(n=1, day="2026-11-10", **extra):
    item = {"id": f"{day}-feed-{n}", "date": day, "time": "11:30", "kind": "carousel",
            "slides": [{"title": f"The art of thing {n}", "body": ""}, {"title": "2", "body": ""}],
            "caption": "Slow mornings 🍂", "hashtags": ["slowliving"], "sponsored": False, "lang": "en"}
    item.update(extra)
    return item


def fronta(queue) -> dict:
    return json.loads((queue / "content" / klapka.FRONTA).read_text(encoding="utf-8"))


def posts(queue) -> dict[str, dict]:
    return {p["postId"]: p for p in fronta(queue)["posts"]}


def decide(queue, table: dict[str, tuple[str, str]]) -> bytes:
    """Write klapka-rozhodnuti.json the way KLAPKA does; returns its bytes."""
    data = {"v": 1, "rozhodnuti": {pid: {"rozhodnuti": d, "at": at} for pid, (d, at) in table.items()}}
    path = queue / "content" / klapka.ROZHODNUTI
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path.read_bytes()


def snapshot(queue) -> dict[str, bytes]:
    return {str(p.relative_to(queue)): p.read_bytes() for p in sorted((queue / "content").rglob("*")) if p.is_file()}


ENTRY_KEYS = ["postId", "title", "state", "format", "caption", "slides", "publishedAt", "mediaId", "error",
              "music", "link", "video", "previews", "decidedAt", "changedAt"]


def test_queue_file_has_the_contract_shape(queue):
    content.save(post(1), "drafts")
    content.save(post(2), "approved")
    content.save(post(3, error="token vypršel"), "failed")
    content.save(post(4, published_at="2026-11-09T19:00-05:00", media_ids=["111", "112"],
                      permalink="https://www.instagram.com/p/x/"), "published")

    result = klapka.sync("cli", now=T0)
    assert result["written"] and result["posts"] == 4

    raw = (queue / "content" / klapka.FRONTA).read_text(encoding="utf-8")
    assert raw.startswith('{\n "v": 1,\n "at": "2026-11-09T13:07:00Z",\n') and raw.endswith("}\n")
    assert "🍂" in raw and "vypršel" in raw                          # ensure_ascii=False
    doc = fronta(queue)
    assert list(doc) == ["v", "at", "account", "automat", "posts"]
    assert doc["account"] == "naturizz"
    assert list(doc["automat"]) == ["note", "error", "plan"]
    assert doc["automat"]["note"].startswith("1 koncept, 1 v zásobě")
    assert doc["automat"]["error"] == "1 položka selhala, poslední 2026-11-10-feed-3: token vypršel"
    assert doc["automat"]["plan"]["tz"] == "America/New_York"

    by_id = posts(queue)
    assert all(list(p) == ENTRY_KEYS for p in by_id.values())
    assert all(v is not None for p in by_id.values() for v in p.values())   # "" / 0 / [] instead of null
    assert by_id["2026-11-10-feed-1"] == {
        "postId": "2026-11-10-feed-1", "title": "The art of thing 1", "state": "koncept", "format": "karusel",
        "caption": "Slow mornings 🍂\n\n#slowliving", "slides": 2, "publishedAt": "", "mediaId": "", "error": "",
        "music": "", "link": "", "video": "", "previews": [], "decidedAt": "", "changedAt": "2026-11-09T13:07:00Z"}
    assert by_id["2026-11-10-feed-2"]["state"] == "schváleno"
    assert by_id["2026-11-10-feed-3"]["state"] == "chyba" and by_id["2026-11-10-feed-3"]["error"] == "token vypršel"
    done = by_id["2026-11-10-feed-4"]
    assert done["state"] == "publikováno" and done["publishedAt"] == "2026-11-09T19:00:00-05:00"
    assert done["mediaId"] == "111,112" and done["link"] == "https://www.instagram.com/p/x/"
    assert not (queue / "content" / klapka.ROZHODNUTI).exists()      # never created by igbot


def test_changed_at_stays_until_the_post_changes(queue):
    content.save(post(1), "drafts")
    content.save(post(2), "drafts")
    klapka.sync("cli", now=T0)

    assert klapka.sync("cli", now=at_hour(1))["written"]
    doc = fronta(queue)
    assert doc["at"] == z(1)
    assert {p["changedAt"] for p in doc["posts"]} == {z(0)}            # carried over

    item = [i for i in content.items("drafts") if i["id"] == "2026-11-10-feed-1"][0]
    item["caption"] = "New caption"
    content.save(item, "drafts")
    klapka.sync("cli", now=at_hour(2))
    doc = fronta(queue)
    assert [(p["postId"], p["changedAt"]) for p in doc["posts"]] == [
        ("2026-11-10-feed-1", z(2)), ("2026-11-10-feed-2", z(0))]     # newest change first


def test_automatic_run_rewrites_only_on_a_change_or_after_six_hours(queue):
    content.save(post(1), "drafts")
    path = queue / "content" / klapka.FRONTA
    assert klapka.sync("publish", now=T0)["written"]                  # no file yet
    first = path.read_bytes()

    assert not klapka.sync("publish", now=at_hour(2))["written"]      # nothing but the heartbeat
    assert not klapka.sync("publish", now=at_hour(5))["written"]
    assert path.read_bytes() == first

    item = content.items("drafts")[0]
    item["caption"] = "edited"
    content.save(item, "drafts")
    assert klapka.sync("publish", now=at_hour(5.5))["written"]        # a change goes out at once
    assert fronta(queue)["at"] == z(5.5)

    assert not klapka.sync("publish", now=at_hour(11))["written"]     # 5.5 h since the last write
    assert klapka.sync("publish", now=at_hour(11.6))["written"]       # heartbeat older than 6 h
    assert fronta(queue)["at"] == z(11.6)
    for trigger in ("approve", "generate", "cli"):                     # a person waits: always
        assert klapka.sync(trigger, now=at_hour(11.7))["written"]


def test_decisions_are_applied_once_and_the_decision_file_is_never_touched(queue):
    content.save(post(1, klapka={"record": "recOLD", "sent": "abc"}), "drafts")
    content.save(post(2), "drafts")
    klapka.sync("cli", now=T0)
    decisions = queue / "content" / klapka.ROZHODNUTI
    written = decide(queue, {"2026-11-10-feed-1": ("schválit", z(1)),
                             "2026-11-10-feed-2": (" Zamítnout ", z(1))})
    stamp = decisions.stat().st_mtime_ns

    result = klapka.sync("publish", now=at_hour(2))
    assert result["approved"] == 1 and result["rejected"] == 1 and result["written"]
    assert [i["id"] for i in content.items("approved")] == ["2026-11-10-feed-1"]
    assert content.items("drafts") == [] and not content.exists("2026-11-10-feed-2")   # rejected: deleted
    item = content.items("approved")[0]
    assert item["klapka"]["decided_at"] == z(1) and item["klapka"]["record"] == "recOLD"
    by_id = posts(queue)
    assert by_id["2026-11-10-feed-1"]["state"] == "schváleno" and by_id["2026-11-10-feed-1"]["decidedAt"] == z(1)
    assert "2026-11-10-feed-2" not in by_id

    result = klapka.sync("cli", now=at_hour(3))
    assert (result["approved"], result["rejected"], result["seen"]) == (0, 0, 0)       # done once

    content.save(content.items("approved")[0], "drafts")             # moved back by hand
    assert klapka.sync("cli", now=at_hour(3.5))["approved"] == 0       # the old decision stays done
    assert [i["id"] for i in content.items("drafts")] == ["2026-11-10-feed-1"]
    assert decisions.read_bytes() == written and decisions.stat().st_mtime_ns == stamp

    written = decide(queue, {"2026-11-10-feed-1": ("schválit", z(4))})   # Simon approves again
    stamp = decisions.stat().st_mtime_ns
    assert klapka.sync("publish", now=at_hour(5))["approved"] == 1
    assert posts(queue)["2026-11-10-feed-1"]["decidedAt"] == z(4)
    assert decisions.read_bytes() == written and decisions.stat().st_mtime_ns == stamp


def test_approval_with_problems_keeps_the_draft_and_is_not_retried(queue):
    content.save(post(1, caption=""), "drafts")
    klapka.sync("cli", now=T0)
    decide(queue, {"2026-11-10-feed-1": ("schválit", z(1))})

    result = klapka.sync("publish", now=at_hour(2))
    assert result["problems"] == 1 and result["approved"] == 0
    [item] = content.items("drafts")
    assert "chybí popisek" in item["problems"] and item["klapka"]["decided_at"] == z(1)
    entry = posts(queue)["2026-11-10-feed-1"]
    assert entry["state"] == "koncept" and "chybí popisek" in entry["error"] and entry["decidedAt"] == z(1)
    assert klapka.sync("publish", now=at_hour(3))["problems"] == 0


def test_an_old_decision_does_not_hit_a_new_draft_with_the_same_id(queue):
    content.save(post(1), "drafts")
    klapka.sync("cli", now=T0)
    decide(queue, {"2026-11-10-feed-1": ("zamítnout", z(1))})
    assert klapka.sync("publish", now=at_hour(2))["rejected"] == 1
    assert not content.exists("2026-11-10-feed-1")

    # generate takes the first free id, so a new draft can get the rejected one's id.
    content.save(post(1, caption="A brand new post"), "drafts")
    result = klapka.sync("generate", now=at_hour(3))
    assert result["stale"] == 1 and result["rejected"] == 0
    assert content.exists("2026-11-10-feed-1")
    assert posts(queue)["2026-11-10-feed-1"]["decidedAt"] == z(1)    # KLAPKA: nothing pending
    assert klapka.sync("publish", now=at_hour(4))["stale"] == 0
    assert content.exists("2026-11-10-feed-1")

    decide(queue, {"2026-11-10-feed-1": ("schválit", z(5))})          # Simon decides on the new one
    assert klapka.sync("publish", now=at_hour(6))["approved"] == 1


def test_decision_for_a_non_draft_is_only_marked_seen_and_unknown_or_bad_ones_are_ignored(queue):
    content.save(post(1), "approved")
    content.save(post(2, published_at="2026-11-09T09:00-05:00"), "published")
    klapka.sync("cli", now=T0)
    decide(queue, {"2026-11-10-feed-1": ("zamítnout", z(1)), "2026-11-10-feed-2": ("schválit", z(1)),
                   "2026-11-11-feed-9": ("schválit", z(1))})
    path = queue / "content" / klapka.ROZHODNUTI
    data = json.loads(path.read_text(encoding="utf-8"))
    data["rozhodnuti"]["2026-11-10-feed-3"] = {"rozhodnuti": "možná", "at": z(1)}
    data["rozhodnuti"]["2026-11-10-feed-4"] = {"rozhodnuti": "schválit"}
    data["rozhodnuti"]["2026-11-10-feed-5"] = "schválit"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    content.save(post(3), "drafts")
    content.save(post(4), "drafts")
    content.save(post(5), "drafts")
    result = klapka.sync("cli", now=at_hour(1.5))   # the drafts get listed only now
    assert result["seen"] == 2 and result["stale"] == 0

    result = klapka.sync("publish", now=at_hour(2))
    assert result["seen"] == 0     # already marked in the run before
    assert (result["approved"], result["rejected"], result["problems"]) == (0, 0, 0)
    assert content.exists("2026-11-10-feed-1") and len(content.items("drafts")) == 3
    by_id = posts(queue)
    assert by_id["2026-11-10-feed-1"]["state"] == "schváleno" and by_id["2026-11-10-feed-1"]["decidedAt"] == z(1)
    assert by_id["2026-11-10-feed-2"]["decidedAt"] == z(1)
    assert all(by_id[f"2026-11-10-feed-{n}"]["decidedAt"] == "" for n in (3, 4, 5))


def test_non_draft_decisions_count_as_seen_once(queue):
    content.save(post(1), "approved")
    klapka.sync("cli", now=T0)
    decide(queue, {"2026-11-10-feed-1": ("zamítnout", z(1))})
    assert klapka.sync("publish", now=at_hour(2))["seen"] == 1
    assert klapka.sync("publish", now=at_hour(3))["seen"] == 0
    assert content.items("approved")[0]["klapka"] == {"decided_at": z(1)}


def test_missing_or_broken_decision_file_means_no_decisions(queue):
    content.save(post(1), "drafts")
    klapka.sync("cli", now=T0)
    assert not (queue / "content" / klapka.ROZHODNUTI).exists()
    path = queue / "content" / klapka.ROZHODNUTI
    path.write_text("{not json", encoding="utf-8")
    result = klapka.sync("cli", now=at_hour(1))
    assert result["approved"] == result["rejected"] == 0 and content.items("drafts")
    assert path.read_text(encoding="utf-8") == "{not json"


def test_dry_run_writes_nothing(queue):
    content.save(post(1), "drafts")
    content.save(post(2), "drafts")
    klapka.sync("cli", now=T0)
    decide(queue, {"2026-11-10-feed-1": ("schválit", z(1)), "2026-11-10-feed-2": ("zamítnout", z(1))})
    before = snapshot(queue)

    result = klapka.sync("cli", now=at_hour(2), dry_run=True)
    assert result["approved"] == 1 and result["rejected"] == 1
    assert result["dry_run"] and not result["written"] and result["would_write"]
    assert snapshot(queue) == before
    assert "nanečisto" in klapka.describe(result)

    (queue / "content" / klapka.FRONTA).unlink()
    klapka.sync("publish", now=at_hour(3), dry_run=True)
    assert not (queue / "content" / klapka.FRONTA).exists()


def test_only_the_newest_published_posts_are_listed_and_old_memory_is_ignored(queue):
    for n in range(1, 36):
        published_at = (datetime(2026, 10, 1, 11, 30) + timedelta(days=n)).isoformat(timespec="minutes") + "-05:00"
        content.save(post(n, published_at=published_at, media_ids=[str(n)]), "published")
    # Marked "gone" back in the Airtable days: still listed now.
    content.save(post(40, klapka={"record": "recX", "sent": "abc", "gone": "smazáno v KLAPCE"}), "approved")
    result = klapka.sync("cli", now=T0)
    assert result["posts"] == klapka.KEEP_PUBLISHED + 1
    listed = set(posts(queue))
    assert "2026-11-10-feed-40" in listed
    assert {f"2026-11-10-feed-{n}" for n in range(1, 6)}.isdisjoint(listed)   # the five oldest
    assert {f"2026-11-10-feed-{n}" for n in range(6, 36)} <= listed


def test_failed_sync_records_the_error_and_keeps_the_queue(queue, monkeypatch):
    content.save(post(1), "drafts")
    klapka.sync("cli", now=T0)
    real_sync = klapka.sync
    monkeypatch.setattr(klapka, "sync", lambda trigger, **kw: (_ for _ in ()).throw(RuntimeError("disk full")))
    klapka.after("approve")
    doc = fronta(queue)
    assert doc["automat"]["error"] == "sync selhal: disk full"
    assert [p["postId"] for p in doc["posts"]] == ["2026-11-10-feed-1"]   # the queue stays as it was
    assert doc["automat"]["note"] and doc["automat"]["plan"]

    # The same failure again soon after: no new commit; after 6 h the heartbeat goes out.
    last = klapka._parse_time(doc["at"])
    assert not klapka._record_error(RuntimeError("disk full"), now=last + timedelta(hours=1))
    assert klapka._record_error(RuntimeError("disk full"), now=last + timedelta(hours=7))

    # Next good sync clears it.
    monkeypatch.setattr(klapka, "sync", real_sync)
    klapka.sync("publish", now=last + timedelta(hours=8))
    assert fronta(queue)["automat"]["error"] == ""

    (queue / "content" / klapka.FRONTA).unlink()
    monkeypatch.setattr(klapka, "sync", lambda trigger, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    klapka.after("publish")
    doc = fronta(queue)
    assert doc["automat"]["error"] == "sync selhal: boom" and doc["posts"] == [] and doc["v"] == 1


def test_a_garbled_queue_file_is_rewritten_and_still_counts_its_posts_as_shown(queue):
    content.save(post(1), "drafts")
    klapka.sync("cli", now=T0)
    path = queue / "content" / klapka.FRONTA
    path.write_text(path.read_text(encoding="utf-8") + '{\n "at": "x",\n', encoding="utf-8")   # union merge
    decide(queue, {"2026-11-10-feed-1": ("schválit", z(1))})
    result = klapka.sync("publish", now=at_hour(2))
    assert result["approved"] == 1 and result["written"]                # listed, so a real decision
    assert fronta(queue)["posts"][0]["state"] == "schváleno"


def test_preview_goes_out_only_once_every_slide_is_online(queue, net):
    urls = [f"https://raw.example/media/2026-11-10-feed-1-{n}.jpg" for n in (1, 2, 3)]
    net.online.update(urls[:2])
    content.save(post(1, media=urls, media_from_slides=True), "drafts")
    klapka.sync("cli", now=T0)
    entry = posts(queue)["2026-11-10-feed-1"]
    assert entry["previews"] == [] and entry["slides"] == 3            # slide 3 not pushed yet

    net.online.add(urls[2])
    klapka.sync("publish", now=at_hour(1))
    entry = posts(queue)["2026-11-10-feed-1"]
    assert entry["previews"] == urls and entry["changedAt"] == z(1)

    net.calls.clear()
    klapka._reachable.clear()                                          # a new process
    klapka.sync("cli", now=at_hour(2))
    assert posts(queue)["2026-11-10-feed-1"]["previews"] == urls and net.calls == []   # shown before: no requests


def test_day_plan_rides_along_and_a_broken_plan_is_null(queue, monkeypatch):
    content.save(post(1, format="list"), "approved")
    klapka.sync("publish", now=T0)
    plan = fronta(queue)["automat"]["plan"]
    [today, tomorrow] = plan["days"]
    assert today["date"] == "2026-11-09" and [s["post_id"] for s in today["slots"]] == ["2026-11-10-feed-1"]
    assert tomorrow["slots"] == []

    monkeypatch.setattr(scheduler, "day_plan", lambda now, tz: 1 / 0)
    assert klapka.sync("publish", now=at_hour(0.5))["written"]           # the plan changed: to null
    doc = fronta(queue)
    assert doc["automat"]["plan"] is None and doc["posts"]


def test_status_sentence_and_error(queue):
    tz = "America/New_York"
    morning = datetime(2026, 11, 9, 13, 0, tzinfo=timezone.utc)   # 8:00 in New York
    for n in (1, 2):
        content.save(post(n), "drafts")
    for n in (3, 4, 5):
        content.save(post(n), "approved")
    line, error = klapka.status(klapka._local(), tz, morning)
    assert line.startswith("2 koncepty, 3 v zásobě, dnes 0/2, další okno ") and line.endswith(" NY")
    assert error is None
    for path in queue.glob("content/*/*.yaml"):
        path.unlink()
    assert klapka.status({}, tz, morning) == ("Zásoba schválených je prázdná", None)
    content.save(post(1, error="token vypršel"), "failed")
    assert klapka.status(klapka._local(), tz, morning)[1] == "1 položka selhala, poslední 2026-11-10-feed-1: token vypršel"


def test_a_carousel_going_out_as_a_reel_shows_as_a_reel_with_its_song(queue, monkeypatch):
    monkeypatch.setattr(klapka, "_is_public", lambda url: True)
    item = post(1, reel={"video": "https://x/v.mp4", "cover": "https://x/c.jpg"},
                music={"audio_id": "1", "title": "Little Life", "artist": "Robert Gromotka"})
    entry = klapka.post_entry(item, "approved")
    assert entry["format"] == "reel" and entry["music"] == "Little Life – Robert Gromotka"
    assert entry["video"] == "https://x/v.mp4"
    # Published as a carousel after all (Reel refused): it shows as what it is.
    done = dict(item, reel_error="refused", published_at="2026-11-10T11:30-05:00")
    entry = klapka.post_entry(done, "published")
    assert entry["format"] == "karusel" and entry["video"] == ""
    assert entry["music"] == "Little Life – Robert Gromotka"   # to add in the app


def test_reel_video_waits_until_it_is_online(queue, net):
    item = post(1, reel={"video": "https://x/v.mp4", "cover": "https://x/c.jpg"})
    assert klapka.post_entry(item, "approved")["video"] == ""
    net.online.add("https://x/v.mp4")
    assert klapka.post_entry(item, "approved")["video"] == "https://x/v.mp4"


def test_published_carousel_carries_its_song_and_link_for_the_app(queue):
    item = post(1, published_at="2026-11-10T11:30-05:00", permalink="https://www.instagram.com/p/x/",
                music={"audio_id": "1", "title": "Yellow", "artist": "Coldplay"})
    entry = klapka.post_entry(item, "published")
    assert entry["music"] == "Yellow – Coldplay" and entry["link"] == "https://www.instagram.com/p/x/"
