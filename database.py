"""Build consistent global CSV and CIDR files from ordered IPv4/IPv6 ranges."""

import hashlib
import ipaddress
import re
import socket
from bisect import bisect_right
from collections import Counter
from contextlib import ExitStack

FAMILIES = (4, 6)
LIMIT = 96 << 20
# ISO 3166-1 plus AC, AN, TA and XK used by user-country.
CODES = set("""
AC AD AE AF AG AI AL AM AN AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ
BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ
EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY
HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA
LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY
MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS
RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TA TC TD TF TG TH TJ TK TL
TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS XK YE YT ZA ZM ZW
""".split())
# Reject reserved ranges in both source data and corrections.
RESERVED = {4: [], 6: []}
for block in """
0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12
192.0.2.0/24 192.168.0.0/16 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24
224.0.0.0/3 ::/96 ::ffff:0:0/96 2001:db8::/32 fc00::/7 fe80::/10 ff00::/8
""".split():
    net = ipaddress.ip_network(block)
    RESERVED[net.version].append((int(net.network_address), int(net.broadcast_address)))


def csv_name(family):
    return f"user-country-ipv{family}.csv"


def sha(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def public(family, lo, hi):
    ranges = RESERVED[family]
    i = bisect_right(ranges, (hi, 1 << 128))
    return i == 0 or ranges[i - 1][1] < lo


def corrections(folder):
    """Disjoint signed assignments, independent of filename or line order."""
    result = {4: [], 6: []}
    for path in sorted(folder.iterdir()):
        cc = path.stem
        if path.name.startswith("."):
            continue
        if cc not in CODES or path.suffix != ".txt" or path.is_symlink() or not path.is_file():
            raise ValueError(f"无效地域修正文件 {path.name}")
        for line_no, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            text = line.partition("#")[0].strip()
            if not text:
                continue
            negative = text.startswith("-")
            raw = text[1:].strip() if text.startswith(("-", "+")) else text
            try:
                if not re.fullmatch(r"[0-9a-fA-F:.]+/[0-9]+", raw):
                    raise ValueError
                network = ipaddress.ip_network(raw, strict=True)
            except ValueError:
                raise ValueError(f"{path.name}:{line_no} 请使用规范 CIDR") from None
            lo, hi = int(network.network_address), int(network.broadcast_address)
            if not public(network.version, lo, hi):
                raise ValueError(f"{path.name}:{line_no} 涉及保留地址")
            result[network.version].append((lo, hi, cc, negative))
    for family, rules in result.items():
        rules[:] = sorted(set(rules))
        for left, right in zip(rules, rules[1:]):
            if left[1] >= right[0]:
                raise ValueError(f"IPv{family} 地域修正重叠 {left[2]} / {right[2]}")
    return result


def rows(path, family):
    if not 0 < path.stat().st_size < LIMIT:
        raise ValueError(f"{path.name} 数据大小异常")
    af = socket.AF_INET if family == 4 else socket.AF_INET6
    end = -1
    with path.open("rb") as source:
        for i, line in enumerate(iter(lambda: source.readline(257), b""), 1):
            try:
                if i > 3_000_000 or len(line) > 256:
                    raise ValueError
                first, last, cc = line.decode("ascii").rstrip("\r\n").split(",")
                lo = int.from_bytes(socket.inet_pton(af, first), "big")
                hi = int.from_bytes(socket.inet_pton(af, last), "big")
                if cc not in CODES or not end < lo <= hi or not public(family, lo, hi):
                    raise ValueError
            except (ValueError, OSError):
                raise ValueError(f"{path.name}:{i} 地域、地址族、保留地址或区间顺序错误") from None
            yield lo, hi, cc
            end = hi


def overlay(source, rules):
    """Sweep disjoint intervals. Positive assignments also fill unallocated gaps."""
    cursor = 0
    i = 0
    for lo, hi, cc in source:
        while i < len(rules) and rules[i][0] <= hi:
            start, stop, region, remove = rules[i]
            if start > lo:
                yield lo, start - 1, cc
            if not remove:
                yield max(start, cursor), min(stop, hi), region
            elif region != cc and stop >= lo:
                yield max(start, lo), min(stop, hi), cc
            lo = max(lo, stop + 1)
            if stop > hi:
                break
            i += 1
        if lo <= hi:
            yield lo, hi, cc
        cursor = hi + 1
    for start, stop, region, remove in rules[i:]:
        if not remove:
            yield max(start, cursor), stop, region


def merged(source):
    previous = None
    for lo, hi, cc in source:
        if previous:
            a, b, old = previous
            if lo <= b:
                raise ValueError("修正后区间重叠")
            if lo == b + 1 and old == cc:
                lo = a
            else:
                yield previous
        previous = (lo, hi, cc)
    if previous:
        yield previous


def prefixes(lo, hi, bits):
    # Largest aligned power of two fitting the remaining inclusive interval.
    while lo <= hi:
        size = min((lo & -lo) or (1 << bits), 1 << ((hi - lo + 1).bit_length() - 1))
        yield lo, bits + 1 - size.bit_length()
        lo += size


def build_family(source, output, family, rules):
    af, width = (socket.AF_INET, 4) if family == 4 else (socket.AF_INET6, 16)

    def fmt(number):
        return socket.inet_ntop(af, number.to_bytes(width, "big"))

    counts, coverage = Counter(), Counter()
    files = {}
    n = 0
    name = csv_name(family)
    with ExitStack() as stack:
        world = stack.enter_context((output / name).open("w", encoding="ascii", newline="\n"))
        intervals = rows(source / name, family)
        for lo, hi, cc in merged(overlay(intervals, rules)):
            if cc not in files:
                file = output / f"{cc.lower()}{family}.txt"
                files[cc] = stack.enter_context(file.open("w", encoding="ascii", newline="\n"))
            n += 1
            world.write(f"{fmt(lo)},{fmt(hi)},{cc}\n")
            coverage[cc] += hi - lo + 1
            for address, length in prefixes(lo, hi, width * 8):
                files[cc].write(f"{fmt(address)}/{length}\n")
                counts[cc] += 1
    if not 100_000 <= n <= 3_000_000 or len(files) < 200 or (output / name).stat().st_size >= LIMIT:
        raise ValueError(f"IPv{family} 全球数据规模异常 {n} 行，{len(files)} 个地区")
    stats = {}
    for cc in sorted(files):
        file = output / f"{cc.lower()}{family}.txt"
        if counts[cc] > 200_000 or file.stat().st_size >= 8 << 20:
            raise ValueError(f"{file.name} 超出单文件限制")
        stats[cc] = {"cidrs": counts[cc], "addresses": str(coverage[cc]), "sha256": sha(file)}
    return {"rows": n, "sha256": sha(output / name), "countries": stats}


def quality(family, current, previous):
    countries = current["countries"]
    for region in ("CN", "HK", "MO", "TW", "SG", "US"):
        if region not in countries:
            raise ValueError(f"IPv{family} 缺少关键地区 {region}")
    if not previous:
        return
    if abs(current["rows"] - previous["rows"]) * 5 > previous["rows"]:
        raise ValueError(f"IPv{family} 全球行数变化超过 20%")
    for code, before in previous["countries"].items():
        if code not in countries and before["cidrs"] >= 100:
            raise ValueError(f"IPv{family} 地区 {code} 缺失")
        if code in ("CN", "HK", "MO", "TW", "SG", "US"):
            for field in ("addresses", "cidrs"):
                old, new = int(before[field]), int(countries[code][field])
                if abs(new - old) * 4 > old:
                    raise ValueError(f"IPv{family} {code} {field} 变化超过 25%")
