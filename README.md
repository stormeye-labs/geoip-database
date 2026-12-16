# GeoIP Database

提供全球 IP 归属查询 CSV 和按国家及地区拆分的 CIDR。两类文件由同一批 IPv4、IPv6 区间生成，共用地域修正。生成过程不需要服务器配置、访问日志或防火墙权限。

## 本地更新

在项目目录执行以下命令，可直接使用已发布的数据库，无需重新构建。

    python3 sync.py --from-r2
    python3 sync.py --verify dist/latest

默认从 [R2 最新清单](https://pub-3e492f5562f740319ec376b52556534c.r2.dev/geoip-database/latest/latest.json) 得到版本，按 releases/<版本>/ 下载。校验两个压缩包、内部成员及 SHA-256 后才切换 dist/latest。相同版本复用已校验的目录。失败时保留原软链接。离线机器可复制完整版本目录，用 --verify 校验。

UPDATE_SOURCE=auto 在下载失败时重试 GitHub Release。设为 r2 或 github 可固定来源，R2_BASE_URL 可指定 HTTPS 根地址。SHA-256 用于检测损坏，不能替代签名。下面的源数据构建与定时发布仍从原始上游获取数据。

## 本地使用

需要 Linux 或 macOS、Python 3.11+、curl 7.84+ 和系统 CA。Python 只使用标准库。在仓库根目录执行：

```bash
python3 -m unittest -v
python3 sync.py
python3 sync.py --verify dist/latest
```

首次运行会从 GitHub 下载两份 CSV。再次运行先读取上游资产摘要，双栈和修正均未变化则不再下载 CSV。需要重新下载和校验时可运行 `python3 sync.py --rebuild`，相同结果不重复发布。临时目录构建成功后才切换本地软链接 `dist/latest`，旧目录仍可用。数据文件和凭据不纳入 Git。

## 自动同步

[工作流](.github/workflows/sync.yml) 在 **公开仓库 `stormeye-labs/geoip-database`** 的默认分支 `main` 运行。首次推送包含工作流或 Python 源文件的提交会自动触发。仓库需启用 Actions，并允许工作流通过内置 `GITHUB_TOKEN` 写入 Contents。无需配置个人访问令牌。

| 触发条件 | 行为 |
| --- | --- |
| 每日 UTC+8 的 01:17、03:17、09:17、15:17、21:17 | 检查版本，按需构建 |
| main 更新 Python、地域修正或工作流 | 立即检查，按需发布 |
| Actions → Sync GeoIP database → Run workflow | 手动检查，可勾选重新构建 |
| Pull Request | 只跑离线测试，无发布权限 |

上游 [sapics/ip-location-db](https://github.com/sapics/ip-location-db) 标注 `user-country` 每日更新，许可为 [PDDL 1.0](https://opendatacommons.org/licenses/pddl/1-0/)。上游[提交时间](https://github.com/sapics/ip-location-db/commits/main/user-country/)不固定，因此分时检查。计划采用 UTC，避开整点。[GitHub Actions 可能延迟或跳过调度](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)。

同步使用同一上游的两个地址族。上游公开 API 提供资产摘要，下载前后核对记录，校验每份 CSV 的大小和 SHA-256。上游刚发布不足五分钟、时间倒退、内容不完整或版本中途变化时，本轮停止，保留上次发布。可等待下一次调度或手动重跑。

## 地域修正

在 `overrides/` 下建立大写地区代码文件，例如 [CN.txt](overrides/CN.txt)、`HK.txt`、`SG.txt`。每行一个规范公网 CIDR，允许 IPv4 和 IPv6 混合，用 `#` 添加注释。单个地址写成 /32 或 /128。

| 写法 | 效果 |
| --- | --- |
| `CIDR` 或 `+CIDR` | 将整个区间归入文件指定的地区，同时从原地区扣除，允许填补归属空白 |
| `-CIDR` | 仅去除区间内原属本地区的部分，变为未知，其它地区不变 |
| 删除修正行 | 下次构建恢复上游归属 |

跨地区调整只在目标地区写一条正向规则。完全相同的规则自动去重，其余重叠规则拒绝构建。规则按区间切分，合并相邻同地区区间，再精确分解成 CIDR。**仓库和发行数据均公开。** 只提交可公开、可核实的地域归属修正。不要提交个人地址、内部网段、业务名单、访问日志或令牌。修正文件和注释会进入 Git 历史，修正后的地址范围会进入公开附件。

## 发布与校验

所有产物打入同一个公开 Release，标签格式为 `db-UTC日期-UTC时间-内容摘要前10位`。版本同时考虑双栈内容和有效修正，仅修改注释不触发新版本。每次发布新建草稿，核对 GitHub 返回的五个附件摘要后，复查仓库可见性与分支提交，再发布为 Latest。失败的草稿可在 Releases 中检查。旧版不会自动删除。

| 文件 | 内容 |
| --- | --- |
| `latest.json` | 版本、生成时间、上游 SHA-256、双栈数据时间、修正摘要、全球行数、每地区 CIDR 条数和覆盖地址数、文件摘要 |
| `world-verified.tar.gz` | 根目录仅含 `user-country-ipv4.csv` 和 `user-country-ipv6.csv` |
| `world-version.txt` | 两行 Unix 秒，依次为上游 IPv4、IPv6 文件的 Last-Modified |
| `countries.tar.gz` | 按小写地区和地址族命名的文件，如 `cn4.txt`、`cn6.txt`，及逐文件校验清单 `pins.sha256`（每行地区与地址族组合键、空格、SHA-256） |
| `SHA256SUMS` | 其余四个附件的 SHA-256 |

下游以 `latest.json` 中的 `version` 和各文件 SHA-256 判断变化，不能只比较 `world-version.txt`。仅修正地域时上游时间不变。IPv6 覆盖地址数以十进制字符串表示，避免整数精度丢失。某地区没有某地址族时不生成对应空文件。按需导入指定地区，注意下游工具的网段数量限制。

**质量检查**覆盖地址族、保留地址、地区代码、区间顺序和重复覆盖。每族至少 10 万行、200 个地区，必须包含 CN、HK、MO、TW、SG、US。与上一版相比，任一族全球行数变化超过 20%、上述重点地区覆盖量或 CIDR 数变化超过 25%、原有至少 100 条 CIDR 的地区消失时停止发布。重新构建也不会绕过校验。调查异常时先核对上游和地域修正，再对照上一版清单。SHA-256 可发现损坏和混版，不能替代独立签名。

## 下载与离线校验

打开 [最新 Release](https://github.com/stormeye-labs/geoip-database/releases/latest) 下载附件。无需令牌。自动下载时先锁定标签，避免跨版本混用。以下命令在本项目目录下执行。

```bash
set -e
repo=stormeye-labs/geoip-database
tag=$(curl -qfsSL "https://api.github.com/repos/$repo/releases/latest" |
  python3 -c 'import json,sys,re; t=json.load(sys.stdin)["tag_name"]; sys.exit("invalid tag") if not re.fullmatch("db-[0-9]{8}-[0-9]{6}-[a-f0-9]{10}",t) else print(t)')
dest=$(mktemp -d)
for file in latest.json SHA256SUMS countries.tar.gz world-verified.tar.gz world-version.txt; do
  curl -qfsSL --proto '=https' --proto-redir '=https' --retry 3 \
    "https://github.com/$repo/releases/download/$tag/$file" -o "$dest/$file"
done
python3 sync.py --verify "$dest"
echo "$dest"
```

全球 CSV 每行依次为起始 IP、结束 IP、两位大写地区代码，首尾均包含。CIDR 文件一行一条网段。仅提取单个地区时可执行：

```bash
tar -xOzf "$dest/countries.tar.gz" cn4.txt > "$dest/cn4.txt"
tar -xOzf "$dest/countries.tar.gz" cn6.txt > "$dest/cn6.txt"
```

IP 地域是对用户所在地区的估计，可能与地址注册地、分配机构或实际访问者位置不同。使用前请评估数据差异。
