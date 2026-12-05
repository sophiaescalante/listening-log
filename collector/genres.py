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
    time.sleep(0.25)  # stay polite with Last.fm's rate limits
    try:
        data = r.json()
    except ValueError:
        return None
    if "error" in data:
        # 6 = artist not found: a real "no tags". Anything else (bad key, Pro
        # required, outage) is temporary, so don't remember it as empty.
        if data.get("error") == 6:
            return []
        print(f"Last.fm tag lookup failed for {name!r}: {data.get('message')}")
        return None
    tags = data.get("toptags", {}).get("tag", [])
    return [[t["name"].lower(), int(t["count"])] for t in tags]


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
        return None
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


# Saved instead of [] once Spotify has also been asked and had no genres, so we
# don't ask again every run. Score 0 means split_tags ignores it.
CHECKED_SPOTIFY = ["(no genres on spotify)", 0]


def with_spotify(artist, raw):
    """raw is Last.fm's answer: tags, [] (none), or None (couldn't ask).

    Returns (tags, save_it). Tries Spotify whenever Last.fm had nothing.
    """
    if raw:
        return raw, True
    sp = spotify_tags(artist)
    if sp:
        return sp, True
    if sp == []:
        return [CHECKED_SPOTIFY], True   # both sources checked: no genres
    # Spotify couldn't be asked (no ID yet / no creds / error)
    return [], raw is not None           # keep Last.fm's real "none"; retry failures


def get_raw_tags(artist):
    cache = load_cache()
    if artist in cache:
        cached = cache[artist]
        if cached:                       # real tags, or already checked on Spotify
            return cached
        tags, save = with_spotify(artist, None)  # old empty entry: give Spotify a try
        if tags and save:
            cache[artist] = tags
            save_cache()
        return tags

    raw = fetch_raw(artist)
    plain = strip_accents(artist)
    if not raw and raw is not None and plain != artist:
        raw = fetch_raw(plain)

    tags, save = with_spotify(artist, raw)
    if save:
        cache[artist] = tags
        save_cache()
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