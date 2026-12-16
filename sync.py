#!/usr/bin/env python3
"""Build locally by default. Only the designated public repository's Actions job may publish."""

import argparse
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
from email.utils import parsedate_to_datetime
from pathlib import Path

from database import FAMILIES, LIMIT, build_family, corrections, csv_name, quality, sha

UPSTREAM = "sapics/ip-location-db"
API = f"https://api.github.com/repos/{UPSTREAM}/releases/tags/latest"
ROOT = Path(__file__).resolve().parent
REPO = "stormeye-labs/geoip-database"
WORLD = "world-verified.tar.gz"
COUNTRIES = "countries.tar.gz"
VERSION = "world-version.txt"
INDEX = "latest.json"
SUMS = "SHA256SUMS"
ASSETS = (INDEX, SUMS, VERSION, WORLD, COUNTRIES)
SCHEMA = 1


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def get(url, target, limit):
    # Public endpoints only. No GH_TOKEN or credential-bearing curl config.
    result = subprocess.run([
        "curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
        "--connect-timeout", "15", "--max-time", "180", "--retry", "3",
        "--max-filesize", str(limit), "-o", str(target), "-w", "%header{last-modified}", url,
    ], check=True, capture_output=True, text=True,
       env={k: v for k, v in os.environ.items() if k not in ("GH_TOKEN", "GITHUB_TOKEN")})
    if not 0 < target.stat().st_size < limit:
        raise ValueError(f"{target.name} 大小异常")
    return result.stdout.strip()


def upstream(work):
    path = work / "upstream.json"
    get(API, path, 4 << 20)
    release = json.loads(path.read_bytes())
    result = {}
    for family in FAMILIES:
        name = csv_name(family)
        asset, = [item for item in release["assets"] if item["name"] == name]
        if (asset["state"] != "uploaded" or not 0 < asset["size"] < LIMIT or
                not re.fullmatch("sha256:[0-9a-f]{64}", asset.get("digest") or "")):
            raise ValueError(f"上游 {name} 上传未完成或缺少 SHA-256")
        stamp = dt.datetime.fromisoformat(asset["updated_at"]).timestamp()
        if stamp > time.time() - 300:
            raise ValueError("上游仍可能正在切换，请等待下一次检查")
        result[str(family)] = {"sha256": asset["digest"][7:], "size": asset["size"],
                               "updated_at": asset["updated_at"]}
    return result


def fetch(work, expected, previous):
    stamps = {}
    for family in FAMILIES:
        k = str(family)
        name = csv_name(family)
        path = work / name
        modified = get(f"https://github.com/{UPSTREAM}/releases/download/latest/{name}", path, LIMIT)
        if path.stat().st_size != expected[k]["size"] or sha(path) != expected[k]["sha256"]:
            raise ValueError(f"{name} 与上游摘要不符，停止发布")
        stamp = int(parsedate_to_datetime(modified).timestamp())
        if not 0 < stamp <= time.time() or (previous and stamp < previous["last_modified"][k]):
            raise ValueError(f"{name} 上游数据时间无效或回退")
        stamps[k] = stamp
    if upstream(work) != expected:
        raise ValueError("下载期间上游版本发生变化，请重试")
    return stamps


def archive(dest, folder, names):
    # No host timestamps, usernames, paths or variable gzip headers.
    with dest.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb",
                                              mtime=0, compresslevel=6) as stream:
        with tarfile.open(fileobj=stream, mode="w|") as tar:
            for name in sorted(names):
                path = folder / name
                item = tarfile.TarInfo(name)
                item.size = path.stat().st_size
                with path.open("rb") as file:
                    tar.addfile(item, file)


def package(folder, out, meta):
    out.mkdir()
    archive(out / WORLD, folder, [csv_name(f) for f in FAMILIES])
    pins = []
    files = []
    for family, summary in meta["families"].items():
        for cc, info in summary["countries"].items():
            files.append(f"{cc.lower()}{family}.txt")
            pins.append(f"{cc}{family} {info['sha256']}\n")
    (folder / "pins.sha256").write_text("".join(pins))
    archive(out / COUNTRIES, folder, files + ["pins.sha256"])
    (out / VERSION).write_text("".join(f"{meta['last_modified'][str(f)]}\n" for f in FAMILIES))
    meta["files"] = {p.name: {"sha256": sha(p), "bytes": p.stat().st_size}
                     for p in sorted(out.iterdir())}
    (out / INDEX).write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n")
    (out / SUMS).write_text("".join(f"{sha(p)}  {p.name}\n" for p in sorted(out.iterdir())
                                    if p.name != SUMS))
    verify(out)


def verify(folder):
    meta = json.loads((folder / INDEX).read_bytes())
    names = [WORLD, COUNTRIES, VERSION, INDEX]
    calculated = "".join(f"{sha(folder / n)}  {n}\n" for n in sorted(names))
    if calculated != (folder / SUMS).read_text():
        raise ValueError("发行包校验失败")
    for name in names[:-1]:
        if meta["files"][name]["sha256"] != sha(folder / name):
            raise ValueError(f"{name} 清单不一致")
    if (folder / VERSION).read_text().split() != [str(meta["last_modified"][k]) for k in ("4", "6")]:
        raise ValueError("版本文件不一致")
    world, countries, pins = {}, {}, []
    for family in FAMILIES:
        entry = meta["families"][str(family)]
        world[csv_name(family)] = entry["sha256"]
        for cc, info in sorted(entry["countries"].items()):
            countries[f"{cc.lower()}{family}.txt"] = info["sha256"]
            pins.append(f"{cc}{family} {info['sha256']}\n")
    countries["pins.sha256"] = hashlib.sha256("".join(pins).encode()).hexdigest()
    for name, expected in ((WORLD, world), (COUNTRIES, countries)):
        with tarfile.open(folder / name, "r:gz") as tar:
            for member in tar:
                if member.name not in expected or not member.isfile() or not 0 < member.size < LIMIT:
                    raise ValueError(f"{name} 成员异常")
                with tar.extractfile(member) as file:
                    if hashlib.file_digest(file, "sha256").hexdigest() != expected.pop(member.name):
                        raise ValueError(f"{name} 内部摘要异常")
        if expected:
            raise ValueError(f"{name} 缺少文件")
    print("压缩包、内部文件及 SHA-256 全部通过")


def gh(*args):
    return subprocess.check_output(["gh", *args], text=True, env={**os.environ, "GH_REPO": REPO}).strip()


def latest(work):
    releases = json.loads(gh("release", "list", "--exclude-drafts", "--exclude-pre-releases",
                             "--limit", "1", "--json", "tagName"))
    if not releases:
        return None
    # Read the actual Latest release. Network or permission errors must not reset the baseline.
    gh("release", "download", "--pattern", INDEX, "--dir", str(work))
    meta = json.loads((work / INDEX).read_bytes())
    if meta["schema"] != SCHEMA or meta["source"] != UPSTREAM:
        raise ValueError("旧版本数据格式不兼容")
    return meta


def unchanged(current, rules_hash, previous):
    if not previous:
        return False
    for k, item in current.items():
        if item["updated_at"] < previous["upstream"][k]["updated_at"]:
            raise ValueError(f"IPv{k} 上游版本回退")
    return (rules_hash == previous["overrides_sha256"] and
            all(item["sha256"] == previous["upstream"][k]["sha256"] for k, item in current.items()))


def build(work, previous, rebuild, *, repair=False):
    rules = corrections(ROOT / "overrides")
    rules_hash = digest(rules)
    current = upstream(work)
    if unchanged(current, rules_hash, previous) and not (rebuild or repair):
        print("上游双栈摘要及地域修正均未改变，跳过 CSV 下载")
        return None
    stamps = fetch(work, current, previous)
    data = work / "data"
    data.mkdir()
    families = {}
    for family in FAMILIES:
        k = str(family)
        stats = build_family(work, data, family, rules[family])
        quality(family, stats, previous["families"][k] if previous else None)
        families[k] = stats
        print(f"IPv{k} {stats['rows']} 行，{len(stats['countries'])} 个地区，"
              f"CN {stats['countries']['CN']['cidrs']} 条 CIDR")
    # Version identifies the effective dataset, not just the upstream clock.
    content = digest([SCHEMA, families, rules_hash])
    if previous and not repair and content == previous["content_sha256"]:
        print("重建结果与上次一致，跳过发布")
        return None
    now = dt.datetime.now(dt.timezone.utc)
    version = f"db-{now:%Y%m%d-%H%M%S}-{content[:10]}"
    meta = {"schema": SCHEMA, "version": version, "source": UPSTREAM, "license": "PDDL-1.0",
            "generated_at": now.isoformat(timespec="seconds"), "upstream": current,
            "last_modified": stamps, "overrides_sha256": rules_hash,
            "content_sha256": content, "families": families}
    package(data, work / "release", meta)
    return meta


def check_repo():
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_REPOSITORY") != REPO or
            os.getenv("GITHUB_REF") != "refs/heads/main"):
        raise ValueError("仅允许在目标仓库 main 分支的 Actions 环境中发布")
    if gh("api", f"repos/{REPO}", "--jq", ".visibility") != "public":
        raise ValueError("仓库必须是 public，已停止发布")
    if gh("api", f"repos/{REPO}/commits/main", "--jq", ".sha") != os.environ["GITHUB_SHA"]:
        raise ValueError("main 已变化，停止发布过期构建")


def publish(out, meta):
    check_repo()
    tag = meta["version"]
    notes = ["来源 [sapics/user-country](https://github.com/sapics/ip-location-db) · PDDL-1.0",
             "", "全球查询 CSV 与分地区 CIDR 已应用同一批地域修正。", ""]
    for k, info in meta["families"].items():
        notes.append(f"- IPv{k} 共 {info['rows']} 行，{len(info['countries'])} 个地区，"
                     f"CN 共 {info['countries']['CN']['cidrs']} 条 CIDR")
    files = [out / n for n in ASSETS]
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError("发布附件缺失或含符号链接")
    # Compare all five uploaded digests while the release is still a draft.
    url = gh("release", "create", tag, "--target", os.environ["GITHUB_SHA"],
             "--draft", "--title", tag, "--notes", "\n".join(notes), *(str(p) for p in files))
    print("已上传草稿", url)
    draft = json.loads(gh("release", "view", tag, "--json", "databaseId,isDraft,tagName"))
    if not draft["isDraft"] or draft["tagName"] != tag:
        raise ValueError("发布草稿状态异常")
    release = f"repos/{REPO}/releases/{int(draft['databaseId'])}"
    assets = json.loads(gh("api", release))["assets"]
    if (len(assets) != len(files) or
            {a["name"]: a["digest"] for a in assets if a["state"] == "uploaded"} !=
            {p.name: "sha256:" + sha(p) for p in files}):
        raise ValueError("GitHub 附件校验失败，保留草稿")
    check_repo()
    print(gh("api", "--method", "PATCH", release, "-F", "draft=false",
             "-f", "make_latest=true", "--jq", ".html_url"))


def pull_release(base):
    mode = os.environ.get("UPDATE_SOURCE", "auto")
    root = os.environ.get("R2_BASE_URL", "https://pub-3e492f5562f740319ec376b52556534c.r2.dev").rstrip("/")
    if mode not in ("r2", "auto", "github") or not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?(?:/[a-zA-Z0-9._~-]+)*", root):
        raise ValueError("无效的更新源")
    mirror = root + "/geoip-database/"
    github = f"https://github.com/{REPO}/releases/"

    def download(route, backup, path):
        if mode != "github":
            try:
                get(mirror + route, path, LIMIT)
                return
            except subprocess.CalledProcessError:
                if mode == "r2":
                    raise
        get(github + backup, path, LIMIT)

    with tempfile.TemporaryDirectory(dir=base) as temp:
        work = Path(temp)
        download("latest/" + INDEX, "latest/download/" + INDEX, work / INDEX)
        meta = json.loads((work / INDEX).read_bytes())
        tag = meta["version"]
        if not re.fullmatch(r"db-[0-9]{8}-[0-9]{6}-[a-f0-9]{10}", tag):
            raise ValueError("数据库版本格式无效")
        out = base / tag
        if out.is_symlink():
            raise ValueError("版本目录不可为符号链接")
        if out.exists():
            verify(out)
            if sha(out / INDEX) != sha(work / INDEX):
                raise ValueError("同一版本清单不一致")
        else:
            for name in ASSETS:
                if name != INDEX:
                    download(f"releases/{tag}/{name}", f"download/{tag}/{name}", work / name)
            verify(work)
            # Keep the staging directory alive until the atomic rename.
            work.rename(out)
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            pointer = Path(tmp) / "latest"
            pointer.symlink_to(tag, target_is_directory=True)
            pointer.replace(base / "latest")
        print(out)


def main():
    parser = argparse.ArgumentParser(description="同步全球地域数据库")
    parser.add_argument("--verify", type=Path, help="仅离线校验指定版本目录")
    parser.add_argument("--publish", action="store_true", help="仅供指定公开仓库 GitHub Actions 使用")
    parser.add_argument("--rebuild", action="store_true", help="重新下载校验，内容相同仍不重复发布")
    parser.add_argument("--from-r2", action="store_true", help="下载并校验已发布数据库，默认 R2 优先")
    args = parser.parse_args()
    if args.from_r2:
        if args.publish or args.verify or args.rebuild:
            parser.error("--from-r2 不与构建、发布或校验选项混用")
        base = ROOT / "dist"
        base.mkdir(exist_ok=True)
        pull_release(base)
        return
    if args.verify:
        verify(args.verify)
        return
    if args.publish:
        check_repo()
    base = ROOT / "dist"
    base.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as temp:
        work = Path(temp)
        repair = False
        if args.publish:
            previous = latest(work)
        else:
            # The local pointer moves only after a complete verified build.
            path = base / "latest" / INDEX
            previous = json.loads(path.read_bytes()) if path.exists() else None
            if previous:
                try:
                    verify(path.parent)
                except (OSError, ValueError, EOFError, tarfile.TarError):
                    print("本地附件不完整，尝试修复")
                    repair = True
        meta = build(work, previous, args.rebuild, repair=repair)
        if not meta:
            return
        tag = meta["version"]
        out = base / tag
        (work / "release").rename(out)
        if args.publish:
            publish(out, meta)
            if output := os.environ.get("GITHUB_OUTPUT"):
                with open(output, "a", encoding="utf-8") as stream:
                    print(f"tag={tag}", file=stream)
        else:
            pointer = work / "latest"
            pointer.symlink_to(tag, target_is_directory=True)
            pointer.replace(base / "latest")
            print(out.relative_to(ROOT))


if __name__ == "__main__":
    main()
