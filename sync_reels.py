#!/usr/bin/env python3
"""Collect public reels and publish only seed/reels.json to the site's repository."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import server
import update_seed

SYNC = Path(server.BASE_DIR, ".reels-sync")
REPO = SYNC / "repo"
REMOTE = "https://github.com/wannabe-free/daily-trend-viewer.git"
PUSH_URL = "ssh://git@ssh.github.com:443/wannabe-free/daily-trend-viewer.git"


def git(*args, capture=False):
    ssh = Path(os.environ["SystemRoot"], "System32", "OpenSSH", "ssh.exe").as_posix()
    key = (SYNC / "deploy_ed25519").as_posix()
    hosts = (SYNC / "known_hosts").as_posix()
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": (
            f'"{ssh}" -F none -o BatchMode=yes -o IdentitiesOnly=yes '
            f'-o StrictHostKeyChecking=yes -o UserKnownHostsFile="{hosts}" -i "{key}"'
        ),
    }
    result = subprocess.run(
        ["git", "-C", str(REPO), *args],
        env=env, check=True, text=True, encoding="utf-8",
        stdout=subprocess.PIPE if capture else sys.stdout,
        stderr=sys.stderr,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=90,
    )
    return result.stdout.strip() if capture else None


def sync(use_saved_seed=False):
    if git("remote", "get-url", "origin", capture=True) != REMOTE:
        raise RuntimeError("Unexpected sync repository.")
    git("fetch", "--depth=1", "origin", "main")
    git("checkout", "--detach", "FETCH_HEAD")
    remote_accounts = json.loads((REPO / "reels_accounts.json").read_text(encoding="utf-8-sig"))
    if not use_saved_seed:
        if remote_accounts != server.load_accounts(server.ACCOUNTS_FILE, server.DEFAULT_IG_ACCOUNTS):
            raise RuntimeError("Account list differs from GitHub. Update the local configuration first.")
        if update_seed.main() != 0:
            raise RuntimeError("No reels were collected; no changes were published.")
    local_seed = json.loads(update_seed.SEED_FILE.read_text(encoding="utf-8"))
    if local_seed["accounts"] != remote_accounts:
        raise RuntimeError("The seed does not match the GitHub account list.")
    if not (SYNC / "publish-enabled").is_file():
        print("로컬 수집본 저장 완료. GitHub 쓰기 연결이 활성화되면 게시합니다.")
        return
    shutil.copyfile(update_seed.SEED_FILE, REPO / "seed" / "reels.json")
    git("add", "--", "seed/reels.json")
    staged = git("diff", "--cached", "--name-only", capture=True)
    if not staged:
        print("변경된 릴스 수집본이 없습니다.")
        return
    if staged != "seed/reels.json":
        raise RuntimeError("Unexpected staged files.")
    git("-c", "user.name=Daily Trend Viewer",
        "-c", "user.email=wannabe-free@users.noreply.github.com",
        "commit", "-m", "Refresh Instagram Reels seed")
    git("push", PUSH_URL, "HEAD:refs/heads/main")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--use-saved-seed", action="store_true", help="Publish a verified local seed.")
    args = parser.parse_args()
    SYNC.mkdir(exist_ok=True)
    with (SYNC / "sync.log").open("a", encoding="utf-8", buffering=1) as log:
        sys.stdout = log
        sys.stderr = log
        print(datetime.now().astimezone().isoformat(timespec="seconds"), "릴스 갱신 시작")
        try:
            sync(args.use_saved_seed)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            print("릴스 갱신 실패:", exc)
            return 1
        print("릴스 갱신 완료")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
