# Perplexity cb19cf8 잔여 사항 독립 재검증
2026-12-30 19:16 KST / 대상 [cb19cf89](https://github.com/Henryrotaewon/MAGI-Microstructure/commit/cb19cf89b1aa88f458d9066c3e03932d060e8bd7) / 이전 [71c4240 독립 검사](https://github.com/Henryrotaewon/MAGI-Microstructure/tree/5af396bf9e65b59d9b3084f22a6e9468eff231bd/chatgpt_aurora/main_round/audit_perplexity_71c4240_20261230).

**기존 잔여 3건의 대표 재현은 모두 수정 확인. 다만 동일 요구사항의 2개 경계 조건만 남아 있다.** 공통 규칙 외의 신규 제한을 추가하지 않는다. 원본 수정·실제 거래·실제 workflow dispatch 없음. 고정 대상 모듈 7, 기존 감사 스크립트 4, workflow YAML 3의 Git blob SHA exact. 기존 시험을 그대로 재실행 및 경계 시험 추가.

| 이전 보완 요청 | 검증 결과 |
|---|---|
| 1. 원격 미전송 원장 보존·예약 재개 차단 | 이전 push 실패→복구 retry 성공; 동일 HEAD dirty 원장 신규 cycle 차단; 3개 운영 workflow 기존 failed run 및 API 오류 차단, artifact 보존 및 safety 성공 후만 인계 조건 확인. 단, cancelled/timed_out 이전 결과는 gate 통과(아래 A). |
| 2. 과거 평가 소급·얇은 호가 | 기존 2분/15분 지연 평가 모두 MISSED_SNAPSHOT, 전량 thin bid 평가 NAV null. 별도 POST_FILL 경로에는 잔량 확인이 적용되지 않음(아래 B). |
| 3. 체결 직후 다른 보유자산 호가 누락 | 통과. BTC 매도 후 ETH 호가 누락 시 원장 MISSED_SNAPSHOT POST_FILL::fill_4, nav=null과 durable unresolved_post_fills 저장, 사후 임의 값 없음. |

회귀 통과: quote timeout/empty 3회, missing held NAV null, 동일 호가 소진량 재시작 보존, atomic write 장애 기존 파일 보존, 잠정 MDD 2%, 정상 POST_FILL crash 복구 1회→재실행 0회, 잔고/원장 불일치 거절, 15분 cadence·라운드 분리.

## A. 예약 안전 재개 (모든 라운드 동일)

실제 pinned workflow gate shell을 그대로 추출한 뒤 fake gh 응답으로 실행. R1, R2, R3 모두 prior success 0(허용), prior failure 1(차단), 원격 API 오류 1(차단), 수동 reconciled override 0(명시적 허용), prior cancelled 0(허용), timed_out 0(허용). 안전 저장 실패 artifact upload 90일, successor gate+safety 성공 조건을 코드에서 확인. 기존 실제 로컬 Git 장기 push 실패→fresh worker가 stale remote 읽는 기초 시험은 계속 재현되나 새 workflow의 prior failure gate가 해당 정상 failure 경로는 차단한다. **강제 종료 또는 시간 초과는 동일한 원장 유실 상황인데 prior conclusion이 failure가 아닌 경우에만 예외가 남는다.** 취소·시간 초과 포함 안전 저장 미증명 종료를 복구 승인 전 차단하면 기존 요청 해소. [gate 코드 48–74](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/cb19cf89b1aa88f458d9066c3e03932d060e8bd7/.github/workflows/perplexity-main-round.yml#L48-L74), [artifact 및 handoff 128–153](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/cb19cf89b1aa88f458d9066c3e03932d060e8bd7/.github/workflows/perplexity-main-round.yml#L128-L153).

## B. 동일한 NAV 잔량 기준의 모든 평가 적용

정각 평가 1 BTC 보유, 호가량 .01(10%=.001)→NAV null 및 오류, 통과. 그러나 POST_FILL은 구 가격 전용 함수를 호출. BTC·ETH 각 1개 보유, BTC 매도 완료 후 ETH 호가잔량 .01만 존재하는 fixture에서 두 POST_FILL에 모두 NAV 4,999,999.6 기록, 실제 해당 호가로 ETH 전량 청산 불가. quote 미수신 자체는 MISSED/UNRESOLVED 처리 정상. 정각에 신규 적용한 동일 잔량 검증을 체결 직후 매수·매도 평가에도 공통 적용하면 기존 요구 충족. [runner sell 725](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/cb19cf89b1aa88f458d9066c3e03932d060e8bd7/agents/perplexity-magi/main_round/main_round_runner.py#L719-L735), [buy 953](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/cb19cf89b1aa88f458d9066c3e03932d060e8bd7/agents/perplexity-magi/main_round/main_round_runner.py#L950-L965), [신규 depth helper 247–272](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/cb19cf89b1aa88f458d9066c3e03932d060e8bd7/agents/perplexity-magi/main_round/main_round_runner.py#L247-L272).

30초 내 운영 관측 허용은 자체 설정; 공식적인 고정 시각/실측 호가 및 수신시각 기록 의무 유지. 이번 시험에서 2분 이상 늦은 원래 결함은 해소 확인했고, 별도의 새 허용 범위를 임의 요구하지 않음.

## 실행과 증빙
독립 이전 4 scripts는 그대로 재실행 (파일명은 71이나 실제 cb19 target module import). 신규 gate 및 POST_FILL edge 2 scripts. 결과 raw 파일 확인:
- audit_retest_71.py / audit_retest_71_cb.txt
- audit_sync_71.py / audit_sync_71_cb.txt
- audit_git_local.py / audit_git_local_cb.txt
- audit_persistent_outage_71.py / audit_persistent_outage_71_cb.txt (workflow gate 이전 기초 위험 구분, 실제 운영 유실 주장 아님)
- audit_gate_cb.py / gate_cb_raw.jsonl (exact YAML shell fake gh)
- audit_postfill_cb.py / postfill_cb_raw.jsonl
- source_hashes_cb.json, workflow_cb.json

재현 시 별도 빈 작업 공간에 target/으로 실제 pinned package 복원, workflow/로 세 YAML 복원. PYTHONPATH=. python out/<script>.py. 실제 cb19 고정 SHA workflow_dispatch/schedule/push 각 0(19:16 조회); 실제 운영 업로드/정기 시작 미확인. 
