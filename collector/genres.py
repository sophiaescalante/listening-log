import json
import os
import time
import unicodedata

import requests
from dotenv import load_dotenv

load_dotenv()
API_KEY = os.getenv("LASTFM_API_KEY")
LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"
TAGS_PATH = "data/artist_tags.json"          # cache of artist tags (committed)
ARTIST_IDS_PATH = "data/spotify_artists.json"  # artist -> Spotify ID (from collect_spotify.py)
OVERRIDES_PATH = "data/genre_overrides.json"  # genres you assign by hand
MIN_TAG_COUNT = 20  # ignore tags Last.fm scores below this (0-100)

# Places, nationalities, languages: useful for the map, not for genres.
# Expand as you spot more.
ORIGIN_TAGS = {
    "german", "germany", "usa", "uk", "american", "british", "australia",
    "australian", "canadian", "canada", "puerto rico", "los angeles",
    "london", "swedish", "sweden", "dutch", "netherlands", "french",
    "france", "danish", "denmark", "spanish", "latin",
}

# Junk that is neither a genre nor a place.
NOISE_TAGS = {
    "seen live", "favorites", "favourites", "favorite", "favourite",
    "male vocalists", "female vocalists", "singer-songwriter",
    "albums i own", "spotify", "00s", "10s", "90s", "80s",
}

_cache = None


def load_cache():
    global _cache
    if _cache is None:
        try:
            with open(TAGS_PATH) as f:
                _cache = json.load(f)
        except FileNotFoundError:
            _cache = {}
    return _cache


def save_cache():
    os.makedirs(os.path.dirname(TAGS_PATH), exist_ok=True)
    with open(TAGS_PATH, "w") as f:
        json.dump(_cache, f, indent=1, ensure_ascii=False, sort_keys=True)


def strip_accents(text):
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def fetch_raw(name):
    """Ask Last.fm for an artist's tags. Returns [[tag, score], ...]."""
    try:
        r = requests.get(
        LASTFM_URL,
        params={
            "method": "artist.gettoptags",
            "artist": name,
            "api_key": API_KEY,
            "format": "json",
            "autocorrect": 1,
        },
        timeout=10,
        )
    except requests.RequestException as e:
        print(f"Last.fm tag lookup failed for {name!r}: {e}")
        return None
    finally:
        time.sleep(0.25)  # stay polite with Last.fm's rate limits, even after errors
    try:
        data = r.json()
    except ValueError:
        return None
    if "error" in data:
        # 6 = artist not found: a real "no tags". Anything else (bad key, Pro
        # required, outage) is temporary, so don't remember it as empty.
        # 33 = "Pro Required": Last.fm won't answer without a paid plan, so treat
        # it as "no tags" (the other sources still get asked).
        if data.get("error") in (6, 33):
            return []
        print(f"Last.fm tag lookup failed for {name!r}: {data.get('message')}")
        return None
    tags = data.get("toptags", {}).get("tag", [])
    return [[t["name"].lower(), int(t["count"])] for t in tags]


MB_URL = "https://musicbrainz.org/ws/2/artist/"
MB_HEADERS = {"User-Agent": "listening-log/1.0 (https://github.com/sophiaescalante/listening-log)"}
MB_MAX_PER_RUN = 60   # MusicBrainz allows ~1 request/second; the rest wait for the next run
_mb_used = 0


def norm_name(text):
    return "".join(c for c in strip_accents(text or "").lower() if c.isalnum())


def musicbrainz_tags(artist):
    """Community genre tags from MusicBrainz (free, no key). Same shape as Last.fm:
    [[tag, score 0-100], ...]; [] = not found / untagged; None = couldn't ask (retry later)."""
    global _mb_used
    if _mb_used >= MB_MAX_PER_RUN:
        return None
    _mb_used += 1
    safe = artist.replace('"', " ")
    try:
        r = requests.get(MB_URL, params={"query": f'artist:"{safe}"', "fmt": "json", "limit": 5},
                         headers=MB_HEADERS, timeout=15)
        if r.status_code == 503:  # "slow down": stop asking for the rest of this run
            print("MusicBrainz says slow down; remaining lookups wait for the next run.")
            _mb_used = MB_MAX_PER_RUN
            return None
        if r.status_code != 200:
            print(f"MusicBrainz lookup failed for {artist!r}: HTTP {r.status_code}")
            return None
        found = r.json().get("artists")
    except (requests.RequestException, ValueError, AttributeError) as e:
        print(f"MusicBrainz lookup failed for {artist!r}: {e}")
        return None
    finally:
        time.sleep(1.1)  # MusicBrainz allows about 1 request per second
    if not isinstance(found, list):
        return None
    want = norm_name(artist)
    for a in found:
        if not isinstance(a, dict) or a.get("score", 0) < 90 or norm_name(a.get("name")) != want:
            continue
        tags = [t for t in a.get("tags") or [] if isinstance(t, dict) and t.get("count", 0) > 0 and t.get("name")]
        if not tags:
            continue  # maybe a same-name artist further down has tags
        top = max(t["count"] for t in tags)
        tags.sort(key=lambda t: -t["count"])
        # scale to 0-100 like Last.fm (weak tags stay weak, so MIN_TAG_COUNT filters them)
        return [[t["name"].lower(), round(100 * t["count"] / top)] for t in tags[:8]]
    return []


_spotify = None


def spotify_tags(artist):
    """Spotify's genres for an artist, as [[genre, 100], ...]. None if we can't ask.

    Used when Last.fm's tag lookup isn't available (it now requires Last.fm Pro).
    Uses the app's client credentials, and the artist ID saved by collect_spotify.py.
    """
    global _spotify
    try:
        with open(ARTIST_IDS_PATH, encoding="utf-8") as f:
            artist_id = json.load(f).get(artist)
    except (FileNotFoundError, ValueError):
        artist_id = None
    if not artist_id or not (os.getenv("SPOTIPY_CLIENT_ID") and os.getenv("SPOTIPY_CLIENT_SECRET")):
        return []  # nothing Spotify can tell us (and its genres are mostly retired anyway)
    try:
        if _spotify is None:
            import spotipy
            from spotipy.oauth2 import SpotifyClientCredentials
            _spotify = spotipy.Spotify(auth_manager=SpotifyClientCredentials(),
                                       requests_timeout=15, retries=0, status_retries=0)
        info = _spotify.artist(artist_id)
        time.sleep(0.1)
    except Exception as e:  # rate limit, outage, removed endpoint: try again next run
        print(f"Spotify genre lookup failed for {artist!r}: {e}")
        return None
    return [[g.lower(), 100] for g in info.get("genres", [])]


# Saved instead of [] once every source has been asked and none had genres,
# so they aren't re-asked every run. Score 0 means split_tags ignores it.
NO_GENRES = ["(no genres found)", 0]
RETRY_MARKERS = ([], [["(no genres on spotify)", 0]])  # older "nothing" entries: ask again once


def with_fallbacks(artist, raw):
    """raw is Last.fm's answer: tags, [] (none), or None (couldn't ask).

    Returns (tags, save_it). When Last.fm has nothing, tries MusicBrainz, then Spotify.
    """
    if raw and split_tags(artist, raw)[0]:
        return raw, True
    answers = [raw]
    origins_only = raw or None         # tags that were only places/noise, kept for origins
    for source in (musicbrainz_tags, spotify_tags):
        got = source(artist)
        if got and split_tags(artist, got)[0]:
            return got, True
        if got:
            origins_only = origins_only or got
            got = []                   # answered, but nothing usable as a genre
        answers.append(got)
    if all(x == [] or (x and not split_tags(artist, x)[0]) for x in answers):
        return (origins_only or [NO_GENRES]), True  # every source answered: no genres
    return [], False                   # something couldn't be asked: retry next run


_this_run = {}  # failed lookups this run, so get_genres + get_origins don't ask twice


def get_raw_tags(artist):
    if artist in _this_run:
        return _this_run[artist]
    cache = load_cache()
    cached = cache.get(artist)
    if cached is not None and cached not in RETRY_MARKERS:
        return cached                  # real tags, or every source already checked

    if cached is None:
        raw = fetch_raw(artist)
        plain = strip_accents(artist)
        if not raw and raw is not None and plain != artist:
            raw = fetch_raw(plain)
    else:
        raw = []                       # Last.fm already said nothing before

    tags, save = with_fallbacks(artist, raw)
    if save:
        cache[artist] = tags
        save_cache()
    else:
        _this_run[artist] = tags
    return tags


def split_tags(artist, raw):
    genres, origins = [], []
    for name, score in raw:
        if score < MIN_TAG_COUNT or name in NOISE_TAGS or name == artist.lower():
            continue
        bucket = origins if name in ORIGIN_TAGS else genres
        if name not in bucket:
            bucket.append(name)
    return genres[:5], origins[:3]


def load_overrides():
    """Genres you assign by hand, for artists Last.fm has no tags for."""
    try:
        with open(OVERRIDES_PATH) as f:
            return {k.lower(): v for k, v in json.load(f).items()}
    except FileNotFoundError:
        return {}


def get_genres(artist):
    override = load_overrides().get(artist.lower())
    if override:
        return override
    return split_tags(artist, get_raw_tags(artist))[0]


def get_origins(artist):
    return split_tags(artist, get_raw_tags(artist))[1]


if __name__ == "__main__":
    for a in ["Jaden Bojsen", "Keanu Silva", "Crunkz", "Bad Bunny",
              "RÜFÜS DU SOL", "Collem"]:
        print(a, "->", get_genres(a) or "Unknown",
              "| origin:", get_origins(a) or "-")