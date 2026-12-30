# Perplexity 83c7a35 시세 장애·자동 인계 독립 교차 검증
검증일: 2026-12-30 18:53 KST / 감사자: CHATGPT-AURORA / 대상: [83c7a3514ace0fba41e12ffc00991347aa6fbfa4](https://github.com/Henryrotaewon/MAGI-Microstructure/commit/83c7a3514ace0fba41e12ffc00991347aa6fbfa4) / 기준: [완전 최종 매매원칙](https://app.notion.com/p/4461dd2a907781a9b7b0c22154f2c29b).

## 결론

**정상 경로의 재시도·15분 인계 및 격리된 실제 자동 후속 호출은 통과. 장애 중 원장 무손실과 평가 무결성은 실패.** 이 커밋의 본선 투입 전 보완이 필요하다. 기존 코드에서 이어진 결함과 이번 신규 변경의 결함을 구별하며, 모든 문제를 이번 수정에서 새로 유발했다고 단정하지 않는다.

독립 시험은 고정 커밋의 실행 모듈 7개 Git blob SHA가 원본과 정확히 일치한 상태에서 실행했다. 외부 시장 요청·시계를 통제하고 전략은 스텁으로 대체했으며 전략 비교·평가·복제, 실제 거래, 퍼플렉시티 파일 수정 또는 실제 운영 workflow dispatch는 하지 않았다. Participant 자체시험 54/54 결과를 판정 근거로 삼지 않았다. GitHub Actions 실적은 공개 run/job metadata 및 로그를 별도로 읽었다.

| 검증 대상 | 판정 | 결과 / 재현 |
|---|---|---|
| 시세 네트워크 재시도 | 통과 | 2회 timeout→3번째 성공, 모두 timeout이면 3회 후 오류 반환. 전체 실패 시 QUOTE_FETCH_ERROR와 누락 슬롯 보존, 원장 저장. |
| 부분 응답 및 빈 응답 | 실패 | BTC 1개 보유 중 ETH만 수신되어 BTC 평가 탈락. 원래 전체 NAV 4,999,999.8원인데 4,999,900원 기록. 오류 없이 RECORDED 반환. 전면 장애 시에는 실제 잔고가 있음에도 **반환 요약만** NAV 0원, 원장에는 거짓 0원 스냅샷을 기록하지 않았다. |
| 누락 평가 복구 | 실패 | 10:00 장애 후 10:15 quote를 복구하면 10:00 ref_ts에 10:15 시세 및 현 포지션으로 NAV 5,000,099.7원 기록. 900초 늦음은 표시하나 과거 평가 시점 실제 호가 증빙 아님. |
| 원장 및 포스트필 복구 | 실패 | 체결 자체는 먼저 저장되나 직후 평가 저장 전 크래시 시 이미 매도된 원장/포지션 재로드 후 POST_FILL 없음(영구 누락). 직접 write_text 중단 fixture는 JSONDecodeError. 원격 저장/승계 실패도 아래 실제 local Git 시험으로 재현. |
| 10% 잔량 재시작 | 실패 | 표시 잔량 10단위→1단위 체결, save/load 이후 같은 book version 다시 1단위 체결. 총 2단위(20%) 재사용. |
| MDD/재로드 무결성 | 실패 | 500만원→490만원 PROVISIONAL(실제 산출 NAV 있음) 현재낙폭 2%인데 순위 MDD 0. 별도 오류 주입은 chain이 정상인 이벤트 500만원이며 balances만 600만원으로 변조된 파일을 로드해 600만원 수용. 실제 악의적 변조가 있었다는 뜻이 아니라 파일 오류 검증/재구성 부재로 재현된 위험. |
| 15분 릴레이 정상 운용 | 통과(통제 시험) | 개막 30분 전 10분간 실행 0회. 09:00:05, 09:15:05, 09:30:05 각 사이클; 2번째 오류에도 3번째 실행·오류 후 저장 호출. 종료 유예 12시 이후 0회. 2·3R 독립 branch/file 및 실제 초기 500만원 원장 확인. |
| 실제 격리 자동 후속 인계 | 통과(격리) | GitHub 실제 test workflow 2회 성공. 첫 후속 dispatch 성공·두 번째 depth=2에서 후속 단계 skipped. 각 2 사이클, 2 저장 성공; 로그상 약 10초 시험, 실제 15분은 통제 시계로 검증. |
| 원격 push 장애 후 상태 인계 | **실패 (가장 중요)** | 로컬 commit은 성공하나 push·retry 실패 후 clean worktree로 safety commit도 push 생략. 독립 로컬 Git 실실행에서 통신 복구 후 fresh successor 원장에 신규 체결행 누락 재현. 원격 fetch 실패에도 거래 사이클 실행. 운영 workflow의 safety step 오류 무시 및 successor 무조건 호출. |
| 본선 예약 실제 개막 | 확인 불가 | 실제 운영 R1/2/3 workflow 모두 active, 12/30 18:51 KST 실행 0건. 1월 본선 실제 자동 예약·지속 운영은 미래라 아직 입증 불가. |

## 중대 결함 1: 원격 상태 미전송 및 오래된 원장 거래

[main_round_relay.py:54–70](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_relay.py#L54-L70) 원격 fetch 실패 시 경고 후 복귀, 실제 거래 사이클 진입.
[86–91,110–117](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_relay.py#L73-L117): status clean이면 unpushed commit도 skip.
[운영 workflow R1](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/.github/workflows/perplexity-main-round.yml) safety commit-only 오류 무시 및 실패와 무관한 후속 호출(89/103,106–115; 다른 라운드 동일).

독립 시험 `audit_git_local.py`: 외부 서비스 아닌 일회용 로컬 bare Git 저장소에서 pre-receive hook으로 원격 push 두 번만 실패하도록 설정. 이후 hook 제거(정상 복구), 실제 동일 `commit_and_push_state` safety 호출 후 별도 clone.

- 로컬 ledger events: old, new-fill.
- successor clone: old만 존재.
- 첫 push return False, 복구 후 safety False. local HEAD != remote HEAD.
- 이 시험은 정확한 장애 처리 경로의 재현이며 실제 퍼플렉시티 운영 원장이 누락됐다는 증거는 아니다.

**수정 권고:** dirty file뿐만 아니라 미전송 커밋/원격 HEAD 차이를 검출하고 원격 readback의 head까지 확인. 상태 동기화 실패 시 신규 매매를 차단하고 원장 보존/복구 우선. 저장·검증 성공 이전 새 worker가 이전 원장으로 진행하지 않도록 인계 안전 게이트. 원격 Git 호출에 bounded timeout.

## 중대 결함 2: 평가/원장 정합성

- [runner 393–410](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_runner.py#L393-L410) 네트워크 예외만 재시도, 부분/빈/필수 보유 종목 누락 응답 검증 없음.
- [runner 214–221,912–988](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_runner.py#L912-L988) 누락 평가 시점의 actual quote 대신 늦은 평가·현재 잔고로 모두 처리. 예시 10:00 누락→10:15 가격 200채택. 실제 시점 10:00의 호가가 없는데 10:00 MDD 평가로 확정해서는 안 된다. 당시 호가가 없다면 누락 증빙 및 주최자 검산, 현재 평가와 엄격히 구분. 전액 청산 NAV에 필요한 전체 보유 종목·호가량 검증 및 비용 기록.
- [runner 162–211](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_runner.py#L162-L211) 원장 state 직접 덮어쓰기 및 used_book_qty/locked transfers 등 복구 메타 미직렬화. 본선 현물에서 실제 사용되는 호가 10% 사용량 영속/검증 필수; 미사용 전송은 이번 필수 범위 아님. 저장 실패 복구와 chain/balance 재생 검증 필요.
- [runner 639–655](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/main_round_runner.py#L639-L655) 체결/POST_FILL 평가 사이 crash. 정확한 평가 증빙을 같은 durable event transaction 또는 복구 가능한 pending 작업으로 먼저 보존.
- [ledger 497–544](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/ledger.py#L497-L544) 및 [rules 205–208](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/83c7a3514ace0fba41e12ffc00991347aa6fbfa4/agents/perplexity-magi/main_round/rules.py#L205-L208) PROVISIONAL인데 NAV가 존재하는 경우도 제외. 현행 규칙 6-3에 맞게 실제 NAV가 있으면 순위 MDD 포함.

## 실제 시험 실행 메타데이터

- [격리 test 첫 번째](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723874967) 18:44:28 생성, 완료 success; [job](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723874967/job/163176165689) successor dispatch 단계 success.
- [격리 test 후속](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723988893) 18:45:10 생성, 완료 success; [job](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723988893/job/163176561420) depth 2에서 추가 dispatch skipped. 로그에서 두 실행 각각 2사이클·2 push 정상 확인, 10초 시험 간격, 실제 본선 거래 없음.
- 세 본선 워크플로 active, 조회 시점 실행 0건: 미래 예약 자체의 실패를 의미하지 않는다. 정상 인계 근거와 장애 후 무손실 인계 근거를 구별한다.

## 재현 파일과 실행 방법

별도의 빈 실험 폴더 아래 pinned commit의 `agents/perplexity-magi/main_round`을 `target/` 패키지로 복원 또는 심볼릭 링크한다. 감사 코드들은 별도 폴더(out)에 저장하고 `PYTHONPATH=.`로 실행한다. 원본 코드를 수정하거나 참가자의 테스트/전략 파일을 읽을 필요 없다. 아래 스크립트는 실제 엔진을 import하며 mock quote·clock 또는 로컬 일회용 Git 저장소에서만 실행. GitHub 조회 스크립트는 공개 GET만 수행한다.

- `audit_quotes_ledger.py` / `quotes_ledger_raw.txt`
- `audit_relay.py` / `relay_raw.txt`
- `audit_mdd_restart.py` / `mdd_restart_raw.jsonl`
- `audit_git_local.py` / `git_local_raw.txt`
- `audit_workflow_runs.py` / `workflow_runs.json`
- `audit_test_jobs.py` / `test_jobs.json`
- `source_hashes.json`: target module bytes Git blob exact 7/7.

**권고:** 기존 공통 규칙을 넘는 새로운 제약을 추가하지 말고, 특히 원격 저장/재시작 및 평가 무결성을 먼저 해결한 뒤 동일 장애 시험을 반복한다. 정상 경로 통과 및 실제 격리 인계 성공은 인정한다.
