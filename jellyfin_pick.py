# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Keep a Jellyfin collection of films worth watching, chosen from the library.

Answers "Netflix, choose one for me" with **no external account**: Jellyfin knows
only what is on the disks, so the whole recommendation runs on two core endpoints.

  - ``/Users/{uid}/Items?IsPlayed=true`` — what the user watched lately, sorted here
    by ``LastPlayedDate`` because the server's own ordering cannot be trusted (the
    taste signal).
  - ``/Items/{seed}/Similar?UserId=`` — in-library neighbours of each seed, each
    carrying the caller's ``UserData`` so an already-watched film is filtered out
    instead of being suggested back.

Neighbours are scored by how many seeds point at them (the recent seed weighs more,
and a low rank inside one seed's list weighs more than a late one), plus a small
credit for the community rating; a per-genre cap stops the taste share from collapsing
onto one cluster. A rotating share of the row is filled with unwatched films, so the
collection moves day to day instead of freezing on the same twenty titles; the random
seed is the day number, so a rerun inside the same day is a no-op rather than a churn.

The result is a ``BoxSet`` named after ``--collection`` that every Jellyfin client
shows as a normal row with a working Play button — nothing to install, no TMDb key,
no container, no plugin. The collection itself carries no poster: some servers refuse
image upload for a BoxSet (see ``sync()``).

Why this exists: Jellyfin ships no recommendation engine. Continue Watching and the
"similar" strip on a detail page are not one, and Shuffle on a library page is a blind
random pick that includes films nobody wants to watch. Titles you do NOT own need an
external catalogue (TMDb and a key); picking from what you already have needs none.

Usage:
  jellyfin_pick.py --user NAME [--print] [--limit N] [--seeds N] [--collection NAME]
                   [--api URL] [--token-file PATH] [--verbose]

Exit codes: 0 ok | 1 Jellyfin refused a call or a prerequisite is missing. The whole
picks list is computed before the collection is touched, so a failure in the scoring
half cannot leave a half-filled row; the two sync calls (add, then remove) are not one
transaction, so a failure between them leaves the row temporarily too long, never
short.
Output: one summary line on stdout; the picks themselves with ``--print``/``--verbose``
on stderr.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

DEFAULT_API = "http://127.0.0.1:8096"
DEFAULT_TOKEN_FILE = os.path.expanduser("~/.config/jellyfin-pick/token")
COLLECTION = "Pick for me"
# Share of the row that is random unwatched instead of taste-driven. A pure affinity
# list is stable to the point of feeling broken: the same twenty films every morning,
# and with one stale genre cluster it is also the same *kind* of film twenty times.
ROTATION_SHARE = 0.4
# Jellyfin caps a single /Items page; pages are walked until TotalRecordCount.
PAGE = 500


class ApiError(RuntimeError):
    """A Jellyfin call failed: carries the path and status, never the token."""


class Jellyfin:
    def __init__(self, base: str, token_file: str) -> None:
        try:
            with open(token_file) as fh:
                token = fh.read().strip()
        except OSError as exc:
            raise ApiError(f"cannot read the token file {token_file} ({exc.strerror})") from exc
        if not token:
            raise ApiError(f"empty token file: {token_file}")
        # "X-Emby-Token" is refused with 401 by Jellyfin >= 12; the legacy header must
        # not be reintroduced (see scripts/bash/common/jellyfin_api.sh).
        self.base = base.rstrip("/")
        self.hdr = {"Authorization": f'MediaBrowser Token="{token}"'}

    def _request(self, path: str, *, method: str = "GET", body: bytes | None = None) -> bytes:
        headers = dict(self.hdr)
        req = urllib.request.Request(f"{self.base}/{path}", data=body, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:200]
            raise ApiError(f"{method} {path.split('?')[0]} -> {exc.code} {detail}") from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"{method} {path.split('?')[0]} -> unreachable ({exc.reason})") from exc

    def get(self, path: str) -> dict:
        raw = self._request(path)
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError as exc:
            raise ApiError(f"GET {path.split('?')[0]} -> not JSON") from exc

    def post(self, path: str) -> dict:
        """POST and return the JSON body (most calls answer empty, /Collections answers Id)."""
        raw = self._request(path, method="POST")
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {}

    def delete(self, path: str) -> None:
        self._request(path, method="DELETE")

    # ---- endpoints -------------------------------------------------------
    def user_id(self, name: str) -> str:
        users = self.get("Users")
        for user in users:
            if user.get("Name") == name:
                return user["Id"]
        names = ", ".join(sorted(u.get("Name") or "?" for u in users)) or "none"
        raise ApiError(f"user {name!r} not found (this server has: {names})")

    def watched_movies(self, uid: str, limit: int) -> list[dict]:
        """Most recently played films first — the taste signal.

        The whole played set is read and sorted here, never a pre-sorted page: this
        server answers ``SortBy=DatePlayed`` **ascending** (``SortDescending`` is
        ignored), so a ``Limit=36`` page returns the 36 *oldest* films and a local
        re-sort can only shuffle that wrong slice. Measured: the newest played film
        was 2026-12-12 while a limited page spanned 2025-07-21…2025-08-09, so every
        seed was a year stale while the run looked healthy.
        """
        out, start = [], 0
        while True:
            page = self.get(
                f"Users/{uid}/Items?IncludeItemTypes=Movie&Recursive=true&IsPlayed=true"
                f"&Limit={PAGE}&startIndex={start}&Fields=UserData")
            items = page.get("Items") or []
            out.extend(i for i in items if i.get("Type") == "Movie")
            start += len(items)
            if not items or start >= int(page.get("TotalRecordCount") or 0):
                break
        out.sort(key=lambda i: (i.get("UserData") or {}).get("LastPlayedDate") or "",
                 reverse=True)
        return out[:limit]

    def similar(self, uid: str, item_id: str, limit: int = 24) -> list[dict]:
        page = self.get(
            f"Items/{item_id}/Similar?UserId={uid}&Limit={limit}"
            f"&Fields=UserData,CommunityRating,ProductionYear,Genres")
        return page.get("Items") or []

    def unwatched_movies(self, uid: str) -> list[dict]:
        """Every film the user has not finished, in a stable order.

        Two traps live here. This server **ignores** ``IsUnplayed`` (and
        ``Filters=IsUnplayed``): the query answers with the whole library — every film
        on the host that prompted this script, while ``IsPlayed=true`` correctly
        reported only the finished ones — so the filter runs on ``UserData.Played``
        after the page arrives. And ``SortBy=Random`` is randomised *server-side*, so a
        rotation built on it reshuffled the collection on every run; the order is stable
        here and the day-seeded sample makes the pick.
        """
        out, start = [], 0
        while True:
            page = self.get(
                f"Users/{uid}/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=SortName"
                f"&Limit={PAGE}&startIndex={start}"
                f"&Fields=UserData,CommunityRating,ProductionYear,Genres")
            items = page.get("Items") or []
            out.extend(i for i in items
                       if i.get("Type") == "Movie"
                       and not (i.get("UserData") or {}).get("Played"))
            start += len(items)
            if not items or start >= int(page.get("TotalRecordCount") or 0):
                return out

    def boxsets(self) -> dict[str, dict]:
        out, start = {}, 0
        while True:
            page = self.get(
                f"Items?IncludeItemTypes=BoxSet&Recursive=true&Limit={PAGE}"
                f"&startIndex={start}")
            items = page.get("Items") or []
            out.update({i["Name"]: i for i in items})
            start += len(items)
            if not items or start >= int(page.get("TotalRecordCount") or 0):
                return out

    def children(self, collection_id: str) -> list[dict]:
        """Direct children — `Recursive=true` is not optional: without it the API
        answers an empty page for a BoxSet, which read as "the collection is empty"
        and made a sync run add everything back on top of itself."""
        page = self.get(
            f"Items?parentId={collection_id}&Recursive=true&Limit={PAGE}")
        return page.get("Items") or []


def film_key(item: dict) -> tuple:
    """The identity of a film in the library: name+year, so a 4K and a 1080p copy of
    the same title collapse. Ids differ per copy, which is the trap."""
    return ((item.get("Name") or "").casefold(), item.get("ProductionYear"))


def film_key_set(items: list[dict]) -> set[tuple]:
    return {film_key(i) for i in items}


def dedupe(items: list[dict]) -> list[dict]:
    """One entry per film: name+year collapses a 4K and a 1080p copy of the same title."""
    seen, out = set(), []
    for item in items:
        k = film_key(item)
        if k in seen:
            continue
        seen.add(k)
        out.append(item)
    return out


def choose(jf: Jellyfin, uid: str, limit: int, seeds: int,
           log) -> tuple[list[dict], dict[str, int], set[str], bool]:
    """Affinity picks first, then a rotating random share.

    Returns (picks, hits, taste_ids, had_history). ``hits`` counts how many seeds
    pointed at a film (the ×N mark); ``taste_ids`` says which picks were actually
    chosen by the taste stage, so a rotation pick that happens to be a neighbour is
    not counted twice in the summary.
    """
    watched = jf.watched_movies(uid, seeds)
    log(f"seed: {len(watched)} film visti di recente")
    scores: dict[str, float] = {}
    meta: dict[str, dict] = {}
    hits: dict[str, int] = {}

    for rank, seed in enumerate(watched):
        # The most recent seed counts double against the oldest one kept.
        seed_weight = 1.0 - 0.5 * (rank / max(1, len(watched) - 1))
        try:
            neighbours = jf.similar(uid, seed["Id"])
        except ApiError as exc:  # one bad seed must not cost the whole row
            log(f"seed {seed.get('Name')!r}: {exc}")
            continue
        for pos, item in enumerate(neighbours):
            if item.get("Type") != "Movie" or (item.get("UserData") or {}).get("Played"):
                continue
            rank_weight = 1.0 - 0.4 * (pos / max(1, len(neighbours) - 1))
            scores[item["Id"]] = scores.get(item["Id"], 0.0) + seed_weight * rank_weight
            hits[item["Id"]] = hits.get(item["Id"], 0) + 1
            meta[item["Id"]] = item

    for item_id, item in meta.items():
        rating = item.get("CommunityRating") or 0
        scores[item_id] += 0.10 * (rating / 10.0)

    n_affinity = limit - int(round(limit * ROTATION_SHARE))
    # One candidate per film *before* the cap: dedupe used to run after selection, so
    # a second copy of the same title consumed a slot and was then dropped, and a
    # nominal twelve-slot taste share silently produced eleven.
    seen_keys: set[tuple] = set()
    candidates: list[str] = []
    for item_id in sorted(scores, key=lambda i: (-scores[i], meta[i].get("Name") or "")):
        item = meta[item_id]
        key = film_key(item)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        candidates.append(item_id)
    # Diversity cap, applied across *every* genre a film carries. Keying on the first
    # tag was useless: Jellyfin sorts genres alphabetically, so the Shrek films split
    # between "Adventure" and "Animation" and a first-tag cap never saw the cluster —
    # the row came back with fourteen animated titles. A candidate is skipped when any
    # of its genres is already at the cap; a relaxed second pass then fills the row
    # from what the cap excluded, so diversity never costs the collection its length.
    cap = max(3, n_affinity // 3)
    per_genre: dict[str, int] = {}
    picked: list[dict] = []
    taken: set[str] = set()
    for item_id in candidates:
        if len(picked) >= n_affinity:
            break
        item = meta[item_id]
        genres = item.get("Genres") or ["?"]
        if any(per_genre.get(g, 0) >= cap for g in genres):
            continue
        for genre in genres:
            per_genre[genre] = per_genre.get(genre, 0) + 1
        picked.append(item)
        taken.add(item_id)
    for item_id in candidates:
        if len(picked) >= n_affinity:
            break
        if item_id not in taken:
            picked.append(meta[item_id])
            taken.add(item_id)
    picks = picked[:n_affinity]

    # The rotation share: random unwatched films, deterministic within the day. The pool
    # is filtered by name+year too, not only by id: a library that holds the same film
    # twice (4K + 1080p) would otherwise let the rotation re-add the copy the taste
    # stage had just deduped away, and the row showed the same title twice.
    taste_ids = {i["Id"] for i in picks}
    taste_keys = film_key_set(picks)
    rng = random.Random(date.today().toordinal())
    chosen = set(taste_ids)
    pool = [i for i in jf.unwatched_movies(uid)
            if i["Id"] not in chosen and film_key(i) not in taste_keys]
    log(f"pool: {len(pool)} film non visti")
    rng.shuffle(pool)
    for item in dedupe(pool):
        if len(picks) >= limit:
            break
        picks.append(item)
    return picks[:limit], hits, taste_ids, bool(watched)


def sync(jf: Jellyfin, picks: list[dict], name: str, log) -> tuple[str, int, int]:
    """Create or diff-update the collection. Returns (verb, added, removed).

    No image is set on the collection: this server (12.4.0) answers 500 to
    ``POST /Items/{id}/Images/Primary`` for a BoxSet — the log shows a foreign-key
    failure inserting into ``BaseItemImageInfos``, reproduced on a collection created
    with and without a ``parentId``. The tile renders without a poster; every film
    inside keeps its own, and the collection is still listed under *Collections*.
    """
    ids = [i["Id"] for i in picks]
    existing = jf.boxsets().get(name)
    if existing is None:
        jf.post(f"Collections?name={urllib.parse.quote(name)}&ids={','.join(ids)}")
        return "created", len(ids), 0

    cid = existing["Id"]
    current = {i["Id"] for i in jf.children(cid)}
    wanted = set(ids)
    add = [i for i in ids if i not in current]
    remove = sorted(current - wanted)
    # Additions first: if the add fails the row is briefly too long, which is
    # recoverable; removing first left it short until the next run (a "collection"
    # the user opens and finds half empty), and the two calls are not one transaction.
    if add:
        jf.post(f"Collections/{cid}/Items?ids={','.join(add)}")
    if remove:
        jf.delete(f"Collections/{cid}/Items?ids={','.join(remove)}")
    return "updated", len(add), len(remove)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Keep a Jellyfin collection of unwatched films worth watching.")
    ap.add_argument("--limit", type=int, default=20, help="films in the collection (20)")
    ap.add_argument("--seeds", type=int, default=12, help="recent films used as taste (12)")
    ap.add_argument("--user", required=True, help="Jellyfin user name (shown in the UI)")
    ap.add_argument("--collection", default=COLLECTION, help=f"collection name ({COLLECTION})")
    ap.add_argument("--api", default=DEFAULT_API, help=f"Jellyfin base URL ({DEFAULT_API})")
    ap.add_argument("--token-file", default=DEFAULT_TOKEN_FILE,
                    help="API token file (default: ~/.config/jellyfin-pick/token)")
    ap.add_argument("--print", dest="dry_run", action="store_true",
                    help="show the picks without touching Jellyfin")
    ap.add_argument("--dry-run", dest="dry_run", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    def log(msg: str) -> None:
        if args.verbose or args.dry_run:
            print(msg, file=sys.stderr)

    if args.limit < 1:
        print("error: --limit must be >= 1")
        return 1

    try:
        jf = Jellyfin(args.api, args.token_file)
        uid = jf.user_id(args.user)
        picks, hits, taste_ids, history = choose(jf, uid, args.limit, args.seeds, log)
        if not picks:
            print(f"{args.collection}: no unwatched film in the library - unchanged")
            return 0
        if args.dry_run:
            for item in picks:
                mark = f"x{hits[item['Id']]}" if item["Id"] in taste_ids else "rotation"
                year = item.get("ProductionYear") or "?"
                print(f"  {item.get('Name')} ({year}) - {mark}", file=sys.stderr)
            print(f"{args.collection}: dry run, {len(picks)} films (nothing written)")
            return 0
        verb, added, removed = sync(jf, picks, args.collection, log)
    except ApiError as exc:
        print(f"error: {exc} - collection unchanged")
        return 1

    affinity = sum(1 for i in picks if i["Id"] in taste_ids)
    basis = "from taste" if history else "no history: rotation only"
    diff = f" +{added}" + (f" -{removed}" if removed else "")
    print(f"{args.collection}: {len(picks)} films ({affinity} {basis}, "
          f"{len(picks) - affinity} rotation) - {verb}{diff}")
    if args.verbose:
        for item in picks:
            print(f"  {item.get('Name')} ({item.get('ProductionYear') or '?'})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
