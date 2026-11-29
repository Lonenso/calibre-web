# Calibre-Web：豆瓣修复与启动自动补全

基于 upstream **0.6.27**，部署分支为 `nas-douban`。沿用 LinuxServer 的容器运行环境，应用源码来自本 fork。无需额外书库副本或常驻刮削服务。

## 匹配和补全

- 来源：豆瓣、微信读书公开书目、Google Books、Open Library。各来源失败独立记录，不阻断其他来源；公共 API 请求有超时、缓存、限速和失败冷却。
- ISBN 校验位有效时优先精确匹配；没有 ISBN 时，清理搜索词中的宣传括号/来源标记，再核对书名和作者。允许英文姓名顺序、首字母及文件名中的作者线索。
- 作者未知且无法从文件名得到线索时，必须有两个独立来源对完整且具有区分度的书名和作者达成一致。
- 只补缺失信息和封面。书名+作者只证明作品身份，自动补简介、标签、未知作者和封面；出版社和出版日期必须有 ISBN 版本证据。不会把作品级记录中任意一个版本的 ISBN 写入书库。
- z-lib / Z-Library / 域名后缀从库内标题、目录和格式文件名中清理。正文和电子书文件字节保持不变；改名与数据库路径一起更新，使用 `/config/metadata-renames/` 日志在失败/中断时恢复。
- `/admin/metadata-automation` 提供抓取结果、匹配依据和各来源状态；原 `/admin/douban-automation` 地址继续可用。
- 每天启动最多自动跑一次增量检查，默认 40 本。页面的“全库重新刮削”不受该限制，会重新检查所有书，包括先前未匹配的书。
- 全库运行过程中保存待处理 ID；进程意外结束后，下次启动继续未完成的全库任务。
- 默认同时查询 4 本书（`METADATA_BOOK_WORKERS=1..8`），查询和封面下载并行，数据库及文件改名单线程提交。完成较快的书先保存，不等待队首慢书。
- 删除逐本固定等待；每个来源独立限速，公共 API 至少间隔 1.1 秒。同一来源只保留一个在途 API 请求，防止并发任务重复撞上故障。
- 书目请求连接/读取超时为 2/6 秒。403 冷却 6 小时，429 至少冷却 1 小时并尊重 `Retry-After`；网络故障从 2 分钟开始逐次延长，最长 1 小时。冷却记录在 `/config/metadata-source-health.json`，容器重启后仍生效，已缓存的数据仍可使用。
- 数据库备份仍在 `/config/douban-backups/`，保留最近 14 份。恢复包含改名操作的书库时，不能只恢复数据库而忽略改名日志中的路径变更。
- 自动补全不替换已有封面，也不识别已有的通用封面是否美观；不改写 EPUB/PDF 内嵌元数据。

## 网络

可选 `METADATA_HTTP_PROXY` 仅用于 Google Books、Open Library 及它们的封面请求；豆瓣和微信读书公开书目沿用直连。没有配置时使用直连。不在源码或镜像中保存代理凭据。

Google Books 可能要求 API key 或返回配额错误，可在应用现有设置里填写自己的 key。返回 403/429 时冷却处理，页面报告失败；不会自动切换身份绕过限额。豆瓣返回安全验证 403 时停用本进程中的该来源，继续使用独立来源；不绕过验证码。

来源：[微信读书公开书目](https://weread.qq.com/)、[Open Library Search API](https://openlibrary.org/dev/docs/api/search)、[Google Books API](https://developers.google.com/books/docs/v1/using)。

## 构建及部署

```sh
git clone --branch nas-douban https://github.com/Lonenso/calibre-web.git
cd calibre-web
revision=$(git rev-parse HEAD)
docker build -f Dockerfile.lonenso --build-arg REVISION="$revision" -t "lonenso/calibre-web:$revision" .
```

在现有 Compose 中将 `image` 改成上面构建的标签，移除旧的源码补丁文件挂载，保留原有 `/config` 和 `/books` 挂载、用户组及端口，加入：

```yaml
environment:
  TZ: Asia/Shanghai
  DOUBAN_STARTUP_SCAN: "1"
  DOUBAN_SCAN_LIMIT: "40"
  METADATA_BOOK_WORKERS: "4"
```

执行 `docker compose up -d`。在管理页面点击 **元数据自动补全 / 抓取记录**，也可访问 `/admin/metadata-automation`。按需选择增量检查或全库重新刮削。

不要使用应用内源码自更新覆盖本 fork。更新时合并上游到本分支、验证、重新构建镜像；容器标签包含 Git commit，可回退到旧镜像/Compose。默认 Dockerfile 不启用自动写入，部署时明确开启。

## 验证

`python -m unittest discover -s tests_lonenso -v` 检查 ISBN、书名/作者匹配、来源标签清理、防歧义、每日重复启动和封面地址限制。

`tests_lonenso/integration.py` 只用于隔离容器内的临时数据库副本，必须设置 `DOUBAN_TEST_COPY=1`，验证只补缺失字段、已有封面/人工修改保留、身份变化拒绝写入、备份、OPF dirty 标记、改名与数据库提交失败后的回退。不要对生产书库运行它。

相关上游问题：[metadata loading #2963](https://github.com/janeczku/calibre-web/issues/2963)、[豆瓣封面 #3700](https://github.com/janeczku/calibre-web/issues/3700)。

## 隐私与凭据

部署配置、密码、令牌、实际书库、缓存和抓取报告只保留在本地或配置卷，不应提交到 Git。忽略规则和 Docker 排除规则覆盖这些文件；提交采用 GitHub noreply 邮箱。
继承自上游的 ComicVine 硬编码 key 已移除；如需该来源，使用 `COMICVINE_API_KEY` 环境变量。未设置时该来源返回空结果。
`scripts/check-privacy.sh` 使用 Gitleaks 检查当前源码及 fork 新增提交，报告仅显示脱敏值。安装 Gitleaks 后执行 `git config core.hooksPath .githooks` 可启用推送前检查；缺少扫描器时会阻止推送。上游历史保持原样；仓库内 `library/metadata.db` 是上游原有示例库，不是部署书库。
