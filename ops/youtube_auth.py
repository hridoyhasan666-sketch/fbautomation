"""
One-time YouTube login: prints the refresh token to store as the YOUTUBE_REFRESH_TOKEN GitHub secret.

    python -m ops.youtube_auth

Needs YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET (an OAuth client of type "Desktop app"),
from .env or typed in when asked. Sign in with the Google account that owns the channel,
and pick the channel itself if Google asks which one.
"""

import os
import secrets
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from dotenv import load_dotenv

# force-ssl also allows editing titles and descriptions (ops/youtube_seo_update.py).
SCOPE = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.force-ssl"


def main():
    load_dotenv()
    client_id = os.getenv("YOUTUBE_CLIENT_ID") or input("YOUTUBE_CLIENT_ID: ").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET") or input("YOUTUBE_CLIENT_SECRET: ").strip()
    state = secrets.token_urlsafe(16)
    result = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] == state:
                result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("<h3>Done. You can close this tab and go back to the terminal.</h3>".encode())
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state})
    print(f"Opening the Google sign-in page. If it does not open, paste this into your browser:\n{url}\n")
    webbrowser.open(url)
    server.serve_forever()

    if "code" not in result:
        raise SystemExit(f"Sign-in did not finish: {result.get('error', 'no code returned')}")
    tokens = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "code": result["code"], "client_id": client_id, "client_secret": client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code"}).json()
    if "refresh_token" not in tokens:
        raise SystemExit(f"No refresh token returned: {tokens}")

    channel = requests.get("https://www.googleapis.com/youtube/v3/channels", timeout=30,
                           params={"part": "snippet", "mine": "true"},
                           headers={"Authorization": f"Bearer {tokens['access_token']}"}).json()
    items = channel.get("items") or []
    print(f"Signed in to channel: {items[0]['snippet']['title'] if items else '(could not read channel name)'}\n")
    print("Add this as the GitHub secret YOUTUBE_REFRESH_TOKEN (keep it private):\n")
    print(tokens["refresh_token"])


if __name__ == "__main__":
    main()
