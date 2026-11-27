#!/usr/bin/env python3
"""Collect public Instagram reels on the PC and update the Pages seed atomically."""

import json
from collections import Counter, defaultdict
from pathlib import Path

import instagram_reels
import server
from collect import PAGES_BASE

SEED_FILE = Path(server.BASE_DIR, "seed", "reels.json")


def published_reels():
    try:
        _, body = server.http_get(PAGES_BASE + "data/reels.json", timeout=15)
        return json.loads(body)
    except (OSError, ValueError):
        return {}


def write_seed(reels, accounts, fetched, published=None):
    if not reels:
        print("새로 수집한 영상이 없어 기존 시드를 유지합니다.")
        return 1
    try:
        previous_seed = json.loads(SEED_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous_seed = {}
    if published is None:
        published = published_reels()
    previous_counts = Counter(r["account"] for r in published.get("reels", []))
    limits = {
        account: min(instagram_reels.REELS_PER_ACCOUNT, previous_counts.get(account)
                     or previous_seed.get("accountLimits", {}).get(account) or 3)
        for account in accounts
    }
    fresh = defaultdict(list)
    for reel in reels:
        if reel["account"] in limits:
            fresh[reel["account"]].append(reel)
    for group in fresh.values():
        group.sort(key=lambda r: r.get("takenAt") or 0, reverse=True)
    selected = [reel for account, group in fresh.items() for reel in group[:limits[account]]]
    if not selected:
        return 1
    snapshot = instagram_reels.merge_snapshots(
        {"accounts": accounts, "reels": selected, "fetchedAt": fetched, "accountLimits": limits},
        [previous_seed],
    )
    tmp = SEED_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(snapshot, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(SEED_FILE)
    print(f"새 수집 {len(fresh)}개 계정 · {len(selected)}개 릴스. 수집하지 못한 계정은 기존 자료를 유지합니다.")
    return 0


def main():
    return write_seed(*server.get_reels(True))


if __name__ == "__main__":
    raise SystemExit(main())
