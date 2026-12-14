# 개인 저장소 CI 효율 보고서

| 항목 | 값 |
| --- | --- |
| 작성 | 2026-12-14 |
| 범위 | 2026-12-08 이후 Actions가 돈 개인 private 저장소. 공용 파이프라인은 `Mooner510/workflows`의 `project-ci.yml@v1` |
| 상태 | 이 변경이 `v1`과 같으면 다음 push부터 적용된다. 소비자는 `project-ci.yml@v1`만 부른다 |

## 결론

PR과 `dev`는 바뀐 경로만 검사한다. master만 그 결과를 지우고 선언된 서비스 이미지를 전부 다시 만든다. 러너는 동시에 4개라서, 그 추가 Docker 잡이 자리를 먼저 차지하고 실제로 필요한 언어 검사와 Security가 몇 분씩 기다린다.

배포는 그 실행에서 이미지가 만들어진 서비스만 새 리비전으로 올린다. 안 바뀐 서비스는 이전 리비전을 유지하면 된다. master도 이번 diff에 걸린 서비스만 이미지를 만들도록 바꿔 두었다.

러너를 4개보다 늘리거나, pnpm 저장소를 영구 캐시에 두거나, dev 이미지를 master가 그대로 승격하는 안은 하지 않는다. 이유는 아래 「유지」와 「하지 않는 것」에 있다.

## 측정

러너는 셀프호스트다. 호스트는 8코어이고 러너 하나당 2 CPU라 동시 실행 상한은 4다. 2026-11-04에 3에서 4로 올렸을 때 벽시계는 줄었지만 잡마다 1.2~1.8배 느려졌다. 상한을 더 올리는 것은 해법이 아니다.

ANMC master `49090751864`(실시간 번역 머지)의 첫 시도는 09:06:32Z에 시작해 09:17:10Z에 끝났다. 10분 38초다. GitHub에 2시간 21분으로 보이는 것은 11:21Z와 11:24Z의 재실행까지 합친 시간이다. 재실행은 캐시가 따뜻해 3분 30초였다.

첫 시도에서 Contract가 09:07:19Z에 끝난 뒤의 대기:

| 잡 | 자리 대기 | 실행 |
| --- | --- | --- |
| pnpm | 59초 | 4분 15초 |
| Docker site | 4분 7초 | 2분 |
| Python | 6분 27초 | 2분 12초 |
| Security | 8분 47초 | 46초 |
| Docker api, web, transcript-sync | 수분 | 각 30초 안쪽 |

바뀐 파일은 `apps/site` 9개와 `services/live-translate` 20개뿐이었다. Docker 잡은 api, web, site, transcript-sync, live-translate 다섯 개가 모두 돌았다.

같은 패턴으로 최근 master에서 파일이 안 바뀌었는데도 돈 Docker 잡:

| 실행 | 실제로 바뀐 것 | 없어도 됐던 Docker 잡 |
| --- | --- | --- |
| anime #76 `49105851625` | `src` 오프라인 플레이어 | worker (`worker/`만 자기 경로) |
| mooner-webapps #98 `48725741527` | ade 버전, 릴리스 노트 | dailylife-gateway, apk-build, apk-sign |
| ANMC 실시간 번역 머지 | site, live-translate | api, web, transcript-sync |

자리를 받으면 Docker 한 잡은 보통 15~30초(캐시가 차가우면 site처럼 2분)다. 낭비는 빌드 시간보다 그 잡이 슬롯을 잡고 있는 동안의 대기이다.

## 원인

`project-ci.yml`의 Contract 잡이 영향 범위를 정한 다음, master(기본 브랜치) push에서만 서비스 목록 전체를 이미지 대상으로 덮어썼다. PR과 `dev`는 원래 바뀐 서비스만 빌드한다.

```bash
image_services="$AFFECTED_SERVICES"
if [[ "$EVENT_NAME" == "push" && "$environment" == "prod" ]]; then
  image_services="$(jq -c '[.[].name]' <<<"$SERVICES_JSON")"
fi
```

`project deploy`는 그 실행의 `Docker <service>` 잡이 성공한 서비스만 새 리비전으로 승격한다. 잡이 없는 서비스는 이전 리비전 그대로다. 전체 이미지를 만드는 것은 배포 조건이 아니다.

## 이미 한 조치

공용 workflows에 넣었다. 소비자가 쓰는 태그는 `v1`이다.

| 파일 | 내용 |
| --- | --- |
| `.github/workflows/project-ci.yml` | master도 `image_services`를 영향 받은 서비스로 둔다. `force_all`이거나 contract를 읽지 못하면 지금처럼 전부가 영향 범위다. 이미지를 실제로 만드는 run만 그 목록을 Node CI에 넘긴다 |
| `.github/actions/ci/node/action.yml` | 이번 run이 컴포넌트와 같은 경로의 이미지를 만들면 기본 `build`는 건너뛴다. lint, type check, test는 그대로다. `ci_scripts`에 `build`가 있으면 그때도 실행한다 |
| `.github/actions/ci/group/action.yml` | 위 이미지 목록과 서비스 경로를 Node CI로 전달한다 |
| `README.md` | 기본 브랜치의 영향 범위, 그리고 이미지와 겹치는 `build`를 건너뛴다는 설명을 고침 |
| `tests/test_verified_tree_reuse.py` | master push의 이미지 대상이 `api`만인지 확인 (선언은 api와 web, 영향은 api) |
| `tests/test_stacks_contract.py` | 같은 경로면 `build`를 건너뛰고, 다른 경로이거나 이미지를 안 만들면 `build`를 실행하는지 확인 |

`python3 -m unittest tests.test_verified_tree_reuse` 37개 통과 (2026-12-14, 121초). `NodeScriptsTest` 6개 통과.

같은 실행의 pnpm 잡 안을 나눠 보면 낭비는 한 곳이다.

| 단계 | 시간 |
| --- | --- |
| pnpm install (처음, 패키지 415개) | 32초 |
| 같은 install를 한 번 더 | 1.4초 |
| eslint | 48초 |
| tsc | 35초 |
| 테스트 124개 | 4초 |
| `next build` | 1분 42초 |

`apps/site/Dockerfile`과 `apps/web/Dockerfile`은 이미지 안에서 `pnpm build`를 다시 실행한다. CI의 `next build`는 그 컴파일의 반복이다. 이미지를 만드는 run에서는 이 1분 42초가 빠진다. 두 번째 install은 1.4초라 순서를 바꾸지 않았다. Goose 마이그레이션은 node_modules가 필요 없지만, 그 앞의 32초 install를 빼면 검사 쪽 install가 32초가 되어 합은 같다.

이 상태의 기대다. 실시간 번역 머지와 같은 변경이면 Docker는 site와 live-translate만 남고, site의 `next build`는 이미지 잡 한 번만 한다. pnpm 잡은 약 4분에서 약 2분 10초가 된다. 언어 검사의 lint·type check·test와 Security는 그대로다.

적용 방법:

1. `workflows`에 커밋하고 master로 PR을 만든다.
2. CI가 통과하면 머지한다.
3. `v1`은 master를 직접 가리키지 않는다. master 트리와 같은 promote 커밋을 `v1`에 fast-forward가 되게 올린다. force push는 하지 않는다.
4. 그 다음 master 푸시부터 사설 저장소 CI가 새 규칙을 탄다. ANMC를 포함한 소비자는 `project-ci.yml@v1`만 부른다.

## 유지하는 것

| 대상 | 이유 |
| --- | --- |
| Security | 트리에 변경이 있으면 돈다. 자리를 받으면 ANMC 기준 46초~2분이다 |
| 언어 CI | 바뀐 컴포넌트만 돈다. JVM은 잡을 나누면 같은 호스트에서 더 느려 한 잡으로 묶여 있다 |
| Verify | 앞 잡의 성공만 확인한다. 수 초다 |
| Agent signature (`No agent signature`) | GitHub 호스트에서 3초 안에 커밋 메시지 서명만 본다. 러너 슬롯을 쓰지 않는다 |
| `Checks / OCI`가 건너뛰는 것 | 아티팩트가 없는 저장소다. 러너를 잡지 않는다 |
| 기본 브랜치의 CI 전용 OCI 아티팩트 전체 빌드 | 보관 경로가 리비전 단위라, 그 커밋으로 호스트 구성요소를 설치하려면 그 SHA의 묶음이 있어야 한다. ANMC에는 대상이 없다 |
| 동시 러너 4 | 2026-11-04 측정. 5 이상은 CPU 경합만 커진다 |
| pnpm 저장소를 잡 로컬에 두는 것 | `validate.yml`이 영구 캐시 사용을 거절한다. 공유 캐시 오염과 SSD 쓰기 때문이다 |

`mooner-ade-hub`의 노트만 바꾼 커밋(#54, `internal/hub/notes/changelog.json`)도 Go와 Docker api가 돌았다. 컴포넌트 경로가 저장소 루트(`.`)라서 노트 파일도 서버 변경으로 본다. 잡 종류를 빼는 문제가 아니라 경로가 넓다. 이번 조치 범위 밖이다.

## 하지 않는 것

| 안 | 이유 |
| --- | --- |
| `feat/reuse-dev-image`를 켠다 | dev가 만든 이미지를 master가 승격하려면 gharp가 `gharp-reuse`를 증명해야 한다. gharp에 그 코드가 없다. 워크플로만 켜면 이미지를 새로 만들지도, 넘기지도 않는다. 입력 기본값은 그래서 `false`다 |
| 러너 5개 이상 | 위 측정. 잡이 더 느려진다 |
| pnpm 스토어를 `/cache`로 | 검증 워크플로가 금지한다. 측정한 install는 32초이고, 그 뒤 eslint·tsc가 더 길다 |
| Node 검사를 두 번 설치하지 않게 순서를 바꿈 | 두 번째 install는 1.4초다. 처음 32초를 빼면 검사 직전 install가 그 32초를 그대로 한다 |
| `.next/cache`를 러너 캐시에 복사 | 로그는 캐시가 없다고 했지만, 그 디렉터리를 매 잡 `cp -a` 하면 줄이려던 SSD 쓰기가 다시 난다 |
| Security, Verify, Agent signature 제거 | 자리가 나도 짧고, 서명 검사는 러너를 쓰지 않는다 |

father-games PR `49103954716`, `49104369111`은 2026-12-13 11:28Z부터 `Checks / Contract`가 러너를 받지 못했다. gharp manager 로그에는 이 저장소가 없다. 필요 없는 잡이 돌아서가 아니라, 그 잡을 띄우는 요청이 manager에 들어오지 않은 것이다. 이미지 범위와 `build` 생략으로는 풀리지 않는다.

## 적용 후 확인할 것

1. `gh api repos/Mooner510/workflows/compare/master...v1 --jq '.files|length'`가 0이다.
2. 서비스 일부만 바뀐 master 푸시에서 `Docker <안 바뀐 서비스>` 잡이 생기지 않는다.
3. 바뀐 서비스의 `Docker` 잡은 성공하고, `project deploy <프로젝트>/<그 서비스>`가 그 리비전을 찾는다.
4. 안 바뀐 서비스는 이전 리비전으로 계속 떠 있다.
5. 이미지를 함께 만드는 Node 잡 로그에 `Skip build`가 있고, lint·type check·test는 그대로 성공한다.
