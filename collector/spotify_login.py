"""One-time Spotify login. Prints the refresh token the hourly job needs.

1. In your Spotify app (developer.spotify.com/dashboard) → Settings → Redirect URIs,
   add:  http://127.0.0.1:8888/callback   and save.
2. Run:  python collector/spotify_login.py
3. Approve in the browser window that opens.
4. Copy the printed token into .env as SPOTIFY_REFRESH_TOKEN=...
   and into GitHub → repo Settings → Secrets and variables → Actions → New secret.
"""
import os

from dotenv import load_dotenv
from spotipy.cache_handler import MemoryCacheHandler
from spotipy.oauth2 import SpotifyOAuth

load_dotenv()
oauth = SpotifyOAuth(
    scope="user-read-recently-played",
    redirect_uri=os.getenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:8888/callback"),
    cache_handler=MemoryCacheHandler(),
    open_browser=True,
)
token = oauth.get_access_token(as_dict=True)
print("\nSPOTIFY_REFRESH_TOKEN (keep this private, it's like a password):\n")
print(token["refresh_token"])
