# 绿联 DH4300 Plus：高校采集节点

本配置面向 Linux ARM64、支持 Docker、全天开机的 DH4300 Plus。
高校采集工作流在 NAS 上运行 `universities-b`，网站构建和 Cloudflare 部署留在云端。
不需要公网 IP、端口转发、NAS 管理账号交给 GitHub，也不需要把 node_modules 或整个项目复制到 NAS。

## 工作方式

1. 独立的 `NAS Universities Pipeline` 在云端准备历史基线。主站日常采集另外五组来源。
2. 云端 `watch-nas-queue` 在 NAS 接单后退出，排队超过 10 分钟告警，30 分钟仍未分配 Runner 时再次核实并请求取消本轮。取消权限仅授予云端监测任务。
3. NAS 校验本轮高校基线后采集，每个来源结束时将增量原子写入持久卷内的 `/home/runner/state/job-radar/<仓库 ID>/universities-b-v1.json`。分片预算 1200 秒不变。
4. 分片上传成功才清理本地断点。断线时，下一轮正常采集会将较新的来源进度、待采队列和岗位变更带入新基线，照常巡检最新页。正在执行但还未落盘的来源可能需要重采。不要删除 `runner-state` 卷。
5. 云端按原规则验证基线、来源归属和历史完整性。静态文件上传遇到指定的临时 HTTP 错误时，等待 30 秒、90 秒各重试一次。上传成功但后续合并或发布失败时，可以用 `reuse_run_id` 复用仍有效的分片。

网站访问仍是独立问题：这个配置不解决国内访问 workers.dev 的问题，也不依赖 NAS 能打开 workers.dev。

## 先决条件

- 仓库保持私有；只给自己可信的仓库配置此 Runner，不运行外部 PR。
- NAS 所在家庭宽带可以在不使用海外出口的情况下访问高校就业平台。电脑手机热点成功不代表家庭宽带必然成功。
- NAS 可以访问 GitHub、GitHub API、Actions 产物存储、Docker 镜像及 Python 包源。若使用规则代理，只让 GitHub 等需要的流量走代理；高校域名必须直连。路由器全局代理无法被容器 NO_PROXY 修正。
- NAS 至少预留 3 GB 可用内存、约 8 GB 磁盘空间；容器限制 2 核、3 GB 内存。

## 1. 准备小型部署目录

把提供的 `nas-runner-dh4300plus.zip` 解压到 NAS 的一个独立目录，例如共享文件夹中的 `docker/job-radar-runner`。
目录包含：

```text
compose.nas-runner.yml
runner-registration.txt
deploy/nas/Dockerfile
deploy/nas/entrypoint.sh
deploy/nas/README.md
```

这是新的采集节点配置。不要使用旧的 `docker-compose.nas.yml`，旧配置还会构建和托管整个网站。

## 2. 构建镜像，再填写注册令牌

在绿联 Docker 的项目/Compose 功能中选择该目录和 `compose.nas-runner.yml`。
先构建镜像；如果界面只允许一次性构建启动，首次启动会因空令牌退出，这是预期结果。
首次构建需要下载 Python 基础镜像和 GitHub 官方 ARM64 Runner，耗时取决于网络。

在 GitHub 私有仓库进入 **Settings → Actions → Runners → New self-hosted runner**，选择 **Linux / ARM64**。
从页面的配置命令中取 `--token` 后面的短期注册令牌，只把该值写入 NAS 本地 `runner-registration.txt`，然后启动或重启容器。
不要使用账号密码或长期 PAT，也不要将令牌发到聊天或提交 Git。
注册令牌通常一小时后失效，过期就从 GitHub 重新生成。

命令行等价操作（在部署目录内）：

```sh
docker compose -f compose.nas-runner.yml build
# 本地填写 runner-registration.txt 后
docker compose -f compose.nas-runner.yml up -d
docker compose -f compose.nas-runner.yml logs --tail 80
```

Runner 首次注册后保存在 Docker 专用命名卷中，支持 NAS 重启和 Runner 自动更新。
注册成功后可以清空令牌文件，但保留空文件；普通重启不需要新令牌。
不要删除命名卷，否则需要在 GitHub 删除旧 Runner 注册并重新注册。
此容器不映射任何端口，不挂载 Docker socket，不挂载个人文件目录。

## 3. 启用 GitHub 分流

先将本次代码和两个工作流提交并推送到默认分支；本说明不代表已推送。
确认 GitHub Runners 页面出现 **ugreen-dh4300plus / Idle**，带有 `job-radar-nas` 标签。

当前工作流直接使用 Runner 标签，无需设置旧变量 `UNIVERSITIES_B_RUNNER`。NAS 采集任务只使用仓库临时只读权限，不需要 Cloudflare 密钥。

- 高校采集计划在北京时间 04:00、13:00 触发，来源范围见 `scripts/collect.py` 的 `universities-b`。
- 主站其余五组来源计划在北京时间 05:00、14:00 触发，实际启动时间受 GitHub 调度影响。

手动运行一次 **NAS Universities Pipeline** 进行首次验收。

## 4. 首次验收

- GitHub Actions 的 `NAS Universities Pipeline` 中，`collect` 步骤显示运行于自建 NAS Runner。
- 高校分片下载 `collector-baseline-universities-b` 并生成 `collector-shard-universities-b` 产物，云端合并发布到 Cloudflare Workers。
- 核对来源列表的实际 `pages / parsed / cached` 和错误，不只看任务绿色状态。
- 首次可能仍处于以前保留的四小时冷却；不要清空历史或强行重试，等冷却结束后再验收。
- 如果仍有 403，检查报告中的 `portal / announcements_list / positions_list` 阶段，并确认家庭宽带和路由器规则。NAS 不保证能解除上游限制。

## 5. 离线、超时和回退

- 单源预算 90 秒，分片总预算 1200 秒，NAS 接单后 Job 超时 45 分钟。
- NAS 离线时，主站日常采集继续使用历史高校数据。检查 [GitHub 代理](../nas-proxy/README.md) 和 Runner 日志，恢复后新开一轮正常采集。
- 诊断入口：在 `NAS Universities Pipeline` 的 Run workflow 中勾选“仅诊断 NAS 基线下载”，只在云端准备基线并在 NAS 测试下载与 SHA256 校验，不采详情不发布。

## 更新与维护

应用代码每次从父任务指定的提交自动检出，无需反复手工复制项目。
Python 依赖在独立虚拟环境安装，不安装前端依赖。
Runner 使用官方 v2.337.0 包并校验官方 SHA-256；Runner 自身允许自动更新。
更新容器基础系统时重新 build 并 up，保留 `runner-state` 卷。

官方参考：
- https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/add-runners
- https://github.com/actions/runner/releases/tag/v2.337.0
- https://store.ugreen.jp/blogs/nas-knowledge/docker-compose-setup-guide
