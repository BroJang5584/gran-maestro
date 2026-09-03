# `/mst:debug` Session ID 원인 분석

작성일: 2026-08-29  
대상 버전: Gran Maestro 0.65.2

## 결론

`/mst:debug`의 Session ID 오류는 단일한 “세션 검색 실패”라기보다 다음 두 경로가 겹쳐 나타나는 현상이다.

1. Codex에서는 `MST_SESSION_ID`가 hook으로 자동 주입되지 않는다.
2. 각 tool/exec 호출은 별도 subprocess이므로 이전 호출에서 설정한 환경변수가 다음 호출에 남지 않는다.
3. 현재 Windows 환경에서는 SID가 없을 때 실행되는 `session bootstrap` 자체가 디렉터리 FD 저장 로직에서 실패한다.
4. 이 저장 실패가 `invalid_canonical_mst_session_id`로 잘못 분류되어 실제 원인이 Session ID 문제처럼 보인다.

따라서 부모 SID가 정상적으로 상속된 호출은 통과할 수 있지만, 새 debug 세션을 bootstrap해야 하는 호출이나 환경변수 전달이 끊긴 호출에서는 실패한다. 이 조건 차이가 “가끔”이라는 형태를 만든다.

## 1. `/mst:debug`의 Session ID 흐름

debug 스킬은 `identity-required` 세션이다. 부모의 full `MST_SESSION_ID`가 있으면 `session resolve --json`으로 검증하고, 없으면 새 `dbg` root에 대해 다음 bootstrap을 실행한다.

```text
부모 MST_SESSION_ID 존재
  -> session resolve --json
  -> 기존 SID 사용

부모 MST_SESSION_ID 없음
  -> session bootstrap --root-type dbg --json
  -> 새 root/session metadata 생성
  -> 결과 SID를 이후 호출에 전달
```

근거: `skills/debug/SKILL.md`의 session class와 resolve/bootstrap 규칙(65-95행).

## 2. 현재 Windows에서 직접 재현된 bootstrap 실패

현재 실행 환경은 Windows이며 다음 조건이었다.

```text
os.name = nt
Python = 3.14.7
python3 명령 = 없음
python 명령 = C:\Python314\python.exe
```

실제 저장소 루트에서 실행한 명령:

```powershell
python -B scripts/mst.py session bootstrap --root-type dbg --json
```

결과:

```json
{
  "status": "error",
  "code": "invalid_canonical_mst_session_id",
  "message": "cannot open existing canonical base parent: ... [Errno 13] Permission denied",
  "mutation_performed": false
}
```

저장 루틴은 canonical base와 하위 디렉터리를 `os.open(..., os.O_RDONLY, dir_fd=...)` 방식으로 열어 symlink와 경로 이탈을 막는다. 이 방식은 POSIX 디렉터리 FD 모델을 전제로 하며, 현재 Windows Python에서는 기존 디렉터리를 `os.open`으로 열 때 `PermissionError`가 발생한다.

관련 코드:

- `scripts/mst_cmds/session_shards/part_001.py` 326-415행: secure directory-FD persistence
- `scripts/mst_cmds/session_shards/part_002.py` 462-532행: session bootstrap
- `scripts/mst_cmds/session_shards/part_002.py` 449-459행: 예외를 identity 오류 코드로 분류

특히 `_session_identity_error_code()`는 identity 관련 문자열이 아닌 일반 예외도 최종적으로 `invalid_canonical_mst_session_id`로 반환한다. 그러므로 위 `PermissionError`는 사용자에게 SID 형식 오류처럼 표시된다.

이 secure persistence 코드는 0.65.1의 REQ-946 변경에서 도입되었다. 기존 0.58.2의 Windows 호환성 수정은 `fcntl` 파일 잠금 문제를 다룬 것이며, 이번 디렉터리 FD 경로까지 해결한 것은 아니다.

## 3. subprocess 경계에서 SID가 사라지는 문제

`resolve_session_id_identity()`는 다음 canonical source만 권위 있게 사용한다.

```text
MST_SESSION_ID
MST_CONTEXT_JSON.mst_session_id
```

`.gran-maestro/sessions`의 metadata, snapshot, host UUID, PID는 자동 fallback이 아니다.

또한 `ensure_session_id_in_env()`가 설정하는 `os.environ["MST_SESSION_ID"]`는 현재 Python 프로세스에만 적용된다. 부모 Codex 또는 PowerShell 프로세스의 환경을 변경하지 않는다.

debug 스킬도 이 제약을 명시한다.

```text
서로 다른 tool/exec 호출은 별도 subprocess이므로 한 export에 의존하면 안 된다.
모든 별도 mst.py/counter/timestamp/config/state/delegation/dispatch 호출에
full MST_SESSION_ID와 MST_CONTEXT_JSON을 매번 전달해야 한다.
```

실제 재현:

```text
1. session resolve --root-mst-id DBG-998
   -> MST-DBG-998-... SID 생성 성공

2. 다음 subprocess에서 SID 없이 session resolve --json
   -> missing_canonical_mst_session_id

3. 같은 SID를 MST_SESSION_ID로 전달해 session resolve --json
   -> 정상 resolve
```

관련 코드와 문서:

- `scripts/mst_cmds/session_shards/part_002.py` 306-363행: identity resolve와 process-local env 설정
- `skills/debug/SKILL.md` 133-148행: `MST_BOUND_SUBPROCESS` 규칙
- `skills/_shared/session-bootstrap.md` 101-116행: 공통 subprocess 전달 규칙

## 4. Codex에서는 SessionStart hook이 없다

Claude manifest에는 `SessionStart` hook이 등록되어 있지만, Codex manifest는 의도적으로 hookless다.

- `.claude-plugin/plugin.json`: `hooks/hooks.json` 등록
- `.codex-plugin/plugin.json`: `skills`만 등록, `hooks` 없음
- `tests/test_codex_plugin_manifest.py` 72-78행: Codex manifest에 `hooks`가 없어야 한다고 검증

따라서 Claude 경로처럼 SessionStart에서 SID가 항상 준비된다고 가정하면 안 된다. Codex의 fresh invocation, context compaction, native child, 별도 exec에서는 명시적인 SID 상속 또는 bootstrap이 필요하다.

## 5. `python3` 실행 파일 불일치

debug 스킬과 공통 bootstrap 예제는 `python3`를 직접 호출한다.

```bash
python3 {PLUGIN_ROOT}/scripts/mst.py session resolve --json
python3 {PLUGIN_ROOT}/scripts/mst.py session bootstrap --root-type dbg --json
```

현재 Windows PowerShell PATH에는 `python3`가 없고 `python`만 있다. 따라서 문서의 bash 명령을 그대로 실행하면 bootstrap 전에 명령 자체가 실패할 수 있다.

이 문제는 Windows secure persistence 오류와 별개의 선행 실패 요인이다.

## 6. 의도적으로 무시되는 legacy identity

다음 값들은 canonical SID를 대체하지 않는다.

```text
hook payload.session_id
transcript UUID
MST_STATE_PPID
MST_SNAPSHOT_SESSION_ID
owner_session_id
```

`scripts/mst_cmds/env_alias_compat.py`에는 legacy alias를 읽는 호환 함수가 있지만, canonical resolver는 `MST_SESSION_ID`만 권위 있게 읽는다. legacy 값만 들어오면 `legacy_identity_not_canonical_source`로 진단하고 새 세션을 임의 생성하지 않는다.

따라서 Claude host의 UUID를 MST full SID로 기대하는 경우에도 “SID를 못 찾음”처럼 보일 수 있다. 이는 의도된 fail-closed 동작이다.

## 7. 작업 디렉터리별 `.gran-maestro` 분기

`session bootstrap`은 optional command라서 `BASE_DIR`를 설정하지 않고 현재 디렉터리의 `.gran-maestro`를 사용한다.

```python
bootstrap_base = cwd_base_dir()
```

반면 일반 command는 `find_base_dir()`로 현재 디렉터리부터 상위 디렉터리를 검색한다. 서로 다른 tool 호출이 서로 다른 working directory에서 실행되면 다음과 같은 문제가 생길 수 있다.

```text
bootstrap은 child/.gran-maestro에 기록
일반 command는 project/.gran-maestro를 탐색
또는 그 반대
-> 같은 SID가 다른 runtime root에서 not found
```

관련 코드:

- `scripts/mst.py` 151-155행: optional command의 BASE_DIR 처리
- `scripts/mst_cmds/session_shards/part_002.py` 464행: bootstrap base 선택
- `scripts/mst_cmds/_common_shards/part_001.py` 43-55행: ancestor walk
- `scripts/mst_cmds/_common_shards/part_001.py` 88-89행: cwd-only base

Windows bootstrap 오류가 해결된 환경에서도 이 경로는 별도 확인 대상이다.

## 증상별 원인 매핑

| 관찰된 증상 | 가장 가까운 원인 |
|---|---|
| `PermissionError`, `cannot open existing canonical base parent` | Windows secure persistence 실패 |
| `invalid_canonical_mst_session_id`와 PermissionError가 함께 표시됨 | 저장소 오류가 identity 오류로 잘못 분류됨 |
| `missing_canonical_mst_session_id` | 해당 subprocess에 SID/context가 전달되지 않음 |
| `MST_SESSION_ID could not be resolved` | resolver가 env/context에서 SID를 얻지 못함 |
| `legacy_identity_not_canonical_source` | UUID/PPID/snapshot 등 legacy 값만 전달됨 |
| `mst_session_id_mismatch` 또는 `canonical_identity_conflict` | env SID와 context SID가 다름 |
| 유효한 SID인데 `not found` | working directory 또는 `.gran-maestro` root 불일치 가능성 |

## 최종 확정 수준

- Windows bootstrap 저장 실패: 현재 환경에서 직접 재현된 확정 사실
- subprocess 간 environment loss: 별도 subprocess 재현으로 확인된 확정 메커니즘
- 사용자가 실제로 본 단일 오류가 위 두 경로 중 어느 쪽인지: 당시 runtime log가 없어 100% 단정할 수 없음
- Codex plugin projection/source drift: 확인되지 않음. 현재 projection은 source와 일치함

이번 분석에서는 source, projection, hook, manifest를 수정하지 않았다.
