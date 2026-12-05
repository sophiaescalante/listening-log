"""Pulls your recently played tracks from Spotify (free, no Last.fm Pro needed).

Spotify only remembers your last 50 plays, so this runs every 30 minutes (see
the GitHub workflow) and adds anything new to the local SQLite cache. Each play's
Spotify ID and album cover come along for free, so the preview player and
cover art no longer need a search.

Needs these environment variables (in .env locally, repo secrets on GitHub):
    SPOTIPY_CLIENT_ID, SPOTIPY_CLIENT_SECRET   your Spotify app
    SPOTIFY_REFRESH_TOKEN                      from `python collector/spotify_login.py`
"""
import json
import os
import sqlite3
from datetime import datetime

import spotipy
from dotenv import load_dotenv
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.oauth2 import SpotifyOAuth

from spotify_ids import key_for, load_ids, save_ids

ARTIST_IDS_PATH = "data/spotify_artists.json"  # artist name -> Spotify artist ID (for genres)


def load_artist_ids():
    try:
        with open(ARTIST_IDS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def save_artist_ids(ids):
    os.makedirs(os.path.dirname(ARTIST_IDS_PATH), exist_ok=True)
    tmp = ARTIST_IDS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(ids, f, ensure_ascii=False, indent=0, sort_keys=True)
        f.write("\n")
    os.replace(tmp, ARTIST_IDS_PATH)  # all-or-nothing, so a crash can't leave half a file

load_dotenv()
DB_PATH = "data/raw/cache.db"
SCOPE = "user-read-recently-played"
REDIRECT_URI = os.getenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:8888/callback")


def get_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS scrobbles (
            uts         INTEGER,
            artist      TEXT,
            artist_mbid TEXT,
            track       TEXT,
            album       TEXT,
            PRIMARY KEY (uts, artist, track)
        )
        """
    )
    cols = [r[1] for r in conn.execute("PRAGMA table_info(scrobbles)")]
    if "image" not in cols:  # album cover URL (aggregate.py picks this up)
        conn.execute("ALTER TABLE scrobbles ADD COLUMN image TEXT DEFAULT ''")
    return conn


def make_client():
    refresh = os.getenv("SPOTIFY_REFRESH_TOKEN")
    if not refresh:
        raise SystemExit(
            "SPOTIFY_REFRESH_TOKEN is missing. Run `python collector/spotify_login.py` "
            "once and save what it prints (in .env and as a GitHub secret)."
        )
    oauth = SpotifyOAuth(scope=SCOPE, redirect_uri=REDIRECT_URI,
                         cache_handler=MemoryCacheHandler(), open_browser=False)
    token = oauth.refresh_access_token(refresh)
    return spotipy.Spotify(auth=token["access_token"], requests_timeout=15, retries=2)


def to_uts(played_at):
    # "2026-12-04T21:42:30.123Z" -> seconds since 1970 (UTC)
    return int(datetime.fromisoformat(played_at.replace("Z", "+00:00")).timestamp())


def main():
    sp = make_client()
    conn = get_db()
    ids = load_ids()
    artist_ids = load_artist_ids()

    items = sp.current_user_recently_played(limit=50).get("items", [])
    added = 0
    for it in items:
        t = it["track"]
        artist = t["artists"][0]["name"] if t.get("artists") else "unknown"
        images = (t.get("album") or {}).get("images") or []
        image = images[-2]["url"] if len(images) >= 2 else (images[0]["url"] if images else "")
        cur = conn.execute(
            "INSERT OR IGNORE INTO scrobbles (uts, artist, artist_mbid, track, album, image) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (to_uts(it["played_at"]), artist, "", t["name"],
             (t.get("album") or {}).get("name", ""), image),
        )
        added += cur.rowcount
        if t.get("id"):
            ids[key_for(artist, t["name"])] = t["id"]  # exact ID, no search needed
        if t.get("artists") and t["artists"][0].get("id"):
            artist_ids[artist] = t["artists"][0]["id"]
    conn.commit()
    save_ids(ids)
    save_artist_ids(artist_ids)

    total = conn.execute("SELECT COUNT(*) FROM scrobbles").fetchone()[0]
    print(f"Fetched {len(items)} recent plays, {added} new. Cache now has {total}.")
    if len(items) == 50 and added == 50:
        print("Heads up: all 50 were new, so some plays may have been missed "
              "(Spotify only keeps the last 50). Running more often would help.")
    conn.close()


if __name__ == "__main__":
    main()
