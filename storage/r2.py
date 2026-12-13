"""
Cloudflare R2 storage for reel videos (S3-compatible, used through boto3).

Videos are too big for git, so the database keeps only the object key (posts.media_key).
The bucket has a 7-day lifecycle rule, so old rejected or already-scheduled reels delete themselves.

FREE-TIER GUARD: this module must never let the system go past R2's free tier
(10 GB storage, 1M Class A and 10M Class B operations a month). Every call that costs an
operation is counted in the database (table r2_usage, per UTC month) and refused, with R2LimitError,
once it would pass the budgets in config.yaml -> r2, which sit far below the free tier.
Lifecycle deletions are free and are not counted.

Env: R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY, R2_BUCKET.
"""

import os
from datetime import datetime, timezone
from typing import Optional

from utils.config import CONFIG
from db.database import get_connection

LIMITS = CONFIG.get("r2", {})
MAX_STORAGE_BYTES = float(LIMITS.get("max_storage_gb", 5)) * 1024 ** 3
MAX_CLASS_A = int(LIMITS.get("max_class_a_per_month", 100_000))
MAX_CLASS_B = int(LIMITS.get("max_class_b_per_month", 1_000_000))
MAX_VIDEO_BYTES = float(LIMITS.get("max_video_mb", 45)) * 1024 ** 2
# A temporary link may be fetched several times (Telegram, Facebook, range requests); count it generously.
CLASS_B_PER_LINK = int(LIMITS.get("class_b_per_link", 10))


class R2LimitError(RuntimeError):
    """Raised instead of making an R2 call that could pass the free-tier budget."""


def is_configured() -> bool:
    return all(os.getenv(k) for k in ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"))


# ---------------------------------------------------------------- usage ledger

def _month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _usage(conn) -> tuple:
    conn.execute("CREATE TABLE IF NOT EXISTS r2_usage (month TEXT PRIMARY KEY, "
                 "class_a INTEGER DEFAULT 0, class_b INTEGER DEFAULT 0)")
    row = conn.execute("SELECT class_a, class_b FROM r2_usage WHERE month = ?", (_month(),)).fetchone()
    return (row["class_a"], row["class_b"]) if row else (0, 0)


def usage() -> dict:
    with get_connection() as conn:
        a, b = _usage(conn)
    return {"month": _month(), "class_a": a, "class_a_budget": MAX_CLASS_A,
            "class_b": b, "class_b_budget": MAX_CLASS_B}


def _spend(class_a: int = 0, class_b: int = 0) -> None:
    """Reserves operations before they happen; refuses if the month's budget would be passed."""
    with get_connection() as conn:
        a, b = _usage(conn)
        if a + class_a > MAX_CLASS_A:
            raise R2LimitError(f"R2 Class A budget reached for {_month()} ({a}/{MAX_CLASS_A}).")
        if b + class_b > MAX_CLASS_B:
            raise R2LimitError(f"R2 Class B budget reached for {_month()} ({b}/{MAX_CLASS_B}).")
        conn.execute("INSERT INTO r2_usage (month, class_a, class_b) VALUES (?, ?, ?) "
                     "ON CONFLICT(month) DO UPDATE SET class_a = class_a + ?, class_b = class_b + ?",
                     (_month(), class_a, class_b, class_a, class_b))
        conn.commit()


# ---------------------------------------------------------------- R2 calls

def _client():
    import boto3
    from botocore.config import Config
    return boto3.client(
        "s3",
        endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        # No automatic retries: each retry would be another billed operation outside the ledger.
        config=Config(signature_version="s3v4", retries={"max_attempts": 1, "mode": "standard"}),
    )


def bucket_size_bytes() -> int:
    """Total size of everything in the bucket (one Class A operation per 1000 objects)."""
    client, total, token = _client(), 0, None
    while True:
        _spend(class_a=1)
        kw = {"Bucket": os.environ["R2_BUCKET"]}
        if token:
            kw["ContinuationToken"] = token
        page = client.list_objects_v2(**kw)
        total += sum(o["Size"] for o in page.get("Contents", []))
        if not page.get("IsTruncated"):
            return total
        token = page.get("NextContinuationToken")


def upload(local_path: str, key: str) -> str:
    size = os.path.getsize(local_path)
    if size > MAX_VIDEO_BYTES:
        raise R2LimitError(f"{key} is {size / 1e6:.1f} MB; the limit is {MAX_VIDEO_BYTES / 1e6:.0f} MB.")
    used = bucket_size_bytes()
    if used + size > MAX_STORAGE_BYTES:
        raise R2LimitError(f"R2 storage would reach {(used + size) / 1024 ** 3:.2f} GB; "
                           f"the cap is {MAX_STORAGE_BYTES / 1024 ** 3:.1f} GB.")
    _spend(class_a=1)
    # One plain PUT (multipart would cost several Class A operations).
    with open(local_path, "rb") as f:
        _client().put_object(Bucket=os.environ["R2_BUCKET"], Key=key, Body=f, ContentType="video/mp4")
    print(f"[R2] Uploaded {key} ({size / 1e6:.1f} MB; bucket now {(used + size) / 1e6:.0f} MB)")
    return key


def presigned_url(key: str, expires_in: int = 3600) -> str:
    """Temporary download link. Making it is free; the downloads it allows are counted up front."""
    _spend(class_b=CLASS_B_PER_LINK)
    return _client().generate_presigned_url(
        "get_object", Params={"Bucket": os.environ["R2_BUCKET"], "Key": key}, ExpiresIn=expires_in)


def download(key: str, local_path: str) -> Optional[str]:
    try:
        _spend(class_b=1)
        os.makedirs(os.path.dirname(os.path.abspath(local_path)), exist_ok=True)
        # One GET (download_file would split big files into several billed range requests).
        body = _client().get_object(Bucket=os.environ["R2_BUCKET"], Key=key)["Body"]
        with open(local_path, "wb") as f:
            for chunk in iter(lambda: body.read(1 << 20), b""):
                f.write(chunk)
        return local_path
    except Exception as e:
        print(f"[R2] Could not download {key}: {e}")
        return None
