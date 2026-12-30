# CI 首次运行记录

记录本地 `make ci` 与 GitHub Actions 首次运行的**真实结果**。不为了变绿改测试；
若失败，失败原因和输出原样记在这里。

## 本地 `make ci`（2026-12-29 ~ 12-30）

环境：Windows 11 + Git Bash + `mingw32-make`；Python 3.12.13；Node 22；uv 0.9.28；
真实 PostgreSQL 16.13（`localhost:5433`）与 Redis 7（`localhost:6380`）。

> 本机没有 GNU `make`，用等价的 `mingw32-make <target>` 逐个执行；目标内容与
> `.github/workflows/ci.yml` 调用的完全一致。

| 目标 | 命令 | 结果 |
| --- | --- | --- |
| `ci-lock` | `cd backend && uv lock --check` | `Resolved 177 packages in 7ms`（通过） |
| `ci-lint` | ruff check / ruff format --check / mypy | `All checks passed!` / `171 files already formatted` / `Success: no issues found in 167 source files` |
| `ci-frontend` | eslint+prettier / vue-tsc / vitest / vite build | 全部通过；`✓ built in 1.08s`（113 modules） |
| `ci-contract` | `pytest tests/test_openapi_artifacts.py tests/test_sse_contract_artifact.py -q` | `17 passed in 6.07s` |
| `ci-test` | `pytest -n 4` | **`453 passed, 9 skipped, 8 warnings in 99.49s`**（直接跑 `ci-test`，`.venv` 里装有 `mq` extra） |
| `ci`（完整目标） | 以上全部按 `ci-deps-backend → ci-lock → ci-deps-frontend → ci-lint → ci-frontend → ci-contract → ci-test` 顺序 | **`453 passed, 4 skipped, 8 warnings in 100.88s`**，其余步骤全部通过 |

两次 `passed` 数都是 **453**，满足 452+ 基线；`skipped` 由 9 变 4 的原因：完整 `make ci`
先执行 `uv sync --locked`，它**不安装可选 `mq` extra**，于是 `test_mq_spike` 整个模块在
导入阶段被跳过（记 1 个 skip），而不是 6 个用例各记 1 个 skip；再加上 3 条 LiteLLM live smoke，
共 4 个。README §9 已记录这一环境差异，`passed` 数不受影响。

9 个 skip 的构成：6 条真实 RocketMQ spike（未加 `--run-mq`）+ 3 条 LiteLLM live smoke。
完整 `make ci` 的 4 个 skip 见上表说明（未装 `mq` extra 时整模块记 1 个 skip + 3 条 LLM）。
两种跑法的 `passed` 都是 453，与本块未改业务代码一致。

结论（当时）：本地 `make ci` 全绿，GitHub Actions 尚未首次运行，因此 README 中不写
“CI 已通过”，只写“本地 `make ci` 通过，CI 待首次运行验证”。**后续 CI 已首次运行并通过，
见“第五次运行”（历史 run 52663947650，已被后续 head 的 CI 取代）；README 与验收清单
已不引用该 run 作为当前基线。**

## 已知的 CI 环境差异（首次运行时重点看）

1. **`backend/uv.lock` 不在 git 中**（仓库代理限制，见 README §11）。CI 的第一步
   `make ci-deps-backend` 会先 `uv lock` 再 `uv sync --locked`；因此 CI 的
   `uv lock --check` 校验的是**当次生成的锁文件**，不是与某个已提交文件比对。
   这是已知缺口：本地与 CI 可能在解析上出现差异，但 `--locked` 保证安装集合与锁文件一致。
   若要在 CI 中真正固定版本，应把 `uv.lock` 放到可访问的制品仓库/私有源，而不是放宽检查。
2. **服务端口**：CI 的 `services:` 把 PostgreSQL 映射到 5432、Redis 到 6379；
   工作流设置 `SMQ_TEST_DATABASE_URL` / `SMQ_TEST_REDIS_URL` 指向它们。
   本地默认是 5433/6380，不改环境变量直接跑 `make ci-test` 会连不上。
3. **`ci-contract` 也需要数据库**：`tests/conftest.py` 有 session 级 autouse 的建库/迁移
   fixture，所以即使契约断言本身是离线的，job 4 仍启动 PG16 + Redis7。
4. **前端 `gen:api`**：`npm run build`/`typecheck`/`test` 都会先读
   `docs/openapi/*.json` 生成类型。CI 作业在 `smart-query/` 下运行，路径与本地一致。

## GitHub Actions 首次运行：失败（run 52658814505）

- Run：`https://github.com/zhaomeng-cs-org/orca_poc/actions/runs/52658814505`
- 触发分支 head：`4fe2cb1`
- 当时 `ci.yml` 的 sha：`8f956d9`（协调者提供的 workflow 文件 sha）
- 失败 job / 步骤：
  - `pytest -n 4` → `make ci-deps-backend` → `cd backend && { test -f uv.lock || uv lock; }`
  - `OpenAPI + SSE drift` → `make ci-deps-backend` → 同一步骤
  - `frontend` → `make ci-deps-frontend` → `cd frontend && npm ci`
- 本机无法访问 GitHub API（`dial tcp 20.205.243.168:443 ... timed out`），
  以下 CI 日志为协调者转述的原文；后端另附**本机同一根因的复现栈**（`UV_NO_CACHE=1 uv lock`），
  两者指向同一处。

### 后端：uv lock 在构建隔离中缺 google.protobuf

CI 原文：

```text
× Failed to build `rocketmq-python-client @
│ git+https://github.com/apache/rocketmq-clients.git@22971d39f07736af41dc96e8e84cc2e64ff81a58#subdirectory=python`
├─▶ The build backend returned an error
╰─▶ Call to `setuptools.build_meta:__legacy__.build_wheel` failed (exit status: 1)
    ...
    ModuleNotFoundError: No module named 'google'
```

本机复现（同一固定 commit、清空 uv 缓存后 `uv lock`）：

```text
File ".../setuptools/build_meta.py", line 317, in run_setup
  exec(code, locals())  # noqa: S102 # exec is intentional here
File "<string>", line 16, in <module>
File ".../rocketmq/__init__.py", line 16, in <module>
  from rocketmq.grpc_protocol import TransactionResolution
File ".../rocketmq/grpc_protocol/definition_pb2.py", line 16, in <module>
  from google.protobuf import descriptor as _descriptor
ModuleNotFoundError: No module named 'google'

hint: This error likely indicates that `rocketmq-python-client`
depends on `protobuf`, but doesn't declare it as a build dependency.
...
[tool.uv.extra-build-dependencies]
rocketmq-python-client = ["protobuf"]
```

判断：**配置问题，不是代码问题**。`backend/uv.lock` 从未入库，CI 必须现场 `uv lock`；
该 git 依赖的 `setup.py` 在构建期 import 自己的运行时模块（`rocketmq/__init__.py` →
`grpc_protocol` → `google.protobuf`），而 uv 的 build 隔离环境里没有这些包。
修复方向是声明 build 依赖（`[tool.uv] extra-build-dependencies`），不是删测试或放宽检查。

### 前端：npm ci 自身崩溃

CI 原文：

```text
npm error Exit handler never called!
npm error This is an error with npm itself. Please report this error at:
npm error   <https://github.com/npm/cli/issues>
make: *** [Makefile:129: ci-deps-frontend] Error 1
```

判断：**配置/环境问题，不是代码问题**。`npm ci` 在 runner 上自身崩溃（常见于 npm 大版本
差异或网络/内存 flake），失败发生在安装阶段，尚未进入 lint/typecheck/test/build。
修复方向是抗 flake（重试）并把 node/npm 版本钉死并打印，检查项一个都不跳过。

### 修复状态

- **后端**：`backend/pyproject.toml` 增加 `[tool.uv] extra-build-dependencies`
  （`rocketmq-python-client` 的构建期依赖 grpcio / grpcio-tools / protobuf /
  opentelemetry-*），Makefile 调 `uv lock` / `uv lock --check` 时带
  `--preview-features extra-build-dependencies`（`Makefile:125`、`Makefile:141`）。
  本机删掉 `uv.lock` 后 `UV_NO_CACHE=1 uv lock` 可从零成功（177 packages，约 2m05s，
  即 CI 的真实路径）。决策与风险见
  [`adr/ADR-0009-rocketmq-git-dependency-build-isolation.md`](adr/ADR-0009-rocketmq-git-dependency-build-isolation.md)。
- **前端**：`frontend/package.json` 的 `engines` 最终为 node `>=22 <23`、npm `>=10 <12`
  （CI 用 runner 自带 npm，本地可用任意 10.x/11.x），并新增 `frontend/.nvmrc`（`22`）；
  CI 用 `actions/setup-node@v4` 的 `node-version: "22"`；`make ci-deps-frontend` 打印
  `node -v` / `npm -v` 后再安装。lint / typecheck / test / build 全部保留，没有 `|| true`、
  没有跳过任何检查。
- **不提交 `uv.lock`**：实测推不上去（见上节），CI 现场生成是唯一可行路径。
- 后续第 5 次 run 已全绿，验收清单的验证口径已按那次 run 回填（见“第五次运行”）。

## uv.lock 入库实测（推送探针，结论：推送被代理拒绝，不能靠提交 uv.lock 修 CI）

为确认“只提交 `backend/uv.lock`”是否是可行修法，做了一次独立探针，**不是推测**：

- 探针提交：`9eafe6b`，内容**只有** `smart-query/backend/uv.lock` 一个文件；
  该提交现保留在本地分支 `uv-lock-probe`（未合入 `smq-m3`）。
- 文件大小：blob `1,005,291` 字节；本次推送实际打包 `317,563` 字节（pack）。
- 推送结果：**失败**。原文：

  ```text
  error: RPC failed; HTTP 403 curl 22 The requested URL returned error: 403
  send-pack: unexpected disconnect while reading sideband packet
  fatal: the remote end hung up unexpectedly
  ```

  `GIT_CURL_VERBOSE=1` 下可见失败请求为 `POST .../git-receive-pack` → `HTTP/1.1 403`，
  即请求在到达 GitHub 分支保护/权限判断之前就被出网代理拒绝。

- 判断：本环境无法推送约 1 MB 的单个 blob；再次尝试或拆分提交都不是“修 CI”，而是绕代理，
  **不做**。因此 CI 必须能在没有 `uv.lock` 的情况下现场生成锁文件，修法落在
  `[tool.uv] extra-build-dependencies`（见 `backend/pyproject.toml`、
  `docs/adr/ADR-0009-rocketmq-git-dependency-build-isolation.md`）。
- 副作用：CI 每次运行都要重新解析并构建该 git 依赖（约 2 分钟）；这是当前唯一可行路径，
  若后续能提交 `uv.lock`（例如权限/代理放开，或改用预构建 wheel），应改为 `uv sync --locked`
  并删掉这层 build 依赖声明。

## 第二次运行：仍失败（run 52660406702）

- 触发 head：`2b36e0a`（上一轮的依赖安装修复）
- 结果：`ruff + mypy` job **绿**；`pytest -n 4` 与 `frontend` 红。
- 本机仍无法访问 GitHub API，以下为协调者转述的日志原文；后端另附本机复现/验证。

### 后端 pytest：4 failed / 449 passed / 4 skipped，全是 gate_2 只读探测

失败用例：

- `tests/test_release.py::test_publish_passes_all_gates_and_hash_is_stable`
- `tests/test_release.py::test_activation_switch_rollback_and_single_current`
- `tests/test_outbox.py::test_publish_writes_outbox_and_audit`
- `tests/test_mq_pipeline.py::test_release_publish_payload_has_required_fields`

CI 原文（节选）：

```text
E  AssertionError: {"error":{"code":"SMQ-REL-003",...,"errors":[{"resource_type":"datasource",
   "identifier":"ds_0195edad","rule":"gate_2","message":"read-only probe failed (SMQ-DS-001)"}]...}}
E  assert 422 == 200
```

根因：`tests/conftest.py` 的 `create_datasource()` 把 datasource 地址写死成开发端口
`"port": 5433 if dialect == "pg" else 9030`、`"database_name": "smq"`。发布要过 gate_2 的
**真实**只读探测，而 CI 的 PostgreSQL service 在 `5432`（`SMQ_TEST_DATABASE_URL=…:5432/smq_test`），
探测连不上 → `SMQ-DS-001` → 发布返回 422。这是测试夹具与 CI 环境不一致，不是业务代码缺陷。

修复（`backend/tests/conftest.py`）：

- `:52-54` 从已解析的 `SMQ_TEST_DATABASE_URL`（`:37-39`，`_test_url`）导出 `TEST_DB_HOST` /
  `TEST_DB_PORT`（缺省端口 5432）/ `TEST_DB_USER`；`create_datasource()`（`:304-307`）用这些值，
  `database_name` 用当前 worker 的测试库 `TEST_DB_NAME`（由 session fixture 创建），不再写死
  5433 / `smq`。
- **断言没有放宽**：仍然要求 gate_2 真实探测成功、发布返回 200；没有改成 mock 或跳过。
- 本机验证（CI 地址同款解析，不做连接）：
  `SMQ_TEST_DATABASE_URL=postgresql+asyncpg://smq:smq@localhost:5432/smq_test PYTEST_XDIST_WORKER=gw3`
  下导入 conftest → `host=localhost port=5432 user=smq db=smq_test_gw3`。
  本机真实 PG（5433）复跑四条失败用例 → `4 passed in 7.94s`。
- 写死端口扫描：`tests/test_query_sql_audit.py:71/306/327` 也有 `port=5433`，但那三处是直接
  插入 `Datasource` 行、由 mock executor 使用，**从不发起真实探测**；保留并在本文件记录原因。
  `tests/test_mq_spike.py:46` 的 `6380` 是 `SMQ_REDIS_URL` 的本地回退值，CI 不跑该文件。
  其余 `5433/6380` 只出现在 `conftest.py` 的环境变量回退与 `app/core/config.py` 的本地默认值。

### 前端：npm 自身再次崩溃（两次都失败）

CI 原文（节选）：

```text
cd frontend && node -v && npm -v      →  v22.24.0（npm -v 无输出）
cd frontend && npm ci --no-audit --no-fund || (echo ... && npm ci ...)
npm error Exit handler never called!
npm error This is an error with npm itself. Please report this error at:
npm error   <https://github.com/npm/cli/issues>
```

判断：两次重试都在 npm 自身的退出路径崩溃，且 `npm -v` 在同一 runner 上没有输出，
说明问题在 runner 上的 npm（或 `actions/setup-node` 恢复的 npm 缓存），不是瞬时抖动。
（第三次 run 已证伪“缓存/版本文件损坏”这一假设：npm 10.9.9 正常、缓存为空，仍会崩；
详见“第三次运行”。）

按顺序尝试与结果（每次改动都留了可判读的日志标记）：

| 步 | 改动 | 第三次 run 的结果（52661995518） |
| --- | --- | --- |
| ① | `ci.yml` 去掉 `actions/setup-node` 的 `cache: npm` 与 `cache-dependency-path` | **无效**：初始 `npm 10.9.9` 正常输出版本，说明 npm 可用；`npm ci` 仍崩 |
| ② | `ci-deps-frontend` 执行 `npm cache clean --force` + `npm cache verify` | **无效**：清理后 cache 已经是空，`npm ci` 仍崩 |
| ③ | 固定 `npm install -g npm@10.9.4`（与 `engines` 同大版本）后再 `npm -v` | **无效**：重装成功，`npm ci` 与随后的 `npm install` 均在约 70 s 后崩 |
| ④ | `npm ci` 失败时回退 `npm install --no-audit --no-fund` 一次 | **无效**：回退同样约 70 s 后崩，`make` 以 Error 1 退出 |

结论：缓存污染与“npm 版本文件损坏”都被排除；npm 10.9.x + Node 22.24.0 在本仓库的
`npm ci` / `npm install` 退出路径上都会崩。下一步见“第三次运行”。

本轮修复提交：`e5ac011`（后端夹具）、`42e04df`（npm 安装步骤）、`f6e3bf4`（workflow 去缓存，
workflow 权限已具备，推送成功）。

## 第三次运行：后端与契约全绿，前端仍在 npm 退出路径崩溃（run 52661995518）

- 触发 head：`fee8197`
- 结果：`ruff + mypy` ✓、`pytest -n 4` ✓（含上一轮的 gate_2 修复）、`OpenAPI + SSE drift` ✓；
  只剩 `frontend` job 在 `make ci-deps-frontend` 失败。**后端夹具修复已被 CI 证实。**
- 协调者转述的前端日志：

  | 步骤 | 结果 |
  | --- | --- |
  | `node -v` / `npm -v` | `v22.24.0` / `10.9.9`（**有输出**，npm 本身可用） |
  | `npm install -g npm@10.9.4` | 成功 |
  | `npm cache clean --force` + `npm cache verify` | 成功，cache 已是空 |
  | `npm config get cache` | `/home/runner/.npm` |
  | `npm ci --no-audit --no-fund` | 约 70 s 后 `npm error Exit handler never called!` |
  | 回退 `npm install --no-audit --no-fund` | 约 70 s 后同样报错，`make: *** Error 1` |

- 判断：不是瞬时抖动，也不是缓存/版本文件损坏（见上一节表格）。npm 的报错本身不指向
  真实原因，所以这一轮先**加证据采集**，再换 npm 大版本；不猜、不跳过安装。
- 依赖规模：`package-lock.json` 335 个 package，主体是 vue / pinia / vue-router 与
  eslint / vite / vitest，不是巨型依赖树。

### 本轮改动

1. **证据采集（必做）**：新增 `scripts/ci-npm-install.sh`，`ci-deps-frontend` 改为调用它。
   `npm ci` 失败时把 `$HOME/.npm/_logs/*-debug-0.log` 的尾部各 100 行 cat 到 stdout，再回退
   `npm install`；回退也失败则再次 dump 并以非零退出。随后的 run 正是靠它看到了
   `ENOTFOUND`（见“第四次运行”）。
   （该脚本只负责安装与取证；lint / typecheck / test / build 仍然全部执行。）
2. **npm 11**：`ci-deps-frontend` 改为 `npm install -g npm@11.6.2`（Node 仍 22），
   `package.json` / `package-lock.json` 的 `engines.npm` 放宽为 `>=11.0.0 <12`。
   理由：npm 11 修复了一批 install 期的崩溃与生命周期问题；npm 10.9.x 已在同一 runner 上
   证明两种安装命令都会崩。`engines` 仍如实描述“我们验证过的组合”，没有删掉。
3. **setup-uv 缓存告警**：`uv.lock` 不入库，默认 glob 匹配不到文件，action 报
   `No file matched to [**/uv.lock,**/requirements*.txt]. The cache will never get invalidated`。
   三个 setup-uv 步骤都加 `cache-dependency-glob: "smart-query/backend/pyproject.toml"`，
   让缓存按声明的依赖失效（仍保留 `enable-cache: true`）。
4. ~~若这一轮 npm 11 仍崩，下一轮按顺序换 Node 20 LTS + npm 10~~ —— **第四次 run 已否定
   这个方向**：根因不是光标版本/缓存，而是 lock 里的内网镜像域名，见下一节。

## 第四次运行：根因是内网镜像 ENOTFOUND（run 52662883564）

- 触发 head：`d5b29ca`（新增 debug log dump + npm 11.6.2）
- **debug log dump 生效**：这一轮第一次看到 npm 真正报什么，而不是只有
  `Exit handler never called!`。原文（npm 11.6.2 的 debug log，每个包一排）：

  ```text
  NNN http fetch GET https://mirrors.tools.huawei.com/npm/yargs-parser/-/yargs-parser-21.1.1.tgz attempt 1 failed with ENOTFOUND
  NNN http fetch GET https://mirrors.tools.huawei.com/npm/yargs-parser/-/yargs-parser-21.1.1.tgz attempt 2 failed with ENOTFOUND
  ```

  重试耗尽后 npm 进程在退出路径崩成 `Exit handler never called!`，把真正的
  `ENOTFOUND` 盖住了。所以“npm 版本 / 缓存 / Node 版本”三个假设全部作废。

- 根因：`frontend/package-lock.json` 的 334 条 `"resolved"` 指向
  `https://mirrors.tools.huawei.com/npm/...`（本机 `grep -c mirrors.tools.huawei.com
  frontend/package-lock.json` = **334**；第 41 行即
  `"resolved": "https://mirrors.tools.huawei.com/npm/@asamuzakjp/css-color/-/css-color-5.1.11.tgz"`）。
  GitHub 托管 runner 解析不到这个内网域名，所有 tarball 都拿不到。

### 修法（不改内网开发体验）

1. **只在 runner 工作区重写 resolved**：`scripts/ci-npm-install.sh` 安装前对
   `package-lock.json` 执行
   `sed -i s#https://mirrors.tools.huawei.com/npm/#https://registry.npmjs.org/#g`，
   打印重写前后的条数（预期 `334 → 0`）；安装结束（无论成败）用
   `git checkout -- package-lock.json` 还原，并打印、断言
   `git status --porcelain -- package-lock.json` 为空。**重写后的 lock 绝不提交。**
2. **registry 用公网**：脚本 `export npm_config_registry=https://registry.npmjs.org/`，
   并打印 `npm config get registry`；不改任何全局/用户配置文件。
3. **去掉 npm 全局重装**：npm 11 已被证伪不是解法，回到 runner 自带的 npm；
   `package.json` / `package-lock.json` 的 `engines` 改为如实描述：
   `node >=22.0.0 <23`、`npm >=10.0.0 <12`（CI 用 runner 自带 npm，本地用任意 10.x/11.x）。
4. **保留 debug log dump 与版本打印**：这次就是它把问题从“npm 的通用崩错”变成
   “某域名 ENOTFOUND”，后续任何安装失败仍先 dump 再判断。
5. 本机验证脚本：用假 npm 跑通三条路径（`npm ci` 成功、`ci` 失败但 `npm install` 成功、
   两者都失败），每次都正确打印 `334 → 0`、还原 lock，`git status` 为空；失败路径 dump 两次。

### 为什么 lock 不改成公网 URL（权衡）

- 内网开发者**拉不到公网 registry**，mirror 是他们唯一可用且更快的源；把 lock 永久改成
  `registry.npmjs.org` 等于把本仓库的日常开发打断。
- 因此选择“提交的 lock 保持内网镜像，CI 在 runner 工作区临时重写并还原”：两种环境各自可用，
  且重写范围、条数与还原结果都打印在日志里，可复核。
- 代价是 CI 每次多一次 `sed` 与一次 `git checkout`（可忽略），并且以后若换镜像域名，
  需要同步改 `scripts/ci-npm-install.sh` 里的前缀。



## 第五次运行（历史）：四个 job 全绿（run 52663947650）

- 触发 head：`647346507176042a4802de51f9e52a561936a1c8`（即 `6473465`，只含内网镜像重写）
- 结果：**四个 job 全部 success**，没有任何检查项被跳过或放宽。

  | job | 耗时 | 说明 |
  | --- | --- | --- |
  | `ruff + mypy` | 58s | 后端静态检查 |
  | `pytest -n 4` | 成功 | 真实 PostgreSQL 16 + Redis 7 service；含上一轮修好的 gate_2 用例 |
  | `OpenAPI + SSE drift` | 51s | 契约产物与在线 schema / SSE 定义不漂移 |
  | `frontend lint + vue-tsc + test + build` | 39s | 安装 + lint + 类型检查 + vitest + 生产构建 |

- **“哪一步生效”的完整链条**：
  1. 前端真正的错误是 `http fetch GET https://mirrors.tools.huawei.com/npm/... failed with
     ENOTFOUND`（334 条 `resolved` 全指向内网镜像，见“第四次运行”）；
  2. `scripts/ci-npm-install.sh` 在 runner 工作区把 334 条 URL 重写为
     `https://registry.npmjs.org/`（日志打印 `334 → 0`）并把 registry 指向公网；
  3. 安装随即在几十秒内完成 —— 整个 frontend job（安装 + lint + vue-tsc + vitest +
     build）只用了 **39s**，与之前“安装单独就要 70s 且必崩”形成对照。
- **被证伪的假设**（留着以免后人重走）：
  - “npm 版本损坏”：10.9.9（runner 自带）、10.9.4、11.6.2 全部同样崩，换到 11 也没用；
  - “缓存污染”：`npm cache verify` 显示缓存已空、去掉 setup-node 的 `cache: npm` 后仍崩；
  - “Node 22 不兼容”：同版本 Node 22.24.0 在域名可解析后立刻成功。
- 后端侧同样闭环：`uv.lock` 入库不可行（推送 403）→ `extra-build-dependencies` 让 CI 现场
  `uv lock` 成功；测试夹具从 `SMQ_TEST_DATABASE_URL` 解析 host/port/库名 → `pytest -n 4` 全过。
- 本轮之后 CI 成为可复现的门禁：`make ci` 与四个 job 跑同一批 Makefile 目标，本地绿与
  CI 绿含义一致（差异见“已知的 CI 环境差异”）。

### 后续加固：公网源与内网源等价性（仍属两套源收口）

- `scripts/ci-npm-install.sh` 重写 `resolved` 前后，用 `scripts/ci-lock-integrity.mjs`
  逐包比对 `integrity`：只允许 URL 变化，版本与 integrity 必须一致；不一致会列出
  `package/version/两边的 integrity` 并以非零退出（安装前就失败）。
- 成功时输出一行摘要：`integrity 比对 334 包，全部一致`；安装后仍从 git 还原
  `package-lock.json` 并断言 `git status --porcelain` 为空，重写后的 lock 永不提交。
- 这只证明**公网源与内网镜像的包内容相同**，不改变“CI 验的是公网源安装、内网源安装未在
  CI 覆盖”的事实（见 README §11 与上线检查单 4-4）。

## 镜像构建冒烟（不属于 CI，记录交付环境实际结果）

- **后端镜像** `smq/backend:test`：`podman build -f deploy/docker/backend.Dockerfile .` **成功**。
  运行冒烟：
  `id` → `uid=10001(smq)`（非 root）；`import app.admin.main, app.query.main` → `imports ok`；
  `alembic --version` → `1.20.1`；`python /app/healthcheck.py live` 在无服务时按预期非零退出。
  Podman 默认 OCI 格式会提示 `HEALTHCHECK is not supported`；Docker 构建会写入该指令，
  K8s 探针不依赖镜像 HEALTHCHECK。
- **前端镜像** `smq/frontend:test`：**未完成**。容器内 `npm ci` 在本环境长时间无进展
  （依赖源在宿主机可用、容器内不可达/极慢），构建在 10 分钟后被终止；这不是 Dockerfile
  语法错误。可复核的替代验证：宿主机 `npm ci && npm run build` 通过（见上表），
  `nginx:1.27-alpine nginx -t` 对 `deploy/nginx/{nginx.conf,conf.d/*}` **语法通过**。
  首次在有 npm 源的构建机上运行时，请补记前端镜像构建结果。
