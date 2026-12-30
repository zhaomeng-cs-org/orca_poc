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

结论：**本地 `make ci` 全绿。GitHub Actions 尚未首次运行**，因此 README 中不写
“CI 已通过”，只写“本地 `make ci` 通过，CI 待首次运行验证”。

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

- 本文件对应的修复提交与下一次 run 结果见下一节；在 CI 真正变绿前，验收清单中的
  “CI 待首次运行验证”状态不更新。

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
