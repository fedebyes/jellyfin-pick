# jellyfin-pick

A **"Pick for me"** row in Jellyfin, built only from what you already own.

Jellyfin has no recommendation engine. Continue Watching follows you from one episode to
the next, the "similar" strip on a detail page is genre matching inside your library, and
*Shuffle* on a library page is a blind random pick that includes the films nobody wants to
watch. What it cannot do is answer *"just put something in front of me that I will
probably like"*.

`jellyfin-pick` does exactly that, and it needs **no TMDb account, no API key, no plugin,
no container**: it reads your watch history and your unwatched films through Jellyfin's
own API and keeps a collection up to date.

```console
$ jellyfin_pick.py --user alice
Pick for me: 20 films (12 from taste, 8 rotation) - updated +5 -5
```

## What it does

1. **Taste.** Reads the films the user finished, most recent first (sorted locally — see
   [server quirks](#jellyfin-server-quirks)).
2. **Neighbours.** For each seed asks Jellyfin `/Items/{id}/Similar`, which returns
   in-library titles each carrying that user's `UserData`, so a film already watched is
   filtered out instead of being suggested back.
3. **Score.** A candidate scores by how many seeds point at it, weighted by the seed's
   recency and by its rank inside a seed's list, plus a small credit for the community
   rating. A per-genre cap (across *all* of a film's genres) stops the row from
   collapsing onto one cluster.
4. **Rotation.** 40 % of the row is a random sample of unwatched films, seeded by the day
   number: the row moves day to day, and a rerun on the same day is a no-op rather than a
   churn.
5. **Sync.** Creates the collection if missing, otherwise diffs it (add, then remove) —
   never a rebuild, so Jellyfin keeps the item identity and clients do not blink.

The result is a normal `BoxSet` in your *Collections* library: posters, synopsis, a
working Play button, on every client including a TV.

## Install

One file, standard library only, [PEP 723](https://peps.python.org/pep-0723/) inline
metadata. `uv run` handles it; `python3 jellyfin_pick.py` works too.

```bash
mkdir -p ~/.config/jellyfin-pick
install -m 600 /dev/stdin ~/.config/jellyfin-pick/token   # paste an API key, Ctrl-D
```

Get the key in Jellyfin: **Dashboard → API Keys → +**, any app name. Then:

```bash
uv run jellyfin_pick.py --user alice --print     # look before touching anything
uv run jellyfin_pick.py --user alice             # create/update the collection
```

| Flag | Default | Meaning |
|---|---|---|
| `--user` | *(required)* | Jellyfin user name |
| `--limit` | `20` | films in the collection |
| `--seeds` | `12` | recently finished films used as taste |
| `--collection` | `Pick for me` | collection name |
| `--api` | `http://127.0.0.1:8096` | server base URL |
| `--token-file` | `~/.config/jellyfin-pick/token` | where the API key lives |
| `--print` | | show the picks, write nothing |
| `--verbose` | | per-seed diagnostics on stderr |

Exit code `0` on success, `1` if Jellyfin refuses a call or the token is missing —
a failure never leaves a half-filled row.

## Scheduling

Collection membership is not recomputed by Jellyfin, so run it daily. Cron:

```cron
15 7 * * *  /usr/bin/uv run --quiet /opt/jellyfin-pick/jellyfin_pick.py --user alice
```

or a systemd **user** timer (`~/.config/systemd/user/jellyfin-pick.{service,timer}`):

```ini
[Unit]
Description=Refresh the Jellyfin "Pick for me" collection

[Service]
Type=oneshot
ExecStart=/usr/bin/uv run --quiet /opt/jellyfin-pick/jellyfin_pick.py --user alice
```

```ini
[Unit]
Description=Daily jellyfin-pick refresh

[Timer]
OnCalendar=*-*-* 07:15:00
Persistent=true

[Install]
WantedBy=timers.target
```

## Jellyfin server quirks

These were measured on **Jellyfin 12.4.0**; each one silently produced a wrong or empty
result before it was handled, and each is handled in the code with a comment explaining
why. If you port this to another server version, they are the first things to re-check.

| Symptom | Cause | Handling here |
|---|---|---|
| `401` on every call with `X-Emby-Token` | the legacy header is refused by Jellyfin ≥ 12 | `Authorization: MediaBrowser Token="…"` |
| `IsUnplayed` / `Filters=IsUnplayed` returns the whole library | flag ignored (while `IsPlayed=true` is correct) | filter `UserData.Played` client-side, per page |
| `SortBy=DatePlayed` comes back **ascending**, `SortDescending` ignored | a `Limit=36` page therefore holds the 36 *oldest* films | page the whole played set, sort locally — re-sorting the returned slice is not a fix |
| the collection churns on every run (`+7 -7` in a minute) | `SortBy=Random` is randomised **server-side** | stable order + `random.Random(day ordinal)` |
| a `BoxSet` reports zero children | `/Items?parentId=` needs `Recursive=true` | always pass it |
| `POST /Collections` with a JSON body → `500 NullReferenceException` | body unsupported | params in query: `?name=&ids=` |
| image upload to the collection → `500`, FK failure in `BaseItemImageInfos` | BoxSet images are not persisted this way | no poster on the collection; the films inside keep theirs |

## Is this a Jellyfin plugin?

No, and it cannot be: the plugin catalogue lists compiled .NET plugins hosted **inside**
the server (`targetAbi`, a release `.zip`, a checksum). This is a script that talks to the
HTTP API from outside — nothing to install into Jellyfin, nothing to restart, no C# to
maintain. It runs on the same host as the server, or anywhere that can reach it.

If you want a real engine with match percentages *inside* the UI, look at
[`JellyPlugins/jellyfin-helper`](https://github.com/JellyPlugins/jellyfin-helper) instead
— it blends heuristic, learned and neural scoring over your watch history, needs Jellyfin
12.4+, and installs from its own plugin repository (add
`https://raw.githubusercontent.com/JellyPlugins/jellyfin-helper/main/manifest.json` under
Dashboard → Plugins → Repositories, then restart). This project deliberately stays on the
HTTP API: nothing inside the server, nothing to restart, no C# to maintain.

## Limits worth knowing

- **Picks only among titles you already have.** For discovery of films you do not own you
  need an external catalogue, i.e. a TMDb key (that is what [NextUp](https://github.com/20BBrown14/NextUp)
  and similar do).
- **Thin history, weak taste.** No finished films, or none in years, means the row is
  mostly rotation — which is still usable, just not personal.
- **Series are not covered**, films only.
- **No poster on the collection** itself (see the quirks table).
- The collection is global to the server; per-user visibility comes from Jellyfin's own
  library access rules.

## Tests

```bash
uv run tests/test_pick.py     # hermetic: a fake client, no server, no token
```

The test pins the two rules that were wrong once each while every run looked healthy: the
taste/rotation split counts what the taste stage chose (not every pick that happens to be a
neighbour), and one candidate per film *before* the genre cap (deduping after selection
silently cost a slot). Mutating either one back makes it fail.

## License

MIT — see [LICENSE](LICENSE).
