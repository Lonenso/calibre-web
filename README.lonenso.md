# Calibre-Web：豆瓣修复与启动自动补全

基于 upstream **0.6.27**，部署分支为 `nas-douban`。沿用 LinuxServer 的容器运行环境，应用源码来自本 fork。无需额外书库副本或常驻刮削服务。

## 改动

- 豆瓣请求使用连接/读取超时；兼容出版日期和 ISBN 字段。
- 豆瓣封面预览及保存添加受域名、路径约束的请求头；预览需要登录，保留 SSRF 保护。
- `DOUBAN_STARTUP_SCAN=1` 开启启动补全，按容器本地日期每天最多自动启动一次；不轮询、不设每小时任务。
- 默认每次最多检查 40 本（`DOUBAN_SCAN_LIMIT`，范围 1–500），每本间隔 2 秒，优先尚未检查的新书。某本书无结果会继续下一本；豆瓣访问失败会提前结束，剩余书籍在下次启动继续。
- ISBN 必须通过校验位校验，ISBN-10 会标准化为 ISBN-13，且只有一个精确候选才会自动写入。
- 只补缺失的出版社、简介、标签、出版日期、封面，保留现有信息、书名、作者、评分和文件路径。已有封面文件不会被自动覆盖。
- 无 ISBN 或有多个候选时，保留在管理页的待确认列表。点击书名进入原有编辑页，通过“获取元数据”选择保存。
- 记录位于 `/config/douban-startup.json`。未改变的已处理/待确认书籍不重复抓取；失败在下次日期重试。
- 每次有写入的扫描先备份 `metadata.db` 到 `/config/douban-backups/`，保留最近 14 份。新增封面不属于数据库备份，书库仍需常规备份。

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
```

执行 `docker compose up -d`。在管理页面点击 **豆瓣自动补全 / 待确认**，也可访问 `/admin/douban-automation`。页面的“立即检查下一批”可以手动推进剩余书籍，不受自动每天一次限制。

不要使用应用内源码自更新覆盖本 fork。更新时合并上游到本分支、验证、重新构建镜像；容器标签包含 Git commit，可回退到旧镜像/Compose。默认 Dockerfile 不启用自动写入，部署时明确开启。

## 验证

`python -m unittest discover -s tests_lonenso -v` 检查 ISBN、防歧义、每日重复启动和封面地址限制。

`tests_lonenso/integration.py` 只用于隔离容器内的临时数据库副本，必须设置 `DOUBAN_TEST_COPY=1`，验证只补缺失字段、已有封面/人工修改保留、身份变化拒绝写入、备份及 OPF dirty 标记。不要对生产书库运行它。

相关上游问题：[metadata loading #2963](https://github.com/janeczku/calibre-web/issues/2963)、[豆瓣封面 #3700](https://github.com/janeczku/calibre-web/issues/3700)。
