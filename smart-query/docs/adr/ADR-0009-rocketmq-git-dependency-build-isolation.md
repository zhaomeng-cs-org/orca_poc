# ADR-0009：锁文件不入库时，git 依赖在 CI 构建期的供应链风险与处置

- 状态：Accepted（有条件，见“何时重评”）
- 日期：2026-12-30
- 相关：ADR-0005（RocketMQ 客户端选型）、`docs/ci-first-run.md`
- 证据：`docs/ci-first-run.md`（CI 首次运行 52658814505 的原文与本机复现）、`backend/pyproject.toml`、`backend/uv.lock`（本地生成，未入库）

## 背景

`backend` 用 uv 管理依赖，其中事件总线客户端 `rocketmq-python-client` **不在 PyPI**，
只能从 `apache/rocketmq-clients` 仓库的 `python/` 子目录安装，已固定 commit：

```text
rocketmq-python-client @ git+https://github.com/apache/rocketmq-clients.git@22971d39f07736af41dc96e8e84cc2e64ff81a58#subdirectory=python
```

正常做法是提交 `uv.lock`，CI 用 `uv sync --locked` 复现同一组版本。但本仓库
`backend/uv.lock` 约 1.0 MB，实测无法推送：探针提交只含该文件，`git push` 返回
`HTTP 403`（`POST /git-receive-pack` 被出网代理拒绝，详见 `docs/ci-first-run.md`）。
因此 **CI 必须在没有锁文件的情况下现场 `uv lock`**，这带来两个必须写清楚的问题：

1. **锁定强度下降**：`pyproject.toml` 里的版本区间（含 extra 与间接依赖）在每次 CI 运行时
   重新解析，理论上相邻两次 run 可能拿到不同版本；git 依赖本身固定了 commit，但它自己
   `install_requires` 拉入的 protobuf/gRPC/OpenTelemetry 版本由解析器当场决定。
2. **构建期执行第三方代码**：该 git 依赖只有 sdist，安装时必须执行它自己的 `setup.py`。
   而该 `setup.py` 在取版本号时会 `import rocketmq`，其包 `__init__` 又导入生成的 protobuf
   模块与 gRPC/OTel 运行时；uv 默认在隔离环境里构建，隔离环境中没有这些运行时包，于是
   CI 直接死在安装阶段：

   ```text
   ModuleNotFoundError: No module named 'google'
   ```

   换言之：**我们必须在构建阶段引入第三方构建脚本，并给它提供构建依赖**，这既是可用性
   问题，也是供应链问题（构建脚本以 CI runner 身份执行）。

## 决策

1. **保留 git 依赖，commit 钉死不变**（`22971d39…`）。不换成 PyPI 上的同名占位包，也不
   退回到需要本地编译 C++ 的 4.9 TCP 客户端（见 ADR-0005）。
2. **在 `backend/pyproject.toml` 的 `[tool.uv]` 声明构建依赖**，让构建隔离环境自带该
   sdist 在构建期 import 的模块：

   ```toml
   extra-build-dependencies = { "rocketmq-python-client" = [
       "grpcio>=1.5.0", "grpcio-tools>=1.5.0", "protobuf>=6.33.5",
       "opentelemetry-api>=1.33.0", "opentelemetry-sdk>=1.33.0",
       "opentelemetry-exporter-otlp>=1.33.0",
   ] }
   ```

   版本下限与上限原则：与包自身 `install_requires` 对齐，**只放宽不收紧**，避免构建环境
   与运行环境版本打架；这些包仅进入构建隔离环境，不会成为应用运行依赖之外的额外暴露面。
3. **在 Makefile 显式打开 preview 开关**：uv 0.9.28 中 `extra-build-dependencies` 仍是
   preview 能力，`pyproject.toml` 里的 `preview-features` 字段会被判为未知字段而报错，只能用
   CLI 参数：

   ```make
   uv lock --preview-features extra-build-dependencies          # Makefile:125
   uv lock --check --preview-features extra-build-dependencies  # Makefile:141
   ```

4. **不提交 `uv.lock`，不绕代理**：探针已证明推不上去；拆包、改写历史、把锁文件放到仓库外
   都属于绕开权限/网络限制，不做。CI 每次现场解析是当前唯一可行路径，代价（约 2 分钟）写进
   CI 记录。
5. **检查项不放宽**：这套配置只影响依赖安装阶段，ruff / mypy / pytest / 前端
   lint·typecheck·test·build 一项不减。

## 可复现性边界（锁文件未入库时必须写明）

**锁文件未入库，CI 的可复现性依赖“固定 commit + 依赖版本上限”**：git 依赖本身钉在
`22971d39…`，但它的构建依赖与间接依赖仍由 `pyproject.toml` 的版本区间在**每次 CI 运行时**
重新解析。上游发布新版本会改变 CI 时刻的解析结果（同一 commit 的代码也可能装出不同的
protobuf/gRPC 版本），因此“同 commit 必得同依赖集”**不成立**。缓解是
`extra-build-dependencies` 把关键包（grpcio / grpcio-tools / protobuf / opentelemetry-*）
显式固定在下限，并保留 `uv lock --check`；但这只能收窄漂移，不能消除。
真正消除要等锁文件可入库（见“何时重评”第 1 条）。

## 后果

- **好处**：仓库能自洽——干净 checkout 的 CI 可独立生成锁文件并跑全量检查；git 依赖固定
  commit，主代码不可被上游静默替换。
- **代价 1（构建期代码执行）**：安装时执行上游 `setup.py`，它拥有 CI runner 的权限。若上游
  commit 被篡改（极不可能，commit 内容寻址）或构建依赖被投毒（供应链攻击），影响面是 CI
  凭据与产物。当前缓解见下节。
- **代价 2（分辨率漂移）**：没有锁文件，间接依赖版本随上游发布变化；某天 `protobuf` 大版本
  升级可能导致构建或运行失败，且这类失败会以“CI 突然红了”的形式出现。
- **代价 3（耗时与网络）**：每次 CI 都要下载并本地构建该 sdist，本机实测约 2 分钟，且强依赖
  GitHub 可达；缓存可能不命中（见下节），按最坏情况估时。
- **代价 4（preview 开关）**：uv 升级可能改语义；升级 uv 时要复核该参数是否仍是 preview。

## 缓解措施（已落地）

- **commit 固定**：git 依赖指向不可变的 40 位 commit，而非分支/tag。
- **构建隔离**：uv 默认隔离构建，构建依赖显式声明、范围贴上游 `install_requires`，不让
  构建环境继承应用运行环境。
- **构建期无凭据**：CI 构建步骤不注入任何业务密钥；Secret 只以 K8s Secret / 环境变量形式
  在运行期提供，示例只用 `change-me` 占位。
- **构建缓存**：CI 使用 `astral-sh/setup-uv` 的 `enable-cache: true` 缓存 uv 缓存目录。
  注意：仓库里没有 `uv.lock`，缓存键会退化，**不保证每次命中**；因此耗时按“每次都重建”
  估算（本机实测约 2 分钟），命中缓存只当额外收益。
- **失败可见**：安装阶段失败会以 `make ci-deps-backend` 明确报错，不会被后续测试掩盖。
- **记录在案**：`docs/ci-first-run.md` 保留首次失败原文、本机复现步骤与探针结果，任何人可
  复核这条链路为什么长这样。

## 中期收口（不要让它变成永久两套源）

CI 现在的做法是“runner 工作区把内网镜像 URL 临时重写为公网 registry + integrity 比对”
（`scripts/ci-npm-install.sh`、`scripts/ci-lock-integrity.mjs`），锁文件本身保持内网镜像。
这是**过渡方案**，不是终态：两套源意味着 CI 验的安装路径与内网构建机不同，任何一侧变化都
可能只在另一侧暴露。必须在下面两条里选一条收口：

| 方案 | 内容 | 责任方 | 触发条件 |
| --- | --- | --- | --- |
| A. 镜像白名单 | 请运维把 `mirrors.tools.huawei.com` 对 GitHub 托管 runner 的出网放行（DNS + HTTPS），CI 直接用 lock 的内网地址，删掉重写与 integrity 比对 | 运维 / 网络 | 下一次网络策略评审，或**2026-03-31** 前，以先到者为准 |
| B. vendor 关键依赖 | 把前端依赖 tarball（或 `pnpm`/离线 store）落到双方都能访问的内部制品库/仓库内，lock 指向该地址 | 交付 + 运维 | 方案 A 被拒，或镜像 SLA 不能满足 CI 稳定性要求时立即启动 |

- **触发条件（硬性）**：M3 上线前必须给出 A 或 B 的决定与 owner；若到期仍未决定，本条在两套源
  状态下继续发布时必须在交付报告里显式标注风险，不能默认“CI 绿 = 内网安装已验证”。
- 方案 A 完成后：删除 `ci-npm-install.sh` 的 URL 重写与 integrity 比对，CI 直接
  `npm ci`；同时保留“首次内网部署人工 `npm ci`”的检查项直到两套源真正合并。
- 方案 B 完成后：`resolved` 指向内部制品库，仍需 integrity 校验，但不再依赖公网。

## 未采纳的方案

| 方案 | 不采纳原因 |
| --- | --- |
| 提交 `uv.lock` | 实测推送 403（约 1 MB blob 被代理拒绝），当前环境不可行 |
| 把 `uv.lock` 放仓库外/对象存储再拉取 | 绕开权限限制，且 CI 需要额外凭据，评审不可见 |
| `--no-build-isolation` + 预装依赖 | 让构建脚本在应用运行环境里执行，暴露面更大，且与 uv 的隔离模型相反 |
| vendor 该 sdist 源码进仓库 | 需持续手工同步上游，许可证与体积成本高；仅作为后续可选路径 |
| 退回 4.9 TCP 客户端 | 需要本地编译 C++ 运行时，Windows 不可用（ADR-0005） |

## 何时重评

出现以下任一情况，重开本 ADR：

1. 仓库权限/出网策略变化，`uv.lock` 可正常推送 → 改为提交锁文件 + `uv sync --locked`，
   删掉 `extra-build-dependencies` 与 Makefile 的 preview 参数。
2. 上游发布**预构建 wheel**（或我们构建一次并托管到内部索引）→ 改为普通索引依赖，
   构建期不再执行第三方脚本。
3. `extra-build-dependencies` 转为 uv 稳定特性（或字段语义变化）→ 更新 pyproject 与
   Makefile 写法，并同步本节。
4. CI 因间接依赖漂移出现无法解释的红灯 → 优先推进方案 1 或 2，而不是放宽测试。

## 证据索引

- CI 首次运行原文、本机复现、uv.lock 推送探针：`docs/ci-first-run.md`
- 依赖声明与构建依赖：`backend/pyproject.toml:32`（git 依赖）、`:70`（`extra-build-dependencies`）
- CI 入口：`Makefile:125`、`Makefile:141`
- 客户端选型与实测：`docs/adr/ADR-0005-rocketmq-client.md`、`docs/mq-spike.md`
