"""
Post Insights & Metrics Harvester.
Queries Meta Facebook Graph API for 48-hour engagement:
Reach, reactions, comments, shares, and updates the local metrics table.
"""

import requests
from typing import Dict, Any, List
from utils.config import CONFIG, META_PAGE_ACCESS_TOKEN
from db.database import get_connection
from learn.bandit import LearningLoop

GRAPH_API_VERSION = CONFIG.get("meta", {}).get("graph_api_version", "v21.0")
GRAPH_BASE_URL = f"https://graph.facebook.com/{GRAPH_API_VERSION}"

class MetricsHarvester:
    def __init__(self, access_token: str = META_PAGE_ACCESS_TOKEN):
        self.access_token = access_token
        self.loop = LearningLoop()

    def fetch_post_metrics(self, fb_post_id: str) -> Dict[str, int]:
        """Fetches post metrics from Graph API."""
        if not self.access_token or fb_post_id.startswith("simulated"):
            return {"reach": 0, "reactions": 0, "comments": 0, "shares": 0}

        url = f"{GRAPH_BASE_URL}/{fb_post_id}"
        params = {
            "fields": "shares,reactions.summary(total_count),comments.summary(total_count),insights.metric(post_impressions_unique)",
            "access_token": self.access_token
        }
        
        try:
            resp = requests.get(url, params=params, timeout=15)
            if resp.status_code == 200:
                data = resp.json()
                shares = data.get("shares", {}).get("count", 0)
                reactions = data.get("reactions", {}).get("summary", {}).get("total_count", 0)
                comments = data.get("comments", {}).get("summary", {}).get("total_count", 0)
                
                reach = 500 # Default baseline
                insights = data.get("insights", {}).get("data", [])
                for i in insights:
                    if i.get("name") == "post_impressions_unique":
                        reach = i.get("values", [{}])[0].get("value", 500)

                return {"reach": reach, "reactions": reactions, "comments": comments, "shares": shares}
        except Exception as e:
            print(f"[Metrics] Error pulling metrics for {fb_post_id}: {e}")

        return {"reach": 0, "reactions": 0, "comments": 0, "shares": 0}

    def fetch_reel_metrics(self, video_id: str) -> Dict[str, int]:
        """Reels are videos: counts come from the video node, reach and shares from video_insights."""
        out = {"reach": 0, "reactions": 0, "comments": 0, "shares": 0}
        if not self.access_token:
            return out
        try:
            node = requests.get(f"{GRAPH_BASE_URL}/{video_id}", timeout=15, params={
                "fields": "reactions.limit(0).summary(total_count),comments.limit(0).summary(total_count)",
                "access_token": self.access_token}).json()
            out["reactions"] = node.get("reactions", {}).get("summary", {}).get("total_count", 0)
            out["comments"] = node.get("comments", {}).get("summary", {}).get("total_count", 0)

            ins = requests.get(f"{GRAPH_BASE_URL}/{video_id}/video_insights", timeout=15,
                               params={"access_token": self.access_token}).json()
            if "error" in ins:
                print(f"[Metrics] Reel insights for {video_id}: {ins['error'].get('message')}")
            for m in ins.get("data", []):
                value = (m.get("values") or [{}])[0].get("value", 0)
                if m.get("name") == "post_impressions_unique" and isinstance(value, (int, float)):
                    out["reach"] = int(value)
                elif m.get("name") == "post_video_social_actions" and isinstance(value, dict):
                    out["shares"] = int(value.get("SHARE", value.get("share", 0)) or 0)
        except Exception as e:
            print(f"[Metrics] Error pulling reel metrics for {video_id}: {e}")
        return out

    def sync_all_published_posts(self) -> int:
        """Updates metrics for all scheduled or published posts."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT post_id, fb_post_id, media_type FROM posts WHERE fb_post_id IS NOT NULL "
                "AND fb_post_id NOT LIKE 'simulated%' "
                "AND (scheduled_publish_time IS NULL OR scheduled_publish_time < strftime('%s','now'))"
            )
            posts = cursor.fetchall()

        synced = 0
        for p in posts:
            if p["media_type"] == "reel":
                m = self.fetch_reel_metrics(p["fb_post_id"])
            else:
                m = self.fetch_post_metrics(p["fb_post_id"])
            score = self.loop.calculate_post_score(m["reactions"], m["comments"], m["shares"], m["reach"])
            
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                INSERT OR REPLACE INTO metrics (post_id, reach, reactions, comments, shares, score, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """, (p["post_id"], m["reach"], m["reactions"], m["comments"], m["shares"], score))
                conn.commit()
            synced += 1

        print(f"[Metrics] Synced engagement metrics for {synced} posts.")
        return synced
