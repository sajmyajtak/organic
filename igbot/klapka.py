"""Most do KLAPKY: fronta obsahu (content/*) ↔ dva JSON soubory v repu.

KLAPKA (~/Projects/firststep) ukazuje v SM Automation → Obsah frontu z tohoto
automatu a Simon v ní schvaluje koncepty. Od 18. 12. 2026 to jde bez Airtable
(free limit volání byl vyčerpaný), přes git:

    igbot  ──content/klapka-fronta.json──▶      KLAPKA  (koncepty, zásoba, publikováno, chyby, plán)
    igbot  ◀──content/klapka-rozhodnuti.json──  KLAPKA  (schválit / zamítnout koncept)

Pravidla:

1. **klapka-fronta.json píše jen igbot** (tenhle modul). Tvar (v1):

       {"v": 1, "at": "<čas běhu, UTC …Z>", "account": "naturizz",
        "automat": {"note": "<věta o frontě>", "error": "<chyba nebo "">", "plan": <scheduler.day_plan nebo null>},
        "posts": [{"postId", "title", "state", "format", "caption", "slides", "publishedAt", "mediaId",
                   "error", "music", "link", "video", "previews", "decidedAt", "changedAt"}, …]}

   Chybějící text = "", číslo = 0, náhledy = []. Posty: všechno mimo publikované
   + posledních 30 publikovaných, seřazené podle changedAt (nejnovější první).
   `changedAt` = kdy se obsah záznamu (vše kromě changedAt) naposled změnil; přenáší
   se z předchozího souboru, takže stojí, dokud se post nezmění. `decidedAt` = `at`
   posledního rozhodnutí, které automat pro post zpracoval ("" když žádné); KLAPKA
   ukazuje rozhodnutí jako čekající, dokud je jeho `at` novější.
2. **Tep automatu.** `at` je čas běhu; KLAPKA podle něj ukazuje „Automat běží“
   (okno 26 h). Aby každý běh nedělal commit, soubor se přepíše jen když se změnilo
   něco jiného než `at`, když je `at` starší než 6 h, nebo po cli/generate/approve.
   Selhaný sync zapíše aspoň `automat.error` („sync selhal: …“).
3. **klapka-rozhodnuti.json píše jen KLAPKA** (GitHub API ze Simonova Macu).
   igbot ho jen čte a nikdy ho nezapíše, nepřejmenuje ani nesmaže, takže
   `git pull --rebase` ve workflow na něm nemá konflikt. Tvar:
   {"v": 1, "rozhodnuti": {"<postId>": {"rozhodnuti": "schválit"|"zamítnout", "at": "<UTC …Z>"}}}.
   Chybí-li soubor nebo není platný JSON, žádná rozhodnutí nejsou.
4. **Rozhodnutí se provede jednou.** Při každém syncu se provede rozhodnutí
   s `at` novějším, než si položka pamatuje v YAML (`klapka: decided_at`).
   „schválit“ u konceptu = validace → schváleno (nebo zůstane v konceptech
   s `problems`), „zamítnout“ u konceptu = soubor konceptu se smaže. U ne-konceptu
   se rozhodnutí jen označí jako viděné, neznámé postId se ignoruje.
5. **Staré rozhodnutí neplatí pro nový koncept se stejným id.** Zamítnutý koncept
   zmizí a jeho id se může použít znovu (generate bere první volné). Rozhodnutí
   pro koncept, který předchozí fronta neukazovala (KLAPKA ho tedy nemohla
   ukázat), patří jeho smazanému jmenovci: jen se označí jako viděné.
6. **Souběžné zápisy fronty** (automat na GitHubu a ruční běh na Macu) git
   nespojuje konfliktem, ale sjednocením (`.gitattributes`: merge=union). Takový
   soubor nemusí být platný JSON; příští sync ho celý přepíše.
7. **Hudba ke karuselu se přidává v aplikaci.** API ji ke karuselu nedá (jen k Reelu).
   `music` nese navrženou písničku, `link` permalink zveřejněného postu.
8. **Žádné datum u postů.** Schválené posty jsou zásoba a kdy který půjde,
   rozhoduje plánovač (scheduler.py). Denní plán jede v `automat.plan` tak, jak
   ho vrací `scheduler.day_plan` (tz, pool, left_after, days[].date/per_day/
   slots[].at/status/post_id/title/format/why). Náhled nese všechny slidy, ale
   až když jsou všechny online (pushnuté).

Workflow publish.yml celou složku content/ commitne a pushne (krok „Uložit stav
fronty“ a gitstate.save) a během čekání ji gitstate.refresh stahuje, takže
rozhodnutí z KLAPKY dorazí do běžícího automatu nejpozději za půl hodiny.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

from . import content, music
from .config import load_config

FRONTA = "klapka-fronta.json"          # píše jen igbot
ROZHODNUTI = "klapka-rozhodnuti.json"  # píše jen KLAPKA; igbot jen čte
VERSION = 1

STATE_NAMES = {"drafts": "koncept", "approved": "schváleno", "published": "publikováno", "failed": "chyba"}
KIND_NAMES = {"carousel": "karusel", "image": "obrázek", "story": "story", "reel": "reel"}
APPROVE, REJECT = "schválit", "zamítnout"

KEEP_PUBLISHED = 30
HEARTBEAT_EVERY = timedelta(hours=6)          # nejdéle tak starý smí být `at`
FORCE_WRITE = ("cli", "generate", "approve")  # člověk čeká: zapsat hned
KEY = "klapka"                                # paměť syncu v YAML položky


def fronta_path() -> Path:
    return content.CONTENT_DIR / FRONTA


def rozhodnuti_path() -> Path:
    return content.CONTENT_DIR / ROZHODNUTI


# --- čas ------------------------------------------------------------------------

def _parse_time(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _iso(value) -> str:
    if not value:
        return ""
    try:
        return datetime.fromisoformat(str(value)).isoformat(timespec="seconds")
    except ValueError:
        return str(value)


# --- náhledy --------------------------------------------------------------------

_reachable: dict[str, bool] = {}   # jen ověřené adresy (True); co ještě není online, se zkusí příště znovu
_known_public: set[str] = set()    # adresy, které už předchozí fronta ukazovala (soubory v gitu nemizí)


def _is_public(url: str) -> bool:
    """A preview or video goes out only when the file is really online (pushed),
    so KLAPKA never shows a broken image. A URL the previous queue already showed
    is online for good, so it costs no request (and can't flap on a network blip)."""
    if url in _known_public or _reachable.get(url):
        return True
    try:
        ok = requests.head(url, timeout=10, allow_redirects=True).status_code == 200
    except requests.RequestException:
        ok = False
    if ok:
        _reachable[url] = True
    return ok


def _preview_urls(item: dict) -> list[str]:
    """Every slide in order, so KLAPKA can show the whole carousel; nothing until all are online."""
    urls = [str(m) for m in item.get("media") or []
            if str(m).startswith("https://") and not str(m).lower().split("?")[0].endswith((".mp4", ".mov"))]
    return urls if urls and all(_is_public(u) for u in urls) else []


# --- záznam postu -----------------------------------------------------------------

def post_entry(item: dict, state: str) -> dict:
    """One post for KLAPKA, without changedAt (`document` adds it)."""
    slides = item.get("slides") or []
    title = ((slides[0].get("title") if slides else "") or (item.get("script") or {}).get("hook_on_screen")
             or item["id"])
    error = item.get("error") or ("; ".join(item["problems"]) if item.get("problems") else "")
    # A carousel that goes (or went) out as a Reel with music shows as a reel.
    video = (item.get("reel") or {}).get("video")
    as_reel = item.get("published_as") == "reel" or (state != "published" and bool(video))
    decided = _parse_time((item.get(KEY) or {}).get("decided_at"))
    return {
        "postId": item["id"],
        "title": str(title)[:250],
        "state": STATE_NAMES.get(state, state),
        "format": KIND_NAMES.get("reel" if as_reel else item.get("kind")) or "",
        "caption": content.full_caption(item) or "",
        "slides": len(item.get("media") or slides),
        # No planned date: the scheduler picks the moment from the approved pool.
        "publishedAt": _iso(item.get("published_at")),
        "mediaId": ",".join(str(m) for m in item.get("media_ids") or []),
        "error": str(error),
        # The song: a Reel gets it from Instagram; a carousel needs it added in the app
        # (Edit -> music), the API can't. Either way KLAPKA shows which one.
        "music": (music.label(item.get("music")) or "") if item.get("kind") in ("carousel", "image", "reel") else "",
        "link": item.get("permalink") or "",
        "video": video if as_reel and video and _is_public(video) else "",
        "previews": _preview_urls(item),
        "decidedAt": _utc(decided) if decided else "",
    }


def _local() -> dict[str, tuple[str, dict]]:
    return {item["id"]: (state, item) for state in content.STATES for item in content.items(state)}


def _remember(item: dict, **memory) -> None:
    """Add to the item's sync memory (older keys like record/sent/gone stay, unused)."""
    item[KEY] = {**(item.get(KEY) or {}), **memory}


def _published_key(item: dict) -> datetime:
    return _parse_time(item.get("published_at")) or datetime.min.replace(tzinfo=timezone.utc)


def _plural(n: int, one: str, few: str, many: str) -> str:
    return f"{n} {one if n == 1 else few if 2 <= n <= 4 else many}"


def status(local: dict[str, tuple[str, dict]], tz: str, now: datetime | None = None) -> tuple[str, str | None]:
    """One short Czech sentence about the queue, and the current error (or None)."""
    from . import scheduler

    by_state: dict[str, list[dict]] = {}
    for state, item in local.values():
        by_state.setdefault(state, []).append(item)
    parts = []
    if by_state.get("drafts"):
        parts.append(_plural(len(by_state["drafts"]), "koncept", "koncepty", "konceptů"))
    plan = scheduler.plan(now or datetime.now(timezone.utc), tz)
    if plan["pool"]:
        parts.append(f"{len(plan['pool'])} v zásobě")
        parts.append(f"dnes {plan['today']}/{plan['per_day']}")
        zone = "NY" if tz == "America/New_York" else tz.rsplit("/", 1)[-1]
        nxt = plan["next_slot"]
        parts.append("publikuje se teď" if plan["due"] else
                     f"další okno {nxt:%H:%M} {zone}" if nxt else "další post zítra")
    else:
        parts.append("zásoba schválených je prázdná")
    line = ", ".join(parts)
    failed = by_state.get("failed") or []
    error = None
    if failed:
        last = max(failed, key=lambda i: (str(i.get("date") or ""), str(i.get("time") or ""), i["id"]))
        error = (f"{_plural(len(failed), 'položka selhala', 'položky selhaly', 'položek selhalo')}, "
                 f"poslední {last['id']}: {last.get('error') or 'bez popisu'}")[:500]
    return line[:1].upper() + line[1:], error


def day_plan(tz: str, now: datetime) -> dict | None:
    """The scheduler's day plan as-is for KLAPKA, or None if it failed."""
    from . import scheduler

    try:
        return scheduler.day_plan(now, tz)
    except Exception as exc:  # a broken plan must not stop the queue sync
        print(f"KLAPKA: denní plán selhal ({exc})")
        return None


# --- předchozí fronta -------------------------------------------------------------

_POST_ID = re.compile(r'"postId"\s*:\s*"((?:[^"\\]|\\.)*)"')


def _previous() -> tuple[dict | None, set[str]]:
    """The last written queue (None if missing or not valid JSON) and the postIds it
    listed. The ids are read from the raw text too, so a file garbled by a union
    merge still says which posts KLAPKA could have shown."""
    try:
        text = fronta_path().read_text(encoding="utf-8")
    except OSError:
        return None, set()
    listed = set()
    for raw in _POST_ID.findall(text):
        try:
            listed.add(json.loads(f'"{raw}"'))
        except ValueError:
            pass
    try:
        doc = json.loads(text)
    except ValueError:
        return None, listed
    if not isinstance(doc, dict) or not isinstance(doc.get("posts"), list):
        return None, listed
    return doc, listed


def _without(doc, key: str):
    return {k: v for k, v in doc.items() if k != key} if isinstance(doc, dict) else None


def _due(previous: dict | None, new: dict, now: datetime, force: bool) -> bool:
    """Write when forced, when anything but the heartbeat changed, or when the heartbeat is 6 h old."""
    if force or previous is None or _without(previous, "at") != _without(new, "at"):
        return True
    last = _parse_time(previous.get("at"))
    return last is None or now - last >= HEARTBEAT_EVERY


def _dump(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def _write(doc: dict) -> None:
    path = fronta_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_dump(doc), encoding="utf-8")


def document(local: dict[str, tuple[str, dict]], now: datetime, tz: str, account: str,
             previous: dict | None = None) -> dict:
    """The whole klapka-fronta.json for the current queue (as it reads back from JSON)."""
    old: dict[str, dict] = {}
    _known_public.clear()
    for entry in (previous or {}).get("posts") or []:
        if isinstance(entry, dict) and entry.get("postId"):
            old[str(entry["postId"])] = entry
            _known_public.update(u for u in entry.get("previews") or [] if isinstance(u, str))
            if isinstance(entry.get("video"), str) and entry["video"]:
                _known_public.add(entry["video"])

    published = sorted((item for state, item in local.values() if state == "published"),
                       key=_published_key, reverse=True)[:KEEP_PUBLISHED]
    keep = {item["id"] for item in published}
    stamp = _utc(now)
    posts = []
    for post_id, (state, item) in local.items():
        if state == "published" and post_id not in keep:
            continue
        entry = json.loads(json.dumps(post_entry(item, state), ensure_ascii=False))
        before = old.get(post_id)
        same = before is not None and _without(before, "changedAt") == entry
        entry["changedAt"] = str(before.get("changedAt") or stamp) if same else stamp
        posts.append(entry)
    posts.sort(key=lambda e: (e["changedAt"], e["postId"]), reverse=True)

    try:
        note, error = status(local, tz, now)
    except Exception as exc:  # the queue still goes out
        note, error = "", f"stav fronty selhal: {exc}"[:500]
    doc = {
        "v": VERSION,
        "at": stamp,
        "account": account,
        "automat": {"note": note, "error": error or "", "plan": day_plan(tz, now)},
        "posts": posts,
    }
    return json.loads(json.dumps(doc, ensure_ascii=False))


# --- rozhodnutí z KLAPKY --------------------------------------------------------

def decisions() -> dict[str, tuple[str, datetime]]:
    """postId -> (decision, at) from klapka-rozhodnuti.json. A missing or bad file
    means none; a decision without a valid `at` is skipped (it couldn't be applied
    just once)."""
    try:
        data = json.loads(rozhodnuti_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    table = data.get("rozhodnuti") if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return {}
    out = {}
    for post_id, value in table.items():
        if not isinstance(value, dict):
            continue
        decision = unicodedata.normalize("NFC", str(value.get("rozhodnuti") or "")).strip().lower()
        when = _parse_time(value.get("at"))
        if decision in (APPROVE, REJECT) and when:
            out[str(post_id)] = (decision, when)
    return out


def _apply(local: dict[str, tuple[str, dict]], listed: set[str], dry_run: bool, summary: dict) -> None:
    """Carry out the decisions not done yet. Never touches klapka-rozhodnuti.json."""
    for post_id, (decision, when) in decisions().items():
        found = local.get(post_id)
        if not found:
            continue  # unknown here (another checkout, or rejected and gone)
        state, item = found
        seen = _parse_time((item.get(KEY) or {}).get("decided_at"))
        if seen and when <= seen:
            continue  # done already
        if state != "drafts" or post_id not in listed:
            # Only drafts are decided on. A draft the last queue didn't list is a new
            # one with a reused id: the decision was about its deleted namesake.
            summary["seen" if state != "drafts" else "stale"] += 1
            if not dry_run:
                _remember(item, decided_at=_utc(when))
                content.save(item, state)
            continue
        if decision == REJECT:
            summary["rejected"] += 1
            if not dry_run:
                Path(item["_path"]).unlink(missing_ok=True)
            continue
        problems = content.validate(item)
        summary["problems" if problems else "approved"] += 1
        if dry_run:
            continue
        _remember(item, decided_at=_utc(when))
        if problems:
            item["problems"] = problems
            content.save(item, "drafts")
        else:
            item.pop("problems", None)
            content.save(item, "approved")


def _settings() -> tuple[str, str]:
    cfg = load_config()
    return cfg["account"]["timezone"], cfg["account"].get("handle") or "naturizz"


def sync(trigger: str = "cli", now: datetime | None = None, dry_run: bool = False, published: int = 0) -> dict:
    """Apply KLAPKA's decisions, then write the queue for it. Returns a summary.

    trigger: "cli", "generate", "approve" (always write: a person waits for it) or
    "publish" (automatic run: write on a change, else once the heartbeat is 6 h
    old). `published` (posts this run just published) stays for the callers; a
    new post changes the queue anyway. dry_run applies and writes nothing."""
    now = now or datetime.now(timezone.utc)
    tz, account = _settings()
    previous, listed = _previous()
    summary = {"approved": 0, "rejected": 0, "problems": 0, "stale": 0, "seen": 0}
    local = _local()
    _apply(local, listed, dry_run, summary)
    if not dry_run and any(summary.values()):
        local = _local()
    doc = document(local, now, tz, account, previous)
    due = _due(previous, doc, now, trigger in FORCE_WRITE)
    summary.update(posts=len(doc["posts"]), written=False)
    if dry_run:
        summary.update(dry_run=True, would_write=due)
    elif due:
        _write(doc)
        summary["written"] = True
    return summary


def _record_error(exc: Exception, now: datetime | None = None) -> bool:
    """Best effort: show a failed sync as a red bar in KLAPKA. Same 6 h rule, so a
    run that keeps failing the same way doesn't commit every half hour."""
    now = now or datetime.now(timezone.utc)
    previous, _ = _previous()
    if previous is not None:
        doc = json.loads(json.dumps(previous))
    else:
        try:
            account = _settings()[1]
        except Exception:
            account = "naturizz"
        doc = {"v": VERSION, "at": "", "account": account, "automat": {}, "posts": []}
    if not isinstance(doc.get("automat"), dict):
        doc["automat"] = {}
    doc["automat"] = {"note": "", "plan": None, **doc["automat"], "error": f"sync selhal: {exc}"[:500]}
    doc["at"] = _utc(now)
    if not _due(previous, doc, now, force=False):
        return False
    _write(doc)
    return True


def after(trigger: str, published: int = 0) -> None:
    """Hook for generate/approve/publish: sync, but never break the caller."""
    try:
        result = sync(trigger, published=published)
    except Exception as exc:  # KLAPKA is a mirror; the queue in git is the source of truth
        print(f"KLAPKA: sync selhal ({exc})")
        try:
            _record_error(exc)
        except Exception:
            pass
        return
    if result.get("written") or any(result.get(k) for k in ("approved", "rejected", "problems", "stale")):
        print(f"KLAPKA: {describe(result)}")


def describe(result: dict) -> str:
    parts = [f"{label} {result[key]}" for key, label in
             (("approved", "schválené"), ("rejected", "zamítnuté"), ("problems", "neprošlo kontrolou"),
              ("stale", "stará rozhodnutí přeskočena"), ("seen", "rozhodnutí u ne-konceptů"))
             if result.get(key)]
    if result.get("dry_run"):
        wrote = "fronta by se zapsala" if result.get("would_write") else "fronta beze změny"
    else:
        wrote = "fronta zapsána" if result.get("written") else "fronta beze změny"
    parts.append(f"{wrote} ({result.get('posts', 0)} postů)")
    return ", ".join(parts) + (" (nanečisto)" if result.get("dry_run") else "")
