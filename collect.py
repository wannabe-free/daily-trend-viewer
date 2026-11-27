#!/usr/bin/env python3
"""GitHub Pages용 정적 스냅샷 빌더.
server.py의 수집 함수를 재사용해 모든 탭 데이터를 JSON으로 저장하고,
핫링크가 막힌 썸네일(인스타/틱톡/트위터 CDN)은 내려받아 로컬 파일로 바꿉니다.
GitHub Actions가 매일 오전 7시(한국 시간)에 수집을 시작해 GitHub Pages로 배포합니다.
사용: python3 collect.py [출력폴더=_site]
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import server
import instagram_reels

OUT = sys.argv[1] if len(sys.argv) > 1 else "_site"
PERIODS = ("day", "week", "month")
IMG_LIMIT = 400  # 스냅샷당 내려받는 썸네일 최대 개수
REEL_MEDIA_LIMIT = 920 * 1024 * 1024  # Pages 1 GB 한도 안에서 썸네일·JSON 용량을 남깁니다.
REEL_MEDIA_TARGET = 850 * 1024 * 1024  # 압축이 필요한 배포는 다음 수집분을 위한 여유를 확보합니다.
# 수집이 실패(0개)한 소스는 이전 배포 스냅샷을 재사용합니다
PAGES_BASE = os.environ.get("PAGES_BASE", "https://wannabe-free.github.io/daily-trend-viewer/")

# static_shim.js의 SLUG와 반드시 일치해야 합니다 (파일명에 쓸 영문 슬러그)
CATEGORY_SLUGS = {
    "전체": "all", "AI 활용": "ai-practical", "AI 툴": "ai-tools", "자기계발": "self-development",
    "콘텐츠 제작": "content", "재테크": "finance", "부업": "side-hustle", "경매": "auction",
}


def write_json(name, obj):
    with open(os.path.join(OUT, "data", name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def collect_videos():
    def one(args):
        cat, period, shorts = args
        vids, fetched = server.get_videos(cat, period, shorts, force=False)
        return args, vids[:60], fetched

    jobs = [(c, p, s) for c in CATEGORY_SLUGS for p in PERIODS for s in (False, True)]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for (cat, period, shorts), vids, fetched in pool.map(one, jobs):
            name = "videos_%s_%s_%s.json" % (CATEGORY_SLUGS[cat], period, "1" if shorts else "0")
            write_json(name, {"videos": vids, "fetchedAt": fetched})
    print("유튜브/쇼츠: %d개 조합 저장" % len(jobs))


def download_images(items, field):
    """items[*][field]의 CDN 이미지를 내려받고 값을 로컬 경로(img/...)로 바꿉니다."""
    urls = []
    for it in items:
        u = it.get(field) or ""
        if u.startswith("https://") and urlparse(u).netloc.lower().endswith(server.IMG_PROXY_ALLOW):
            urls.append(u)
    urls = list(dict.fromkeys(urls))[:IMG_LIMIT]

    def fetch(u):
        try:
            ctype, body = server.http_get(u, timeout=12)
        except Exception:
            return u, None
        ext = ".png" if "png" in ctype else ".webp" if "webp" in ctype else ".jpg"
        name = hashlib.sha1(u.encode()).hexdigest()[:16] + ext
        with open(os.path.join(OUT, "img", name), "wb") as f:
            f.write(body)
        return u, "img/" + name

    with ThreadPoolExecutor(max_workers=4) as pool:
        mapping = {u: local for u, local in pool.map(fetch, urls) if local}
    for it in items:
        u = it.get(field) or ""
        if u in mapping:
            it[field] = mapping[u]
    return len(mapping)


def fit_reel_media_budget(paths):
    sizes = sorted(((os.path.getsize(path), path) for path in paths), reverse=True)
    total = sum(size for size, _ in sizes)
    if total <= REEL_MEDIA_LIMIT:
        return total
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("릴스 용량을 줄이려면 FFmpeg가 필요합니다.")

    print("릴스 MP4 용량 조정: %.1f MiB" % (total / 1024**2), flush=True)
    optimized = 0
    for size, path in sizes:
        if total <= REEL_MEDIA_TARGET:
            break
        temp = path + ".compact.mp4"
        try:
            subprocess.run([
                ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-xerror", "-threads", "2", "-filter_threads", "1",
                "-protocol_whitelist", "file", "-f", "mov", "-i", path,
                "-map", "0:v:0", "-map", "0:a:0?",
                "-vf", "scale=w='min(540,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-threads", "2",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", temp,
            ], check=True, capture_output=True, timeout=90)
            new_size = os.path.getsize(temp)
            if 0 < new_size < size:
                os.replace(temp, path)
                total -= size - new_size
                optimized += 1
        except (OSError, subprocess.SubprocessError):
            print("릴스 원본 유지: " + os.path.basename(path), flush=True)
        finally:
            if os.path.exists(temp):
                os.remove(temp)
    print("릴스 MP4 압축: %d개" % optimized, flush=True)
    if total > REEL_MEDIA_LIMIT:
        raise RuntimeError("릴스 용량이 Pages 배포 한도를 초과합니다.")
    return total


def download_reel_media(reels):
    """Persist real MP4s in the Pages artifact so signed CDN URLs can expire safely."""
    media_dir = os.path.join(OUT, "media")
    os.makedirs(media_dir, exist_ok=True)

    def fetch(reel):
        original = reel.get("videoUrl") or ""
        if re.fullmatch(r"media/[a-f0-9]{16}\.mp4", original):
            url, name = PAGES_BASE + original, original.split("/")[1]
        elif instagram_reels.is_instagram_media(original):
            url = original
            name = hashlib.sha1((reel["account"] + "/" + reel["id"]).encode()).hexdigest()[:16] + ".mp4"
        else:
            return False
        dest = os.path.join(media_dir, name)
        temp = dest + ".part"
        try:
            request = urllib.request.Request(url, headers={"User-Agent": server.UA})
            with urllib.request.urlopen(request, timeout=45) as response, open(temp, "wb") as output:
                if int(response.headers.get("Content-Length", "0")) > 64 * 1024 * 1024:
                    raise ValueError("reel exceeds media size limit")
                first = True
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    if first and b"ftyp" not in chunk[:32]:
                        raise ValueError("not an MP4 response")
                    first = False
                    total += len(chunk)
                    if total > 64 * 1024 * 1024:
                        raise ValueError("reel exceeds media size limit")
                    output.write(chunk)
                if first:
                    raise ValueError("empty MP4 response")
            os.replace(temp, dest)
            reel["videoUrl"] = "media/" + name
            return dest
        except (OSError, ValueError):
            reel["videoUrl"] = ""
            if os.path.exists(temp):
                os.remove(temp)
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        saved = {path for path in pool.map(fetch, reels) if path}
    size = fit_reel_media_budget(saved)
    print("릴스 MP4 저장: %d개, %.1f MiB" % (len(saved), size / 1024**2), flush=True)
    return len(saved)


def carry_forward(name, items_key, current):
    """수집 결과가 비었으면 이전 배포 스냅샷과 커밋된 시드(seed/) 중 최신 것을 재사용합니다.
    (집 PC에서만 접근 가능한 소스(imginn 등)를 GitHub 서버가 못 가져올 때의 폴백)"""
    if current.get(items_key) and (name != "reels.json" or
            set(current["accounts"]) <= {r["account"] for r in current[items_key]}):
        return current
    prev = None
    try:
        _, body = server.http_get(PAGES_BASE + "data/" + name, timeout=15)
        prev = json.loads(body.decode("utf-8"))
    except Exception:
        pass
    seed = None
    try:
        with open(os.path.join(server.BASE_DIR, "seed", name), encoding="utf-8") as f:
            seed = json.load(f)
    except (OSError, json.JSONDecodeError):
        pass
    best, label = None, ""
    if name == "reels.json":
        best = instagram_reels.merge_snapshots(current, [prev, seed])
        # 이미 배포된 릴스는 통계만 갱신하고 저장된 영상·이미지를 재사용합니다.
        published = {(r["account"], r["id"]): r for r in (prev or {}).get("reels", [])}
        for reel in best["reels"]:
            saved = published.get((reel["account"], reel["id"]))
            if saved and re.fullmatch(r"media/[a-f0-9]{16}\.mp4", saved.get("videoUrl", "")):
                reel["videoUrl"] = saved["videoUrl"]
                if saved.get("thumbnail", "").startswith("img/"):
                    reel["thumbnail"] = saved["thumbnail"]
        print("릴스: GitHub 실시간 %d개, 스냅샷 포함 %d개" %
              (len(current["reels"]), len(best["reels"])), flush=True)
        label = "계정별 저장 수집분"
    for cand, lab in ((prev, "이전 스냅샷"), (seed, "시드")):
        if name == "reels.json":
            break
        if cand and cand.get(items_key) and \
                (best is None or cand.get("fetchedAt", 0) > best.get("fetchedAt", 0)):
            best, label = cand, lab
    if not best:
        return current
    for it in best[items_key]:
        for fld in ("thumbnail", "media"):
            v = it.get(fld) or ""
            if not v.startswith("img/"):
                continue
            fname = v.split("/", 1)[1]
            dst = os.path.join(OUT, "img", fname)
            if os.path.exists(dst):
                continue
            seedfile = os.path.join(server.BASE_DIR, "seed", "img", fname)
            try:
                if os.path.exists(seedfile):
                    shutil.copy(seedfile, dst)
                else:
                    _, img = server.http_get(PAGES_BASE + v, timeout=15)
                    with open(dst, "wb") as fh:
                        fh.write(img)
            except Exception:
                it[fld] = ""
    print("  → %s: 이번 수집 실패, %s %d개 재사용" % (name, label, len(best[items_key])))
    return best


def build_site():
    base = server.BASE_DIR
    with open(os.path.join(base, "index.html"), encoding="utf-8") as f:
        html = f.read()
    # 메인 스크립트 앞에 정적 모드 심(shim)을 끼워 /api/* 호출을 JSON 파일로 돌립니다
    html = html.replace("<script>", '<script src="static_shim.js"></script>\n<script>', 1)
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    shutil.copy(os.path.join(base, "static_shim.js"), os.path.join(OUT, "static_shim.js"))
    open(os.path.join(OUT, ".nojekyll"), "w").close()


def main():
    assert set(CATEGORY_SLUGS) == {"전체", *server.CATEGORIES}, \
        "server.py 카테고리가 바뀌었습니다. CATEGORY_SLUGS를 갱신하세요."
    t0 = time.time()
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    os.makedirs(os.path.join(OUT, "img"), exist_ok=True)

    write_json("categories.json", server.category_config())
    collect_videos()

    reels, accounts, fetched = server.get_reels(False)
    data = carry_forward("reels.json", "reels",
                         {"reels": reels, "accounts": accounts, "fetchedAt": fetched, "source": "live"})
    expected = {r["account"] for r in data["reels"]}
    n = download_images(data["reels"], "thumbnail")
    download_reel_media(data["reels"])
    data["reels"] = [r for r in data["reels"] if re.fullmatch(r"media/[a-f0-9]{16}\.mp4", r.get("videoUrl", ""))
                     and r.get("thumbnail", "").startswith("img/")]
    available = {r["account"] for r in data["reels"]}
    failed = expected - available
    if failed or (accounts and not available):
        raise RuntimeError("릴스 영상·썸네일 검증 실패: " + ", ".join(sorted(failed or set(accounts))))
    data["missingAccounts"] = [account for account in accounts if account not in available]
    write_json("reels.json", data)
    print("릴스: %d개 (썸네일 %d개)" % (len(data["reels"]), n))

    posts, accounts, fetched = server.get_x_posts(False)
    n = download_images(posts, "media")
    data = carry_forward("x.json", "posts",
                         {"posts": posts, "accounts": accounts, "fetchedAt": fetched})
    write_json("x.json", data)
    print("X: %d개 (이미지 %d개)" % (len(data["posts"]), n))

    posts, accounts, fetched = server.get_threads_posts(False)
    n = download_images(posts, "media")
    data = carry_forward("threads.json", "posts",
                         {"posts": posts, "accounts": accounts, "fetchedAt": fetched})
    write_json("threads.json", data)
    print("스레드: %d개 (이미지 %d개)" % (len(data["posts"]), n))

    posts, accounts, fetched = server.get_tiktok(False)
    posts = posts[:100]
    n = download_images(posts, "thumbnail")
    data = carry_forward("tiktok.json", "posts",
                         {"posts": posts, "accounts": accounts, "fetchedAt": fetched})
    write_json("tiktok.json", data)
    print("틱톡: %d개 (썸네일 %d개)" % (len(data["posts"]), n))

    data, fetched = server.get_ai_data(False)
    write_json("ai.json", {**data, "fetchedAt": fetched})
    print("AI: 뉴스 %d건, 모델 %d개" % (len(data["news"]),
          len(data["models"]["latest"]) + len(data["models"]["trending"])))

    build_site()
    print("완료: %.0f초, 출력=%s" % (time.time() - t0, OUT))


if __name__ == "__main__":
    main()
