# Mooner510/workflows

모든 active project가 공유하는 canonical CI/CD implementation repository다.

- default branch: `master`
- stable consumer ref: `v1`
- shared implementation 변경은 `master`에 반영한 같은 작업에서 `v1`을 동일 commit으로 이동한다.
- consumer repository는 CI/CD 로직을 직접 구현하지 않는다.
- central reusable workflow와 composite action 내부의 `Mooner510/workflows` 참조는 모두 `@v1`을 사용한다.

## Canonical entrypoints

```text
.github/workflows/project-ci.yml      # deployment-capable project CI + verified artifact publication
.github/workflows/project-checks.yml  # non-deploy project CI
.github/workflows/go-format.yml       # manual Go formatting/tidy maintenance
.github/workflows/remote-deploy.yml   # manual dev deploy to a server outside this pipeline (SSH ForceCommand)
```

Consumer는 위 reusable workflow만 호출한다. `.github/actions/**`는 central implementation detail이며 consumer가 직접 조립하지 않는다.

Production runtime mutation용 reusable workflow는 존재하지 않는다. `repository_dispatch`, consumer `deploy.yml`, central `production.yml`, repository-runner host mutation action은 canonical surface가 아니다. Production deploy/rollback/restart는 server의 root-owned `project` CLI → root-only `gharp-deployer` operator socket 경로만 사용한다.

`security.yml` reusable workflow는 제거했다. Security와 language/migration CI orchestration은 각각 `.github/actions/ci/security`, `.github/actions/ci/group` 내부 action으로 통합하여 canonical reusable workflow가 같은 구현을 공유한다. `.github/workflows/validate.yml`은 이 implementation repository 자체의 workflow syntax/reference policy만 검증한다. `Mooner510/workflows`는 public repository이므로 이 repository 자체의 PR/push validation은 GitHub-hosted `ubuntu-latest`에서만 실행한다. Private consumer repository의 canonical CI는 Gharp가 job마다 발급하는 disposable repository-scoped JIT runner에서 실행한다. Public implementation repository인 `Mooner510/workflows` 자체 검증만 GitHub-hosted `ubuntu-latest`를 사용한다. Central `go-format.yml`도 `workflow_call` 전용이며 `workflows` repository 자체에서 직접 dispatch하지 않는다.

## New project onboarding

Deployment-capable repository의 최소 canonical shape:

```text
.github/stacks.yml
.github/workflows/ci.yml
.github/workflows/go-format.yml   # Go component가 있을 때
<service.path>/Dockerfile         # service마다
```

GitHub에는 production deployment workflow를 만들지 않는다.

```text
.github/workflows/deploy.yml      # 금지
repository_dispatch production_* # 금지
workflow_dispatch production     # 금지
```

Default branch CI가 verified production promotion을 만들고, 실제 production 실행은 host에서만 수행한다.

```text
default branch CI success
→ verified production promotion

server:
project deploy <project[/service]>
project rollback <project[/service]>
project restart <project[/service]>
```

Non-deploy tooling repository는 `services: []`을 선언하고 `project-checks.yml@v1`만 호출한다.

Repository-local CI/CD가 필요한 것처럼 보이는 요구사항이 생기면 먼저 `.github/stacks.yml` contract 또는 central generic implementation을 확장한다. Consumer repository에 host-mutation shell/action을 추가하지 않는다.

## One repository declaration

모든 project-specific CI/CD metadata의 기본 canonical source는 다음 경로다.

```text
.github/stacks.yml
```

Project contract는 `.github/stacks.yml` 하나만 지원한다. 다른 확장자나 compatibility contract는 지원하지 않으며 CI는 fail-closed한다. CI는 실행 중인 exact revision의 선택된 contract를 읽어 verified artifact를 만든다. Production runtime은 repository checkout/workflow를 다시 실행하지 않고 trusted controller가 저장한 exact verified promotion contract를 사용한다.

예:

```yaml
version: 1
go_private_patterns: github.com/example/*
components:
  - name: api
    type: go
    path: services/api
    watch:
      - services/shared
    migration_engine: goose
    migration_path: db/migrations
services:
  - name: api
    path: services/api
    component: api
    database: true
    database_scope: service
    migrate: true
    expose: true
```

### Component metadata

Component는 language CI와 migration-validation source만 설명한다.

공통:

```text
name
type = go | node | java-kotlin | python
path
watch
watch_path
build_cache
```

필요한 경우에만 language/migration metadata를 추가한다.

```text
go_version / node_version / java_version / python_version
package_manager
build_tool / profile
gradle_tasks / maven_goals
ci_scripts        (node)

migration_engine = goose | prisma | drizzle | flyway
migration_path
migration_schema
migration_config
goose_version

postgres_test
postgres_database_env
postgres_test_args
postgres_test_env
```

Gradle `java-kotlin` component가 watch하는 Gradle version catalog(`*.versions.toml`)만 바뀌었으면, detector는 base와 head의 catalog를 비교해 바뀐 alias(`version.ref` 연쇄와 bundle 포함)를 구하고 component path와 watch 경로의 build 파일이 그 접근자(`libs.<alias>`, `libs.plugins.*`, `libs.versions.*`, `libs.bundles.*`)를 쓸 때만 component를 affected로 둔다. 파싱 실패, catalog 추가·삭제, 알 수 없는 catalog 이름처럼 판정이 불확실하면 지금처럼 affected로 둔다(fail-safe). 규칙은 `.github/actions/ci/detect/catalog_impact.py` 참고.

`java-kotlin` component는 다른 언어처럼 Java version, build tool, profile이 같으면 CI job 하나(`Java <version> (<profile>)`, profile이 없으면 build tool 이름)로 묶인다. 영향받은 component만 그 job에 들어간다. job 준비, JDK/SDK 준비, Gradle cache 준비는 한 번만 하고, component는 선언 순서대로 각자 일회용 Gradle JVM(`--no-daemon`)에서 검사한다. daemon 하나를 여러 Android 빌드가 같이 쓰면 Metaspace가 부족해지기 때문이다. 앞 component가 실패해도 나머지를 끝까지 검사한 뒤 실패한 component를 모아 실패로 끝난다. 묶는 기준은 CI(language check)뿐이며 Docker image·OCI artifact job은 지금처럼 service·artifact마다 따로 돈다.

`node` component의 `ci_scripts`는 기본 검사(lint, type check, test, build)를 대신해 실행할 package script 목록이다(최대 8개, 중복 불가). 나열한 순서대로 실행하고, package.json에 없는 script가 있으면 실패한다. 생략하면 기본 검사를 그대로 한다.

`python` component는 component path에 `pyproject.toml`과 `uv.lock`이 반드시 있어야 한다. `python_version`은 exact `x.y.z`만 허용하며 생략하면 workflows 전체 기본값 CPython `3.14.8`을 사용한다(Go처럼 전체가 하나의 기본 버전을 쓴다). Python component는 `postgres_test`를 지원하지 않으며 migration engine은 `goose`만 허용한다.

`build_cache` is optional component metadata for reusable compiler/framework caches without teaching the central workflow about a specific framework.

```yaml
build_cache:
  paths:
    - .next/cache
```

Only component-relative cache directories may be declared. The consumer does not control cache keys, retention, or host paths. On trusted Gharp jobs with a persistent repository/cache-scope volume, the central CI restores and saves these directories under `/cache/build/v1`. Jobs without that volume perform a clean build. Cache content is performance-only and must never contain secrets, production data, deployment state, or other source-of-truth material.

### Service metadata

Service entry가 존재하면 deployable Docker service다.

허용되는 field는 다음뿐이다.

```text
name
path
component
watch
database
database_scope
migrate
manual
expose
schedule
```

- `component`: 해당 service의 language/migration contract를 소유하는 component.
- `watch`: 없으면 component가 affected일 때 service도 affected. 있으면 해당 repository-relative path가 변경됐을 때만 service가 affected.
- `database`: runtime `DATABASE_URL`이 필요한 service.
- `database_scope`: `project`(default) 또는 `service`. `project`는 기존 `/opt/stacks/projects/<project>/db[.dev].env`, `service`는 `/opt/stacks/projects/<project>/<service>/db[.dev].env`를 사용한다. 기존 consumer 호환성을 위해 default는 `project`다.
- `migrate`: referenced component의 migration engine을 deploy 시 실행. `true`이면 database도 자동으로 필요하다. Migration credential scope는 같은 service의 `database_scope`를 따른다.
- `manual`: `true`이면 CI image build/scan에는 포함하지만 dev automatic deployment와 service 미지정 production 전체 배포에서는 제외한다. Production에서 해당 service를 실행하려면 local `project deploy <project>/<service>`로 명시한다.
- `expose`: public Caddy routing intent. Canonical contract에서는 `true` 또는 `false`를 반드시 명시한다.
- `schedule`: 선택. 있으면 long-running container가 아니라 gharp-deployer scheduler가 주기적으로 실행하는 1회용 job이다.

```yaml
services:
  - name: sync
    path: automation
    component: sync
    expose: false
    schedule:
      cron: "0 15 * * *"     # 필수. 5필드(분 시 일 월 요일)
      timezone: Asia/Seoul   # 선택. 기본 Asia/Seoul
      timeout: 30m           # 선택. 기본 30m, 1m~6h
```

  - `schedule` key는 `cron`, `timezone`, `timeout`만 허용한다.
  - `cron`: 공백으로 구분한 정확히 5개 field. 각 field는 `*`, 숫자, `a-b`, `*/n`, `a-b/n`과 이들의 comma list만 허용한다. 범위는 minute 0-59, hour 0-23, day-of-month 1-31, month 1-12, day-of-week 0-7(0과 7은 일요일). 이름(`MON`, `JAN`), `@daily` 같은 macro, 초 field는 금지한다. 의미는 Vixie cron과 같다(day-of-month와 day-of-week가 둘 다 `*`가 아니면 둘 중 하나만 맞아도 실행). 연속 공백은 한 칸으로 정규화한다.
  - `timezone`: IANA 이름(`^[A-Za-z_]+(/[A-Za-z0-9_+-]+)*$`). 실제 load 가능 여부는 gharp가 promotion 시 검사한다.
  - `timeout`: `^[1-9][0-9]*(m|h)$`, 1m 이상 6h 이하.
  - `schedule`이 있으면 `expose: false`여야 하고 image에 `EXPOSE`가 없어야 한다(HEALTHCHECK 불필요).
  - 기본값을 채운 `{"cron","timezone","timeout"}`이 promotion metadata `service_contract.schedule`로 전달된다. `schedule`이 없는 service의 `service_contract`에는 key 자체가 없다.

Repository service contract에서 host-derived build arguments는 지원하지 않는다. Isolated BuildKit은 host `/opt/stacks` state를 build input으로 읽지 않는다.

Private dependency가 Docker build 중 필요한 경우 caller의 optional `CI_PRIVATE_REPO_TOKEN`을 central image builder가 BuildKit secret `CI_PRIVATE_REPO_TOKEN`으로만 전달한다. Token은 build arg, image layer, project metadata에 저장하지 않는다. Dockerfile이 해당 secret을 사용하지 않으면 아무 효과가 없다.

Consumer가 다음 deployment controls를 선언하는 것은 금지한다.

```text
kind
dockerfile
build context
Docker target
container port / host port
health path
readiness command / expression / attempts
image name / tag
container name
network
security options / capabilities
restart policy
state path
rollback algorithm
scanner / severity / scan order
migration execution order
```

필요한 공용 기능이 없으면 repository-local CI/CD를 추가하지 않고 먼저 이 repository의 generic capability를 확장한다.

## Docker packaging contract

모든 deployable service는 동일한 packaging 규약을 따른다.

```text
Dockerfile  = <service.path>/Dockerfile
build context = repository root
```

다른 Dockerfile 경로나 build context override는 지원하지 않는다.

### Port

Consumer는 port 번호를 선언하지 않는다. Built image의 Docker metadata가 internal service port의 source of truth이고, public routing intent는 service의 `expose` field가 별도로 소유한다.

```text
0 exposed TCP ports -> process/non-network service (scheduled service는 반드시 0)
1 exposed TCP port  -> canonical internal service port
2+ exposed ports    -> CI failure
UDP EXPOSE          -> CI failure
```

각 container는 독립 network namespace를 가지므로 여러 service가 같은 internal port를 사용해도 충돌하지 않는다. Canonical runtime은 host port를 publish하지 않는다.

`expose: true`는 정확히 1개의 TCP `EXPOSE`를 요구하며 container를 `caddy-shared`에 연결한다. `expose: false`이면 TCP port가 있어도 project network 내부 서비스로 유지한다. 

```text
kr.mooner510.stacks.container-port=<EXPOSE port>
kr.mooner510.stacks.expose=true   # expose:true only
```

### Readiness

1 TCP port를 EXPOSE하는 routable image는 Dockerfile에 유효한 `HEALTHCHECK`를 반드시 정의한다.

0-port process image는 HEALTHCHECK를 생략할 수 있다. 이 경우 central runtime은 container가 시작 직후 종료하지 않고 안정적으로 running 상태를 유지하는지 확인한다. Process image가 HEALTHCHECK를 정의하면 해당 health status를 그대로 사용한다.

Routable image의 HEALTHCHECK가 없거나, health status가 `unhealthy`이거나, process container가 안정화 전에 종료되면 deployment는 실패한다.

## Canonical CI

`project-ci.yml`이 다음 전체 orchestration을 소유한다.

```text
Load .github/stacks.yml
→ Detect affected components/services
├─ Security
├─ Language / migration CI
└─ affected Docker image build + Trivy image scan
→ verification + optional canonical image publication + temporary image cleanup
```

Security:

```text
Semgrep CE
OSV-Scanner (Node lockfile, JVM lockfile/pom.xml, Python uv.lock)
Gitleaks current tree + Git history
Trivy IaC/Dockerfile misconfiguration
Trivy built-image HIGH/CRITICAL vulnerabilities
```

Semgrep은 runner에 컨테이너 runtime socket이 없으므로 격리된 BuildKit에서 digest로 고정한 `semgrep/semgrep` image를 `RUN`으로 실행한다. image layer는 BuildKit이 캐시하므로 run마다 다시 받지 않는다(CI log의 `[1/4] FROM ... CACHED`). `SCAN_NONCE`(run id·attempt)는 BuildKit이 같은 context의 이전 scan 결과를 재사용해 scan을 건너뛰지 못하게 하는 장치이고, 규칙(`p/default`)은 매번 최신을 받는다. 이 구조와 nonce는 바꾸지 않는다. scan에 걸리는 시간(약 30~40초)은 image 준비가 아니라 규칙 다운로드와 실제 검사다.

Image scan은 CI 밖의 후처리가 아니다. Docker build와 built-image Trivy gate까지 성공해야 해당 revision의 CI가 성공한다.

Language CI job names are kept compact and symmetric in the GitHub Actions sidebar:

```text
CI (Go 1.27.3)
CI (pnpm 11.27.1)
```

Node job display names intentionally show the exact package-manager version rather than repeating the Node runtime version. The runtime version remains part of the actual CI group configuration.

Language CI:

```text
Go:
  go mod tidy must produce no go.mod/go.sum diff
  go mod download
  go mod verify
  go vet
  go test
  go build

`gofmt` is intentionally not a blocking CI gate. Formatting is handled by the separate manual Go Format workflow.

Node:
  canonical default Node.js 24.21.0
  explicit node_version은 exact x.y.z만 허용
  package manager version은 repository packageManager exact pin을 사용
  canonical preferred pnpm은 11.27.1이며 예외는 project SOT에 기록
  locked install
  lint
  type check
  test
  build
  (ci_scripts를 선언하면 위 네 검사 대신 그 script만 실행)

Java/Kotlin:
  centralized Gradle/Maven lifecycle
  optional Android/Spring Boot profile
  Java version·build tool·profile이 같은 component는 job 하나를 공유(Gradle은 component마다 `--no-daemon`)

Python:
  pinned uv 0.13.1 (release archive SHA-256 고정)
  canonical default CPython 3.14.8 (uv python install, uv에 내장된 checksum으로 검증)
  explicit python_version은 exact x.y.z만 허용
  uv sync --locked (venv는 checkout 밖 job-local 경로)
  python -m compileall -q .
  python -m unittest discover (exit code 5 = test 없음은 notice로 통과)
```

Database-aware CI는 Gharp가 job마다 생성하는 단일 disposable PostgreSQL을 사용한다. 전체 migration을 먼저 적용한 뒤 같은 PostgreSQL에서 application test를 수행하며 job 종료 시 PostgreSQL과 데이터가 함께 파기된다. Production DB를 CI validation에 사용하지 않는다.

`postgres_test: true`인 Go application integration test도 같은 job-scoped PostgreSQL을 사용한다. Repository runner는 Docker/Podman runtime socket이나 host PostgreSQL에 접근하지 않는다.

Explicit maintenance dispatch의 `diff_base`는 full 40-character ancestor SHA만 허용하며 실제 `diff_base..HEAD` change detection에 사용한다. `.github/stacks.yml`이 변경되면 detector는 diff base의 contract와 현재 revision의 contract를 entry 단위로 비교하고(config/load가 검증한 같은 `yq`를 `yq_path` output으로 받아 사용), 바뀐 entry만 affected 처리한다. 새로 추가되었거나 내용이 바뀐 component는 그 component만, 새 service나 바뀐 service는 그 service와 소유 component(service의 `component`가 바뀌었으면 이전 component도)만, 새 artifact나 바뀐 artifact는 그 artifact만 affected다. component entry가 바뀌면 그 component의 모든 service도 affected다. 삭제된 entry는 빌드할 대상이 없으므로 아무것도 affected로 만들지 않는다. 키 순서나 주석만 바뀐 경우도 변경으로 보지 않는다. `version`, `go_private_patterns` 같은 top-level 설정이 바뀌었거나, diff base에 contract가 없거나 파싱되지 않거나, 분류할 수 없는 경우(`yq` 미제공, 형태 불명)는 지금처럼 모든 declared component/service를 affected 처리한다(fail-safe). 이 결과는 일반 path 기반 감지와 합쳐진다.

### Verified-tree reuse (같은 트리는 다시 검사하지 않는다)

default branch로 가는 승격(`dev` → default PR, default branch push)은 `dev` push에서 이미 통과한 것과 git tree가 같은 경우가 대부분이다. 이 경우 같은 코드를 다시 검사하지 않고 그 결과를 재사용한다. 근거는 오직 GitHub Actions API가 보고하는 **이 저장소의 run 결과**이며(`ci/reuse` action, `verified_tree.py`), 아래 조건을 모두 만족할 때만 재사용한다. 하나라도 증명되지 않으면 지금까지처럼 모든 job을 실행한다(fail-safe).

```text
- 지금 검사하는 commit의 tree hash와 같은 tree를 가진 dev commit의 run이다
- 그 run은 같은 repository의 `push` event, branch `dev`, 같은 caller workflow 파일, 결론 `success`다
- 그 run이 resolve한 central reusable workflow commit(`referenced_workflows`)이 지금 run과 같다 (v1이 움직였으면 재사용하지 않는다)
- 이번 run이 건너뛸 모든 job(Security, 해당 language CI target, PR이면 Docker image job)이 그 run에서 `success`로 실행됐다
```

pull request run, 다른 branch·event, fork, 실패/취소 run, force_all·`diff_base`가 있는 maintenance run, API를 읽을 수 없는 경우는 근거가 아니다. 근거 run이 아직 진행 중이면 최대 8분 기다린 뒤 결과에 따라 재사용하거나 전부 실행한다.

| run | 재사용하면 건너뛰는 것 |
| --- | --- |
| dev → default branch PR | Security, language/migration CI, Docker image build·scan (`Verify`만 돈다) |
| default branch push | Security, language/migration CI. Docker image job은 이 run의 sealed bundle이 production promotion handoff가 되므로 그대로 실행한다. 단 `reuse_images: true`이면 dev run이 이미 빌드한 service의 image는 [dev image 승격](#dev-image-승격-reuse_images)으로 대체한다 |
| 그 밖의 모든 run | 없음 |

CI-only OCI artifact(`artifacts:`) job은 재사용하지 않는다. `reuse_verified: false` input으로 끌 수 있다.

**caller 요구사항:** API로 run 기록을 읽으려면 caller의 `ci.yml`이 `permissions`에 `actions: read`를 추가해야 한다(`contents: read`와 함께). 없으면 API가 거부되어 재사용 없이 전부 실행한다(로그에 이유가 남는다). `project-ci.yml`은 workflow 전체 `permissions`를 선언하지 않는다. Contract job만 caller의 token 권한을 그대로 쓰고 나머지 job은 `contents: read`로 고정한다.

한계: 재사용 여부는 job 이름 단위로 확인한다. 같은 language group 안에서 근거 run과 이번 run이 서로 다른 component를 검사했는지는 구분하지 않는다. Production deploy가 쓰는 image는 기본적으로 default branch push run이 빌드·scan한 bundle이다(`project deploy`는 그 run의 `Docker <service>` job을 요구한다). dev에서 빌드한 image를 쓰는 방법은 아래 `reuse_images`다.

#### dev image 승격 (`reuse_images`)

default branch push에서 tree가 같은 dev push run이 service의 image를 이미 빌드·scan·promotion했다면, 같은 소스를 다시 빌드하지 않고 그 image(같은 image id)를 production revision의 promotion으로 쓴다. `project-ci.yml`의 `reuse_images` input(기본 `false`)으로 켠다. 위 verified-tree 조건을 모두 만족해 Security·language CI가 재사용되는 push에서만 동작한다.

```text
- verified-tree가 재사용된 default branch push다 (scope=checks)
- 근거 dev run에 그 service의 `Docker <service>` job이 success로 있다
→ 그 service의 job은 빌드하지 않는다. 이름은 그대로 `Docker <service>`이고 label은
  gharp-image-<run>-<attempt>, gharp-scratch-<service>, gharp-reuse-<service>다(gharp-service-* 없음)
→ 나머지 service는 지금처럼 빌드하고 sealed bundle을 낸다
```

`gharp-reuse-<service>` label은 힌트일 뿐이다. gharp(trusted manager와 deployer)는 label·job 이름·step 출력을 믿지 않고 같은 tree의 성공한 dev push run, 같은 reusable workflow commit, 그 run의 service image job, dev promotion 기록(그 job이 만든 것), 그리고 image id 동일성을 스스로 다시 증명한다([gharp `docs/trusted-deployer.md`](https://github.com/Mooner510/gharp/blob/master/docs/trusted-deployer.md)). 하나라도 증명되지 않으면 그 run은 아무것도 promotion하지 않는다(이미 빌드 없이 끝난 run이므로 build로 되돌아갈 수 없다).

- **순서:** 이 input은 image 승격을 지원하는 gharp가 manager와 deployer에 모두 설치된 뒤에만 켠다. 지원하지 않는 gharp는 `gharp-reuse-*` job을 promotion 대상으로 보지 않아 production promotion이 생기지 않는다.
- **끄기:** 기본값을 `false`로 되돌리거나 caller가 `reuse_images: false`를 넘기면 모든 service를 빌드한다.
- `project deploy`는 영향받지 않는다. 승격된 promotion은 production revision으로 기록되고(image label의 revision은 dev commit이다), `Docker <service>` job은 success다. 이 이름의 job을 skipped로 남기지 않는다(CLI가 service job 성공을 요구한다).

Public/fork/untrusted pull request는 self-hosted runner에서 checkout/build하지 않는다. Canonical CI의 최초 contract job이 caller repository ownership을 확인한 뒤에만 trusted source code를 실행한다.

## Production promotion and local operator

Default-branch push가 canonical CI를 통과하면 모든 deployable service의 environment-independent OCI artifact를 publish한다.

```text
default branch push
→ Security + Language/Migration CI
→ rootless BuildKit OCI build + Trivy
→ job-scoped local HDD OCI handoff
→ Gharp authoritative WorkflowRun/repository/local handoff digest revalidation
→ gharp-deployer verified production promotion 저장
→ END
```

여기까지는 production runtime mutation이 아니다. Repository runner는 Docker runtime, `/opt/stacks`, `/var/lib/stacks`, production credential에 접근하지 않는다.

CI-only artifact(`artifacts:`)의 처리는 run 종류에 따라 다르다.

- promotion 대상 push(default branch, dev-enabled의 `dev`): `gharp-retain-<artifact>` runner에서 빌드한다. Gharp가 run 신원을 검증한 뒤 bundle을 host의 `/srv/backup/gharp-artifacts/retained/<owner>/<repo>/<artifact>/<revision>/`에 남긴다(artifact마다 최근 3개). Deployer를 거치지 않는 host 구성요소(예: session image, host binary)는 운영자가 이 bundle로 설치한다.
- 그 밖의 run: `gharp-scratch-<artifact>`이며, bundle은 job이 끝나면 지운다.

Production runtime mutation은 GitHub와 분리된 host-local operator path 하나뿐이다.

```text
project deploy <project[/service]>
project rollback <project[/service]>
project restart <project[/service]>
→ root-owned project CLI
→ /run/gharp-deployer/operator.sock (root:root 0600)
→ verified promotion / trusted deployment state resolve
→ migration/runtime mutation/readiness/state
→ terminal result returned to CLI
```

GitHub `repository_dispatch`, `workflow_dispatch`, consumer `deploy.yml`, central reusable production workflow, GitHub API credential은 production runtime authority가 아니다.

## Development deployment

Dev-enabled repository의 `dev` push도 동일한 isolated CI artifact path를 사용한다.

```text
dev push
→ canonical CI
→ job-scoped local HDD OCI handoff
→ Gharp authoritative revalidation
→ verified dev promotion
→ manual=false service trusted auto-deploy
```

Real development DB/env/secret/runtime mutation은 repository runner가 아니라 `gharp-deployer`가 수행한다. Development는 production env/DB로 fallback하지 않는다.

## Trusted runtime ownership

`gharp-deployer`만 다음 host mutation을 소유한다.

```text
runtime env / secret resolution
DB credential resolution
allowed migration execution boundary
verified image import/promotion
container replacement/restart
Docker hardening
HEALTHCHECK / readiness
state/history/rollback
```

Repository JIT runner는 Docker/Podman/containerd runtime socket, `/opt/stacks`, `/var/lib/stacks`, deployment secret, real development/production DB credential을 받지 않는다.

## Migration engines

Supported application migration engines:

```text
Goose SQL
Prisma Migrate
Drizzle Kit
Flyway
```

Production/development deploy마다 service가 `migrate:true`이면 selected environment DB에 pending migrations를 적용한다. Engine history가 이미 적용된 migration을 no-op 처리한다.

Migration source와 command는 exact deployed revision checkout에서 실행한다. Migration implementation을 host CLI로 복제하지 않는다.

## Go Format maintenance

Go Format workflow는 선택 branch에서 `gofmt` + `go mod tidy`를 적용하고 변경이 있으면 maintenance commit을 push한다.

GitHub의 `GITHUB_TOKEN` push에 대한 재귀 workflow 억제를 우회하기 위해 별도 CI를 강제 dispatch하지 않는다. 열린 PR이면 GitHub의 normal `pull_request/synchronize` event가 생성될 수 있고, 그렇지 않으면 formatting 실행 자체가 두 번째 CI run을 합성하지 않는다.

```text
format/tidy
→ commit
→ push
→ explicit CI redispatch 없음
```

## Thin consumer workflows

### Deployment-capable `ci.yml`

Consumer는 trigger와 canonical call만 소유한다.

```yaml
name: CI

on:
  pull_request:
  push:
    branches: [master, dev]
  workflow_dispatch:
    inputs:
      diff_base:
        required: false
        type: string
        default: ''

permissions:
  contents: read
  actions: read   # verified-tree reuse가 dev push run 기록을 읽는다. 없으면 재사용 없이 전부 실행한다.

jobs:
  ci:
    name: Checks
    uses: Mooner510/workflows/.github/workflows/project-ci.yml@v1
    with:
      diff_base: ${{ inputs.diff_base || '' }}
    secrets: inherit
```

Repository default branch가 `main`이면 push branch도 `main`을 사용한다. Non-dev repository는 long-lived `dev` trigger를 만들지 않는다.

### Non-deploy `ci.yml`

`services: []`인 tooling/non-deploy repository는 `project-checks.yml@v1`만 호출한다. Docker image/promotion job 자체가 생성되지 않는다.

### `go-format.yml`

```yaml
name: Go Format

on:
  workflow_dispatch:
    inputs:
      path:
        required: false
        type: string
        default: /

permissions:
  contents: write

jobs:
  format:
    uses: Mooner510/workflows/.github/workflows/go-format.yml@v1
    with:
      path: ${{ inputs.path }}
    secrets: inherit
```

### `remote-deploy.yml`

이 파이프라인(gharp-deployer) 밖의 별도 서버에 있는 **dev 환경**으로, default branch 최신 commit을 수동 배포한다. Production은 다루지 않는다.

- `workflow_dispatch`에서만 실행한다. dispatch한 ref와 상관없이 default branch HEAD를 checkout한다.
- `require_ci`(기본 true): 그 commit의 `ci.yml` push run이 성공해야 한다.
- 원격 계정은 sshd `ForceCommand`로 `check <revision>`(0 배포 필요, 3 이미 배포됨)과 `deploy <revision> <파일> <sha256>`(stdin artifact)만 받는다. 3이면 배포를 거부하고 run을 실패로 끝낸다.
- `build_command`는 repository root에서 실행하고 `RELEASE_REVISION`·`RELEASE_SHORT`를 받는다. 결과는 `artifact_glob`에 정확히 하나 맞아야 한다.
- secret은 `REMOTE_DEPLOY_SSH_KEY`(원격 계정 개인키)만 명시적으로 넘긴다. `known_hosts`는 고정한 host 공개키다.

```yaml
name: Deploy dev

on:
  workflow_dispatch:

permissions:
  contents: read
  actions: read

jobs:
  deploy:
    uses: Mooner510/workflows/.github/workflows/remote-deploy.yml@v1
    with:
      build_command: ./gradlew --no-daemon serverPackArchive -Pversion="0.1.0-$RELEASE_SHORT"
      artifact_glob: build/distributions/*.tgz
      java_version: "25"
      target_host: ssh.example.net
      target_user: example-ci
      known_hosts: |
        ssh.example.net ssh-ed25519 AAAA...
    secrets:
      REMOTE_DEPLOY_SSH_KEY: ${{ secrets.REMOTE_DEPLOY_SSH_KEY }}
```

Production용 `.github/workflows/deploy.yml`은 만들지 않는다. Consumer workflow에 repository-local deployment implementation이나 direct central composite-action 조립을 추가하지 않는다.

## Runner

Private personal/organization repositories는 모두 Gharp의 disposable repository-scoped JIT runner를 사용한다. 상주형 personal/organization self-hosted runner는 canonical execution plane이 아니다.

Central validation은 `project-ci.yml`, `project-checks.yml`, `go-format.yml`, `remote-deploy.yml`의 self-hosted job이 `self-hosted`, `linux`, run-scoped `gharp-*` label을 함께 요구하는지 검사한다.

각 job은 generic `[self-hosted, linux]`만으로 배정하지 않고 run-scoped Gharp label을 함께 요구한다.

```text
gharp-contract-<run-id>-<attempt>
gharp-security-<run-id>-<attempt>
gharp-ci-<run-id>-<attempt>
gharp-image-<run-id>-<attempt>
gharp-verify-<run-id>-<attempt>
```

Repository job은 Docker/Podman/containerd socket, `/opt/stacks`, `/var/lib/stacks`, deployment secret, production runtime mutation 권한을 받지 않는다. OCI build는 runner에 의도적으로 노출된 rootless BuildKit socket만 사용한다.

Public repository는 self-hosted runner를 사용하지 않고 GitHub-hosted runner를 사용한다. Production/development host mutation은 repository runner와 분리된 trusted deployment controller가 소유하며, controller가 준비되기 전 publication/deployment는 fail closed한다.
