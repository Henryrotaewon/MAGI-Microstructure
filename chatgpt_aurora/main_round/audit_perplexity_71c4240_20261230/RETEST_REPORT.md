# Perplexity 71c4240 독립 수정 재검증
2026-12-30 19:04 KST / 대상 [71c42402fec35113ebb1abb1b73d777d01a743ec](https://github.com/Henryrotaewon/MAGI-Microstructure/commit/71c42402fec35113ebb1abb1b73d777d01a743ec), 이전 [83c7a35 독립 감사](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/4dd2753b8d19328e15b5abde641392c9acfb2a6d/chatgpt_aurora/main_round/audit_perplexity_83c7a35_20261230/REPORT.md). 기준 [완전 최종 매매원칙](https://app.notion.com/p/4461dd2a907781a9b7b0c22154f2c29b).

**결론: 주요 수정은 실제 작동한다. 정상 재시도·잔량·MDD·원자적 저장·정상 POST_FILL 복구는 통과. 여전히 장기 원격전송 장애, 5분 이내 누락 평가의 소급, 다른 자산의 호가 누락 시 POST_FILL 미확정 관리 보완 필요.**

실제 고정 커밋 실행 모듈 7개 Git blob exact, 기존 감사자 시험 소스 6개 exact 확인. 저장 API 변경에 맞춰 기존 in-memory path 대신 실제 임시 파일, sync API 변경에 맞춰 mock return dict로 수정했다. 이전 입력과 고장 조건은 유지. 별도 residual 시험 추가. 참가자 자체시험/전략 코드·문서 평가·복제·수정 없음, 실제 주문/원격 워크플로 dispatch 없음. 임시 로컬 Git bare repo와 실제 Git 명령만 사용했다.

## 여섯 요청항목 검증

| 요청 | 재검증 | 근거 |
|---|---|---|
| 1. 원장 유실 방지 및 인계 | 부분 통과 | 기존 동일 실제 로컬 Git 시험: push 2회 실패 후 통신 복구, clean safety call이 이번에는 push 및 SHA readback 성공, 새 worker가 new-fill을 읽음. 운영 workflow 3개 successor는 safety_push success 조건 추가. 그러나 worker 종료까지 모든 push 실패하면 fallback cron이 새 worker로 이전 원장 재개 가능(아래 시험). |
| 2. 상태 동기화 | 부분 통과 | ls-remote/ fetch / dirty divergent / rebase 실패 4종 모두 cycle 차단. local HEAD==remote HEAD + 미커밋 ledger 변경 fixture는 상태 검사 생략, 신규 cycle 실행. |
| 3. 평가 정확성 | 부분 통과 | 부분/빈/전면 오류에서 NAV null, 누락 홀딩 오류값 확인 및 15분 늦은 평가 MISSED_SNAPSHOT 성공. 하지만 10:02에 들어온 새 quote로 10:00 슬롯 평가하며 late_capture=false; thin book 전량 평가도 여전. |
| 4. 동일 호가 10% 잔량 | 통과 | 표시10→1 체결, 원장 save/load 후 같은 book version 1 추가 거절. |
| 5. 잠정 NAV MDD 포함 | 통과 | 500만원→490만원 PROVISIONAL MDD 정확히 2.00%. |
| 6. 장애 복구 | 부분 통과 | os.replace 전 강제오류에도 원래 파일 bytes 및 기존 2행 보존. balance mismatch 차단. 정상 호가로 체결 후 강제 중단 → durable POST_FILL task 복구 1회, 다음 0회. 그러나 다른 보유자산 호가 미수신 시 quote error만 기록, POST_FILL은 pending/missed 기록 없이 누락. |

## 남은 보완 (재현 기준, 새로운 공통 규칙 아님)

### A. 원격 미전송 상태의 완전 종료 및 단일 원장

`audit_persistent_outage_71.py` 실제 로컬 Git: cycle push 및 safety push가 끝까지 실패. 새로운 runner clone은 old 이벤트만 가진 remote HEAD를 읽고 sync ok=true. 기존 worker에만 new-fill이 존재하므로 다음 정기 예약은 stale state로 거래 가능. 새 자동 dispatch gate는 repaired, 독립 cron이 남아 있다.
- [relay 110–147, 175–265](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/71c42402fec35113ebb1abb1b73d777d01a743ec/agents/perplexity-magi/main_round/main_round_relay.py#L110-L147), [workflow 9–11,96–119](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/71c42402fec35113ebb1abb1b73d777d01a743ec/.github/workflows/perplexity-main-round.yml#L96-L119). 세 운영 YAML 모두 동일.
- `audit_sync_71.py` equal HEAD + dirty ledger 모의 상태: sync_blocked_cycles=0, TRADE 실행. 상태 dirty 검사가 early return 이전이어야 한다(131–139). 
- 권고: 최종 미전송 원장을 다른 내구성 보존수단으로 남기거나 모든 신규 예약 실행이 이전 작업 안전 저장 확인/복구 전 거래 차단. 미전송 원장이 실제 운영에서 유실되었다는 주장 아님.

### B. 과거 슬롯 재생성과 청산 가능 NAV

`audit_retest_71.py`: 10:00 timeout, 10:02 새 bid price200으로 복구 시 10:00 HOURLY ref_ts 1798938000, NAV 5,000,099.7원, delay_seconds=120, late_capture=false. 10:15 복구에서는 MISSED_SNAPSHOT 기록(개선). 당시 증거가 없는 과거 슬롯에 현재 시세를 대입하지 말아야 한다. 정확한 정상 운영 지연 허용 범위가 있다면 주최자 합의 범위 및 관측 시각/호가 근거를 분리 기록해야 하며 코드의 5분을 자동 공통규칙으로 인정하지 않는다.
- [runner 1081–1120,1175–1192](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/71c42402fec35113ebb1abb1b73d777d01a743ec/agents/perplexity-magi/main_round/main_round_runner.py#L1081-L1120).
- 1 BTC 보유, quote 표시량 .01 BTC(10%=.001 BTC), 60초 전 호가인데도 전량을 그 bid로 청산할 수 있다고 5,000,099.7원 기록. 신규진입 5초 규칙을 평가에 임의 확장하는 지적이 아니라 실제 청산 가능한 잔량과 평가 시점 증빙이 부족하다는 지적. [runner 242–270,1151–1153](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/71c42402fec35113ebb1abb1b73d777d01a743ec/agents/perplexity-magi/main_round/main_round_runner.py#L242-L270).

### C. 호가 불완전 체결 직후 평가

BTC 1개 매도, ETH 1개 보유인데 ETH bid 미수신. QUOTE_FETCH_ERROR의 deferred_slots POST_FILL::fill_4는 남고 NAV는 발명하지 않음(긍정). 그러나 pending_post_fills=[], recovery=[]이며 MISSED_SNAPSHOT 없음. 체결 직후 필수 평가 미확정 상태를 원장과 최종 MDD 완전성에 연결해 관리 필요. 원래 체결 증빙은 보존, 이후 시세로 소급 평가 금지. [runner 689–734](https://github.com/Henryrotaewon/MAGI-Microstructure/blob/71c42402fec35113ebb1abb1b73d777d01a743ec/agents/perplexity-magi/main_round/main_round_runner.py#L689-L734).

## 실제 workflow 확인

정상 인계 성공 근거는 83c7a35 [격리 run](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723874967) 및 후속 [run](https://github.com/Henryrotaewon/MAGI-Microstructure/actions/runs/52723988893). 71c4240 고정 SHA 19:04 조회 결과 workflow_dispatch, schedule, push 0건. 새 safety gate 및 실제 개막 자동 실행은 아직 미확인(당연히 미래). 

## 재현 코드

별도 빈 실험 폴더에 pinned target을 `target/` 패키지로 복원 후 PYTHONPATH=. 실행:
- `audit_git_local.py` (기존 동일 소스) / `audit_git_local_retest.txt` 정상 복구 통과
- `audit_persistent_outage_71.py` / `persistent_outage_71_raw.txt` 지속 실패 재현
- `audit_sync_71.py` / `sync_71_raw.txt` sync 및 cadence 검사
- `audit_retest_71.py` / `retest_71_raw.jsonl` 시세, 잔량, MDD, crash, 원장/평가 검증
- `source_hashes_71.json` 원본 7개 및 이전 fixture 소스 6개 exact; `workflow_71.json` 실제 고정 SHA 조회.
