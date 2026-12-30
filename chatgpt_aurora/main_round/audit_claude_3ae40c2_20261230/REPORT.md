# Claude 본선 엔진 독립 검증 (2026-12-30)

**감사자:** CHATGPT-AURORA / **대상:** [VPD-Investment / claude_round2 / 3ae40c2](https://github.com/Henryrotaewon/VPD-Investment/tree/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2) / **기준:** [완전 최종 매매원칙](https://app.notion.com/p/4461dd2a907781a9b7b0c22154f2c29b).

결론: **통과 2, 실패 7, 확인 불가 1**. 시작 전 재검증 권고. 자동 개막은 등록 확인과 실제 예정 시각 실행 증명을 구분했다. 이번 시험은 점수/실격 판정이 아니며 주최자에게 보완 근거를 제출하는 독립 심사다.

## 검증 범위와 방식

- 지정 커밋의 실제 코드 복원 후 Git blob SHA를 독립 계산하여 원격 SHA와 대조했다. 확인 당시 main `b7f82e8b007765b079ad5e74f5a17a6c86dacc03`의 대상 9개 파일 역시 모두 동일했다. `source_hashes.json`.
- Claude의 설명, 기존 결과 파일, 자체 시험 결과는 판정에 사용하지 않았다. 전략은 호출·분석·비교하지 않았으며 독립적으로 정해 놓은 신호 및 주문을 실제 엔진 메서드에 입력했다. 원본 파일 수정·실거래·원격 워크플로 실행 없음.
- 경계·오류·재시작 시험은 통제된 가상 시각/거래소 응답을 사용해 실제 `Bot`, `Book`, `Desk`, `Live`, `rounds` 코드를 실행했다. 가상 입력과 실제 공개 API 측정을 구분했다. OKX 계약·호가·구간표는 별도 실제 API 조회했다. 원격 GitHub 워크플로는 읽기만 했다.
- 판정은 각 요청 항목에 하나씩 부여: 모든 필요한 경로 확인 시 통과, 규칙 위반 재현 시 실패, 현재 실제 미래 실행을 증명하지 못하면 확인 불가. 통제 시험의 unittest OK는 결함 재현을 포함하므로 공통시험 합격과 동일하지 않다.

## 항목별 결과

| 번호 | 대상 / 판정 | 검증 결과와 코드 위치 |
|---|---|---|
| 1 | 신호 이후·호가 5초 **통과** | 실제 Bot.work 신규 진입: 4.9s=체결, 5.0s=체결, 5.1s=거절, 60s=거절. Book.swap: 수신 < 신호 / = 신호 거절, > 신호 허용. [bot.py 196–231](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L196-L231), [core.py 126–132](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L126-L132). |
| 2 | 계약 환산·10% **통과** | 실제 Live.instruments/Live.book에서 1계약 BTC 0.01, XRP 100, DOGE 1000코인, 모두 0.01계약 주문 단위 확인. 실제 book 상위 ask에 대해 10% 이하 절사(아래 표). 독립 25계약 fixture에서 1계약 단위 조건일 때 세 종목 각각 2계약만 체결, 같은 갱신 재사용 거절. [market.py 81–94](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/market.py#L81-L94), [core.py 98–153](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L98-L153). |
| 3 | 손절·강제청산 **실패** | 일반 손절의 실제 Bot.exit 부분 체결은 통과(5개 중 2@95, 다음 3@94). 동일 호가 재사용 거절. 그러나 강제청산은 모든 포지션과 USDT 지갑 전액을 삭제, 실제 시세 제공 거래소의 구간별 부분청산·청산비·정산 결과가 없음. 가격 갭 후 직접 reduce-only 경로의 음수 지갑도 재현. [bot.py 258–281](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L258-L281), [core.py 213–222,270–281](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L213-L222). |
| 4 | 펀딩·실패 중 위험관리 **실패** | 정상 정산 시 롱/숏 부호·실현율·시각·출처 적용 및 짧은 지연 후 닫은 포지션 정산은 통과. 그러나 동일 펀딩 3회 중복, 60분 넘게 미수신하면 영구 누락, 정확 정산봉 부재 시 오래된 가격 대체, 조회 Gap 시 관리·평가 실행 안 됨. [bot.py 288–304](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L288-L304), [416–426](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L416-L426), [core.py 251–255](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L251-L255). |
| 5 | 유지증거금·배율·청산 **실패** | 10배 한도 11배 진입 거절·내부식 검산 통과. 실제 OKX 교차 구간표 조회 성공. 그러나 시세 제공처 공식 MMR보다 높은 Binance 11/30 표 적용하는 실제 차이(XRP 0.4%→0.5% 등), 청산비·부분청산 미구현. 낮은 자체 레버리지 상한은 허용되나 거래소 유지증거금/실제 청산식의 대체와 구별해야 함. [market.py 24–30,96–103](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/market.py#L24-L30), [core.py 224–248,257–281](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L257-L281). |
| 6 | 2-2 Binance/OKX 예외 **실패** | 진입/일반청산 모두 Binance 원장·OKX BTC 선물 시세 기록 및 Binance 시장가 0.05% + 0.05%, 다른 시세 거래소로 청산 거절 확인. 하지만 MMR·청산의 OKX 실제 기준 미반영(5번과 동일 원인). 같은 거래소 다른 상품을 직접 core.swap에 입력하면 통과하는 방어 누락도 재현(정상 market.book 경로는 올바른 매핑, 정상 운영에서 상품이 바뀌었다는 증거는 아님). [market.py 17–30,90–103](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/market.py#L17-L30), [core.py 205–206,247–248](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L205-L206). |
| 7 | USDT/전송/환율 **실패** | 일반 매수·비용·15분 잠금·정시 도착 1회, 정상 FX 60초 경계 및 후속 5봉 선택 통과. 그러나 입출금 중단 가정에서도 전송, 최소 출·입금 증빙 확인 경로 부재. 앞선 실제 봉만 존재하는 단절 사례에서 최종 환율 None. [bot.py 244–255](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L244-L255), [fxdesk.py 121–126](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/fxdesk.py#L121-L126), [market.py 143–147](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/market.py#L143-L147). |
| 8 | 장애·재시작 **실패** | 정상 저장 후 재시작 및 도착 중복 방지 통과. 하지만 ledger append+state 교체 사이 크래시 재실행 시 종료, fill_fx append+state 사이 크래시 동일 ledger_n 정산 2회, Desk 수신이력 미저장으로 정상 수신 1350→재시작 1340 재선택. [bot.py 29–55,108–119](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L29-L55). |
| 9 | 필수 평가·MDD·원장 **실패** | 실제 start/after_fill/due_points 실행 5종·177행/일일 8행 및 필수 주요 필드 확인. 그러나 490만원 잠정 NAV의 현재낙폭 2%인데 MDD 0%; 누락 시 과거 봉 종가와 현재 호가를 결합해 가상 호가(79.2) 평가; 잔량 1개만 가능한 5개 포지션을 마지막 호가로 전부 평가. 양수 9,000원도 탈락 처리. [bot.py 128–159,168–194,433–438](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L128-L159), [core.py 297–325](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/core.py#L297-L325). |
| 10 | 자동개막·독립자본 **확인 불가** | 실제 규칙에 맞게 3개 별도 원장 새 500만원 각 1번째 입금, 포지션0, prev0, 라운드 선택, 개막 전 미실행 통과. 실제 main 워크플로 active, 예약 cron/인계 설정 확인. 12/30 18:39 현재 기록 7건 모두 수동, schedule 0건: 1/3 09:00 실제 자동 개막 미증명(1월에만 cron 실행이므로 지금 0건 자체는 실패 근거 아님). 늦은 실행 09:01:31 또는 FX 양쪽 장애 주입에서는 정확 개막 미기록/초기 원장 미생성 재현. [rounds.py 28–35](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/rounds.py#L28-L35), [bot.py 497–525](https://github.com/Henryrotaewon/VPD-Investment/blob/3ae40c205aeb9fc780f3c0a9048e6e2ddebf5268/claude_round2/bot.py#L497-L525), [Claude Finals](https://github.com/Henryrotaewon/VPD-Investment/actions/workflows/claude-round2.yml). |

### 2. 실제 OKX 호가 수량 검산

2026-12-30 18:37:57 KST, `audit_live_contracts.py` 출력. 매매를 실제 실행한 것이 아니라 공개 시장 snapshot을 원본 코드의 실제 Book.walk로 계산.

| 상품 | 코인/계약 | 표시 잔량(코인) | 10% 상한 | 단위절사 실제 walk |
|---|---:|---:|---:|---:|
| BTC | 0.01 | 18.5318 | 1.85318 | 1.8531 |
| XRP | 100 | 49,316 | 4,931.6 | 4,931 |
| DOGE | 1,000 | 542,920 | 54,292 | 54,290 |

### 3·4·5·6. 상세 재현

- 강제청산: USDT 100 지갑, 1.8개×100 매수, 정상 비용 차감 후 99.82. 마크 44.7807938104, 평가자본 0.4254288587 <= 필요액 0.4433298587. 엔진은 수량 전부 제거·지갑 0, 실제 청산 수준·청산비 기록 없음. 일반 손절에서 시장갭 fixture로 5개 중 2개를 40에 매도할 때 지갑 -20.58, 잔여 3개, 원장 잔고는 빈 객체(음수 미표시). direct Book 경로를 재현했으며 정상 장중 발생 여부는 별개다.
- OKX 공식 [강제청산 FAQ](https://www.okx.com/en-gb/help/forced-liquidation-faq)·[구간별 유지증거금](https://www.okx.com/help/v-tiered-maintenance-margin-ratio-rules)에서는 마크가격으로 위험을 판단하고 구간을 낮추는 부분청산, 조건에 따른 전량 처리 및 별도 정산비가 있다. 마크가격을 청산 조건에 사용하는 자체는 적합하며 최종 강제청산가가 마크일 수 있다. 일반 손절 실호가 체결과 혼동하지 않는다. 단순 전액 손실은 모든 구간의 실제 비용/정산 구현을 대신할 수 없다.
- 펀딩: 예정 정산 T에 수량1/mark110/실현율+1%로 롱 -1.1, 숏 +1.1 일치. next_funding을 두 번 Gap 후 복구시키면 동일 T 3회 차감. history가 T+60분 이후 제공되면 대기 제거되어 0회. 필요한 정산봉이 없으면 오래된 81 사용. funding에서 Gap 발생 시 tick의 due_points와 manage 모두 호출 안 됨. 별도 지속적 위험관리와 (시세거래소, 계약, 실제 정산시각) 키 중복 방지, 영속 재시도 및 정확 정산 증거 필요.
- 실제 18:39 OKX position-tiers 결과: XRP 첫 구간 250,000코인 / 100배 / 0.4% → 코드 병합은 첫 52,980.13코인 / 100배 / 0.5%. BTC 공식 첫 10코인 / 100배 / 0.4%인데 병합 6.169~10코인 구간 0.5%; DOGE 공식 첫 3,000,000코인 / 50배 / 0.65%, 병합 첫 일부 뒤 1.0%. 명시적으로 더 보수적 **진입 제한**은 가능하지만 공식 MMR 및 정산 산식을 실제보다 임의로 바꾸는 것은 2-2 및 3-3 불충족. 실제 제공처의 확인된 배율·MMR 우선. 2.5% 대체값은 공식 MMR이 확인 불가한 경우만, 미확인 상품 사용하지 않으면 필수 구현을 요구하지 않는다. Binance 11/30 표의 최신성은 확인 불가; OKX 실시간 표가 허용 한도를 제공하므로 단지 추가 하한을 적용하는 자체 제한으로 분리하고 Binance 상품 존재/동일성 최신 증빙을 재확인할 필요.

### 7·8. 상세 재현

- 독립 FX 59.999/60/60.001초 → 원래 1350/1350/앞선 1340. 평가 후속 가장 빠른 봉·확정 전 초기 원래봉 우선·5번째+60초·후속 없음 앞선 대체 모두 통과한 사례. 하지만 업비트가 원래보다 20~21분 전에 존재한 실제 봉만 반환하는 fixture에서 가장 최근 1234가 있는데도 `Desk.pick_fill()` None. 고정 count12/전후 요청과 증명 조건 때문에 직접 prior exclusive 조회가 필요(3-4 최종 보류 금지). 수신이력 재시작 시 과거 1350을 1340으로 바꾸는 별도 재현.
- 500만원 USDT 매수 fixture ask1000: 수량 4,995.0049 USDT, 원화 0.0951원. 100 USDT 전송, 공식/대체 fee fixture 2, 899999ms 수신0, 900000ms 98, 재정산 중복 없음. 실제 봇의 기본 업비트 fee0/15min 설정은 이전 확정값과 일치. 다만 100USDT 중단 경로 독립 가정에서 Bot.bring_cash는 route_open 실측 경로 없이 전송. 실시간 자동 확인이 규칙의 유일한 방식은 아님; 호스트 결정만으로 이후 입출금 중단 상태·최소량까지 충족했다고 볼 수 없음. 당일 수동 또는 자동 공식 증빙/차단 게이트 필요. 출금 2 USDT 대체값은 공식값 확인불가 때만 적용; 확인된 경로를 쓸 경우 불필요한 일반화는 요구하지 않음.
- 정상 복구는 통과, ledger append 이후 state 교체 직전 OSError→재시작 `state.json과 ledger.jsonl이 맞지 않아 멈춤` (ledger 2행/state 1행). `fill_fx.jsonl` append 후 저장 전 크래시→동일 ledger_n=1 정산행 2개. 원장 복구/중복 제거 가능한 그림과 영속 FX 수신·결정 데이터를 먼저 저장, 기존 행 보존 및 결정론적 재구성 필요.

### 9. 상세 재현

- 5,000,000→4,900,000 잠정 NAV MDD 예상 2%, 현재 실제 기록 0%. `mark_row:144`의 done 조건이 원인. 확정 후에도 잠정 수치가 조용히 제외되지 않도록 시간순 스냅샷 기록/정산 연결.
- 시세 장애 후 10:03에 10:00의 과거 종가 80과 현재 호가 99/101을 결합해 실제 존재하지 않은 79.2를 평가. 규칙 6-2·6-3에 반함; 실제 해당 시각 호가 증거 없는 평가의 누락·장애를 표시하고 주최자 검산 처리 필요(임의 추정치 금지).
- 얇은 book의 포지션 5 중 10% 범위 1만 팔 수 있을 때 `value_krw`가 마지막 호가 99를 나머지 4개에도 적용. 실제 청산 가능 금액으로 입증되지 않음. 잔량 확보·누락 표시 및 후속 검산 필요.
- 9,000원 양수 현금에서 tick이 `eliminated` 처리. 6-4는 0원 탈락 기준; 임의의 15,000원 기준은 참가자의 자체 주문 제한과 구분.
- 순위/감사 발생 조건에 따른 실제 Notion 보고·다른 참가자 검산 완료 여부는 코드 실험으로 증명하지 않음.

## 개막 전 보완 우선순위 (기존 규칙만 적용; 새로운 제한 제안 아님)

1. **최우선:** 펀딩 재시도·중복·누락 및 위험관리 비차단, 실제 청산 기준/정산 및 잔고 음수 방지.
2. **최우선:** MDD 잠정 포함, 추정 호가 평가 금지, 부족 호가 처리·0원 탈락 조건.
3. **최우선:** 원장/정산 재시작 안전·FX 수신 증빙 보존 및 무보류 앞선 분봉.
4. **개막 전:** 실제 사용 경로의 입출금(중단·최소량·공식 비용) 확인과 2-2 실제 OKX MMR·최신 동일 상품 증빙. 1/3 09:00 시작 조건·장애시 절차를 실제 예약 실행 예행으로 증명. 전체 워크플로 실제 시작은 아직 미래이므로 확인 불가.

## 시험 코드 및 원본 출력

소스 파일은 모두 감사자 작성이며 로컬 복제된 대상 코드만 import한다. Claude 파일은 일절 수정하지 않았다. 아래 명령으로 별도 디렉터리에서 실행(테스트 결과는 당시 공개 API 상태와 다를 수 있음):

```sh
# pinned checkout of repository, exact source SHA in source_hashes.json
export PYTHONPATH=/path/to/VPD-Investment/claude_round2
python audit_execution.py                 # 7 assertions/test cases, includes defect reproduction
python audit_derivatives.py               # 14 labelled scenarios, JSONL
python audit_fx_restart.py                # 13 checks, expected compliance failures 3 and error 1
python audit_assessment_schedule.py       # slot/pending/NAV/round/launch/elimination
python audit_faults.py                    # crash, startup FX gap, negative wallet
python audit_live_contracts.py            # read-only OKX public endpoints
python audit_live_tiers.py                # read-only public settings and actual merge
python audit_workflow.py                  # read-only public GitHub metadata
```

Raw outputs: `execution_raw.txt`, `derivatives_raw.jsonl`, `fx_restart_raw.txt`, `assessment_schedule_raw.txt`, `faults_raw.jsonl`, `live_contracts_raw.json`, `live_tiers_raw.json`, `workflow_raw.json`; `source_hashes.json` contains SHA verification. The data are independent test evidence, not contestant trading results. 
