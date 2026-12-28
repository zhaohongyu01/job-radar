# 绿联 NAS：仅为采集容器提供 GitHub 代理

用途：验证并改善 NAS 到 GitHub 仓库及产物存储的传输。使用官方 Mihomo 镜像（ARM64），不启动 TUN、不开放宿主机端口、不更改路由器。现有 runner 保留原注册和数据卷。

## 中国交建采集线路

在 NAS Universities Pipeline 中勾选 `source_diagnostic` 可单独试读中国交建校招和社招。试读使用临时目录，不发布，也不修改正式断点。两路均需在各自 30 秒内读完，日志应显示 `complete=True` 且岗位数大于零。

两条采集流水线空闲时，将仓库 Actions 变量 `CCCC_ON_NAS` 设为 `true` 可将两个渠道一起切到 NAS。删除变量即可恢复云端。切换后用新一轮采集验收，避免复用切换前的分片。中国交建单独使用 5 页上限，高校仍为 2 页，NAS 总采集预算仍为 20 分钟。

石大岗位和宣讲由 NAS 直连。如果连接失败，采集器会尝试已有的 `https_proxy`，在同一来源内沿用成功线路。遇到 HTTP 拒绝访问时停止。

## 山师大研究生宣讲补录

若两条 NAS 线路都无法访问官网，可在能访问山师大官网的电脑上从 web 目录运行 `python -B scripts/sdnu_calendar.py`。默认只输出已从学校文章解析的公开日程。遇到没有可靠时间、地点的通知会跳过。

需要交给下一轮 NAS 合并时，使用已有仓库 Variables 写权限的 `GH_TOKEN`，运行 `python -B scripts/sdnu_calendar.py --publish zhaohongyu01/job-radar`。命令只更新 `SDNU_CALENDAR` 仓库变量，不触发采集、不提交代码。变量只含文章编号、标题、发布日期、时间和地点，不能放登录信息。

仅在山师大列表失败或冷却时使用 36 小时内的补录。已有较新的数据优先，站点状态继续显示 NAS 实际情况。命令不安装定时任务，删除该变量即可停止使用补录。

## 1. 准备文件

在 NAS 文件管理中新建 `docker/job-radar-proxy`，放入本目录的 compose.yaml。把 config.example.yaml 复制为 config.yaml，使用文本编辑器把占位内容改为你已有服务的 **Clash/Mihomo 兼容订阅地址**，保留引号。订阅含凭据，只保存在 NAS，不发聊天、不提交 Git、不使用第三方在线转换服务。

当前订阅由 NAS 直连下载。若订阅本身不可访问或格式不兼容，需先解决订阅加载，代理不会凭空提供节点。日志可能含订阅信息，分享前请遮蔽。

### 已有代理升级

1. 确认 GitHub 的自托管 Runner 空闲，在绿联文件管理里备份原 `config.yaml`，备份也只留在 NAS。
2. 保留原订阅地址、端口和网络规则。对照 [config.example.yaml](config.example.yaml) 替换 `subscription` 下的 `health-check` 和整个 `proxy-groups` 段。不要直接覆盖含真实订阅的文件。
3. 新模板每 120 秒主动检查 GitHub，超时 5 秒，使用订阅顺序中第一个健康节点。订阅至少要有两个独立出口才有切换余地。检查不能证明所有 GitHub 子域均可访问。
4. 保存后只重启 `job-radar-github-proxy`。查看初始化日志和 Runner 接单状态，在 NAS Universities Pipeline 手动勾选 `baseline_diagnostic` 验证基线传输。需要回退时恢复备份后重启代理。

若 Runner 报 SSL 连接失败，按相同 UTC 时间对照代理日志。若访问 `*.actions.githubusercontent.com` 时持续出现上游节点 `dial tcp ... i/o timeout`，优先检查订阅出口是否可用，勿关闭证书校验。

## 2. 创建代理项目

绿联 Docker → 项目 → 新建，选择该目录及 compose.yaml，启动。网络引用截图中已有的 `job-radar-runner_default`；如你后来改了原项目名称，应以 Docker 网络页面实际名称为准。

不添加端口映射，不选择 host 模式，不给特权。如果镜像拉取失败，先记录错误，无法用尚未启动的代理替自己拉镜像；可后续采用电脑下载并导入镜像。

## 3. 先测试，不修改 runner

进入 **job-radar-nas-runner** 的终端，执行一行：

```sh
curl -I -sS --proxy http://job-radar-proxy:7890 --noproxy '' --connect-timeout 10 --max-time 20 -o /dev/null -w '\nHTTP=%{http_code} CONNECT=%{time_connect}s TLS=%{time_appconnect}s TOTAL=%{time_total}s\n' https://productionresultssa5.blob.core.windows.net/
```

400 等响应说明连接成功，不等于实际文件测速成功。连接拒绝：检查代理容器日志/是否启动；无法解析 job-radar-proxy：检查两个容器是否在上述同一网络；超时：检查订阅加载、节点可用性。不要只在这个终端 export 代理然后期待 Actions 自动继承。

## 4. 测试通过后让 Actions 使用代理

等待当前 runner 任务完成。在**原 runner 项目的 Compose 配置** `universities-runner.environment` 下增加以下条目，保留其他配置，尤其是 runner-state 卷和项目名称：

```yaml
      http_proxy: http://job-radar-proxy:7890
      https_proxy: http://job-radar-proxy:7890
      no_proxy: localhost,127.0.0.1,::1,school.gxjy.sdei.edu.cn
```

更新并重建/重启原 runner 容器，使 runner 进程启动时取得环境变量。不能只修改正在运行的终端环境。原数据卷保留时通常无需重新注册；**不要删除卷或重建为另一个项目**。

高校采集保留 NO_PROXY/no_proxy 为 `*`，默认国内直连。仅山师大研究生宣讲列表在连接失败时尝试一次 runner 的 HTTP 代理，列表成功后同轮文章沿用该路径。HTTP 拒绝、登录页和解析错误不会触发换路。

已有 NAS 在实际 `config.yaml` 的 `MATCH,DIRECT` 之前加入 `- DOMAIN,www.yjsjy.sdnu.edu.cn,GITHUB`，重新加载代理配置。运行 NAS Universities Pipeline，勾选 `source_diagnostic`。若 `sdnu-runner` 仍未显示 `list confirmed`，请将该域名指向已验证可访问学校的出口。GITHUB 组只检测 GitHub 连通性，不保证能访问教育网。

## 5. 验证与回退

Actions → Daily Job Radar Pipeline → Run workflow → 勾选“仅诊断 NAS 基线下载”，新建一次运行。检查真实文件下载耗时及校验成功后，再执行完整采集。

若代理不可用：移除原 runner 项目新增的三个环境变量并重启 runner，即恢复原直连；再停止代理容器。不修改现有基线或采集历史。

本部署文件只做静态检查，尚未在用户 NAS 拉取镜像或启动验证。latest 为可变镜像标签，验证成功后建议记录并固定实际镜像 digest。
