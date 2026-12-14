# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""Hermetic tests for jellyfin_pick.choose(): a fake client, no server, no token.

Two rules were wrong once each while every run looked healthy, so both are pinned here
with the fixture that exposes them:

  1. THE SPLIT — "12 from taste, 8 rotation" must count the films the taste stage chose,
     not every pick that appears in some seed's neighbour list. Here every pool film is
     also a neighbour, so a split derived from the neighbour lists would say 20/0.
  2. THE DEDUPE — one candidate per film (name+year) before the genre cap. The fixture
     holds thirteen distinct films with one title present twice; deduping after selection
     cost a slot and the taste stage produced eleven instead of twelve.

Also: no finished film may enter the row, no id or title may repeat, and two runs on the
same day must agree (a rerun is a no-op, not a churn).

Run: uv run tests/test_pick.py
"""
import importlib.util
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("jellyfin_pick", HERE.parent / "jellyfin_pick.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

fails: list[str] = []


def check(ok: bool, msg: str) -> None:
    if not ok:
        fails.append(msg)


def movie(i, name, year, genres, played=False):
    return {"Id": f"id{i}", "Name": name, "ProductionYear": year, "Type": "Movie",
            "Genres": genres, "CommunityRating": 7.0, "UserData": {"Played": played}}


SAME = ("Same Film", 2005)
catalogue = [movie(2, *SAME, ["Drama"]), movie(3, *SAME, ["Drama"])]
catalogue += [movie(100 + i, f"Film {i}", 1990 + i,
                    ["Comedy", "Drama"] if i % 2 else ["Thriller", "Drama"])
              for i in range(12)]
PLAYED = movie(50, "Already Seen", 1990, ["Drama"], played=True)


class Fake:
    """The three calls choose() makes. ``unwatched_movies`` drops finished films, like
    the real client; ``similar`` returns the finished one on purpose, to be filtered."""

    def watched_movies(self, uid, limit):
        return [movie(900, "Seed A", 2010, ["Drama"]), movie(901, "Seed B", 2011, ["Drama"])]

    def similar(self, uid, item_id, limit=24):
        return list(catalogue) + [PLAYED]

    def unwatched_movies(self, uid):
        return [m for m in catalogue if not m["UserData"]["Played"]]


picks, hits, taste_ids, _ = mod.choose(Fake(), "u1", 20, 2, lambda m: None)
n_affinity = 20 - round(20 * mod.ROTATION_SHARE)
n_unique = len({(m["Name"].casefold(), m["ProductionYear"]) for m in catalogue})

check(len(picks) == n_unique, f"picks {len(picks)} != {n_unique} distinct films available")
check(len(taste_ids) == n_affinity,
      f"taste {len(taste_ids)} != {n_affinity} (a duplicate copy must cost no slot)")
check(not any(p["Id"] == PLAYED["Id"] for p in picks),
      "a film the user already finished entered the row")

rotation = [p for p in picks if p["Id"] not in taste_ids]
check(all(p["Id"] in hits for p in rotation), "fixture: rotation picks are not neighbours, "
      "so the double count is no longer exercised")
check(len(taste_ids) + len(rotation) == len(picks), "taste + rotation does not add up")

keys = [((p["Name"] or "").casefold(), p.get("ProductionYear")) for p in picks]
check(len(set(keys)) == len(keys), "the same film (name+year) was picked twice")
check(len({p["Id"] for p in picks}) == len(picks), "the same id was picked twice")

again, _, _, _ = mod.choose(Fake(), "u1", 20, 2, lambda m: None)
check([p["Id"] for p in again] == [p["Id"] for p in picks],
      "two runs on the same day picked different films (a rerun would churn the row)")

for msg in fails:
    print(f"FAIL {msg}")
print(f"{'OK' if not fails else 'FAILED'}: {len(fails)} problem(s)")
sys.exit(1 if fails else 0)
