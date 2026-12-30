# Claude 본선 독립 재검증 — edcf7e0, 2026-12-30 20:19 KST
대상 Henryrotaewon/VPD-Investment edcf7e03056740f5787a37adf18c0cf00e710565, claude_round2. 기준 [완전 최종] 매매원칙_12월30일. 기존 Aurora 독립 감사 ad0fc93ffa94bd75b770421d685318d5851fa1f8. 참가자 전략 모듈은 로드하지 않고 fixture params만 주입했다. 실제 고정 Python·shell을 실행하되 시세·시각은 통제된 모의 입력, 원격 장애는 독립 임시 bare Git, workflow 실행 이력은 실제 GitHub 읽기 전용. 상대 결과 파일은 근거로 삼지 않았다. 타 참가자의 코드/장부/행 수정 및 실제 주문·workflow dispatch 없음.

## 항목별 판정 (원래 10개)
1. **통과**: 원래 독립 실행 시험 6/6. 4.9초·5.0초 허용, 5.1초·60초 거절, 동일 신호 시각 또는 이전 수신 거절, 신호 후 수신만 통과. Bot.work 동일 결과.
2. **통과**: 실제 시장 adapter 코드에 거래소 형식 통제 응답. BTC .01, XRP 100, DOGE 1000 계약 기초수량 환산, 25계약의 10% 및 정수 계약 라운딩(2계약), 갱신 전 재사용 거절. 실제 최신 상품 조회는 본 재검증 범위 외(원 이전 감사에서 실제 계약 수량 확인).
3. **통과(계산·일반 청산)**: 손절 5개 중 2@95, 다음 호가 3@94, 재사용 차단. 강제 3→1 구간 4개 부분청산, 잔여1/지갑11.52, full tier1 mark89 비용 .0445/정산비 .356/보호기금 .3005/잔고0; 가격 gap 기존 음수 잔고 문제 wallet39.46/잔여4. 강제청산은 거래소 정산과 일반 주문을 구분한다. OKX 공식 FAQ full clearance at mark 확인, 강제 부분청산 정산가격/초기 구간 정산비 적용 정확한 실제 관행은 **확인 불가**(공개 가정, 보수 산식); 실제 거래소 청산 수행하지 않음. core.py 274–337.
4. **통과(통제 시험)**: 롱/숏 지급/수취 ±1.1, 실제 정산시각, old mark 부재에는 due1 유지, 1h+ 지연 후 한번, 중복 1, 포지션 닫힌 뒤 정확 수량1 정산, funding 장애 중 manage 및 due 호출. bot.py 392–428, 558–578. 실제 미래 펀딩 지급은 확인 불가.
5. **통과(계산)**: OKX MMR .004/.01 유지, 별도 Binance own cap, 11배/10배 상한 거절, tier fee 계산 및 강제청산 조건. Binance 11/30 표 최신 한도는 **확인 불가**, 진입 전 적용 가능한 현행 거래소 배율 증빙 필요. market.py 26, 112–124; core.py 215–337.
6. **통과**: Binance 기록/0.05%+0.05% 양쪽, OKX 실제 provider 시세/유지증거금. 다른 source 및 상품 청산 거절. 동일 provider/상품 연결 확인.
7. **통과(조건부 전송·최종 FX)**: 15분 잠금, fee·재고 한 번 정산, USDT 실제 호가 매수 원장 비용, shutdown·입금 불가·min·만료·미확인 차단. 공식 당일 Binance 입금/최소수량 자체 직접 확인 불가, 현재 기록 12/31 19:05 만료(비공식 보수 가정). FX 59.999/60/60.001sec, 후속 금지·평가 earliest/원본 우선·5번째 경계, 앞선 분봉만 있을 때 확정/Desk receipt persistence 통과. 단 bot.py:150–158 잠정 fallback이 known 없으면 self.fx의 시각을 검사하지 않아 10:00 평가에 10:01 분봉을 '그 전에 알던 마지막 분봉'으로 넣을 수 있음. 최종 체결 FX는 올바르며, 이전 시각 평가의 잠정 MDD 영향 아래 #9. root route/fx fixture 실제 결과 참고.
8. **실패(원격 인수인계), 로컬 복구 통과**: 원본 physical crash journal append-before-state, transfer exactly once, FX settlement duplicate 1건, restart receipt dump/load 모두 통과. 그러나 실제 run_contest.sh 14–15 push10회 실패 후에도 finish()가 again=1을 기록(exit1). workflow.yml 31–33 handover는 again==1이면 실패여도 재실행 가능; open_ledger.sh 4–7은 remote HEAD에서 새 작업 생성. 실제 독립 bare Git pre-receive hook 으로 push 전부 거절: 이전 worker ledger "old\nnew-fill\n", 원격 successor "old\n", again=1. 기존 #8 재현 범위. 원격 push 및 head 읽기검증 성공 전 successor 거래 금지; 비정상 완료 시 예약 재시작도 원장 복구 확인 전 차단, 미전송 원장 복구 경로 확보 필요. 실제 본선 원장은 조회/변경하지 않음.
9. **실패(평가 시각), 대부분 보완 통과**: 기존 수정 fixture 8/8(시작/매시/체결후/07:30/종료 필드, 잠정 MDD2%, 3min 늦은 평가 null→실제 현재호가, thin NAV null, 양잔고9000 탈락 아님, 3 rounds, 시작). 07:30 잠정 MDD5% 독립 확인. 기존 누락 기준의 경계 추가: 10:01:30 수신된 quote를 10:00 정각 확정 NAV5,988,011 '호가'로 기록, 120초부터 누락 처리. 종료 09:03 수신 quote가 09:00 종료 확정 NAV5,988,011로 기록되고 closed=true. how에 주최자 확인 필요는 명시하나 최종 자동 확정은 막지 않음. 2분 허용은 공통 확정 규칙에서 확인되지 않았음. 특히 종료 가격은 주최자 확인 전 최종 확정 방지; 해당 시각 실제 관측 없으면 명시 누락 후 현재 시각의 독립 늦은 평가. 추가로 과거 잠정 FX future fallback는 #7 설명처럼 10:01을 10:00에 사용하여 잠정 MDD 오염 가능, at 이전 분봉 확인을 추가. bot.py 150–158,245–269; same audit scope. 
10. **확인 불가(실제 개막), 독립 라운드 통과**: 1/2/3 별도 5m 및 genesis hash/포지션0, 09:00 전 생성 금지, 늦게 시작 시 시작시각 주석 처리 통과. GitHub 실제 workflow active, 19개 조회 당시 schedule0. 52736369542 (84f7f6d, 20:02 KST) 실제 본선 대기 worker 실행 중, Rehearsal settings skipped; 52738595336 (edcf7e0, 20:16 KST) 별도 예행 실제 실행 중. 52734769524/52735661786 이전 버전 예행 작업 failure 실제이며 전자의 handover 성공, 후자 skipped; 정확한 1/3 09:00·5일 연속 인수인계는 미래로 검증 불가. 40~50초 미관찰은 공개 한계; 1/2 최종 readiness check 필요, 원격 gate 고치기 전 운영 안정성 확약 불가.

## Claude가 수정한 원본 시험의 타당성
- 원래 audit_fx_restart.py 13 중 12 통과, 빈 Desk restart 1 실패(1340 vs1350). 실제 Bot.__init__/flush Desk dump/load를 반영한 1줄 추가는 정당하며 13/13 통과. 실제 파일 I/O 장애 2개 포함. 
- audit_derivatives.py 원본 KeyError mark(이제 잘못된 funding row 없음). .get('mark')는 null과 due1을 검증할 수 있으므로 정당. report mock은 기존 얕은 unit fixture가 관리/평가까지 실행되면서 지나가는 보고 부분만 분리. 실제 수정 스크립트 결과 raw 저장, tier3→1 독립 추가.
- audit_assessment_schedule.py 원본 thin depth Short 예외에서 멈춤. 이를 Reject 결과로 검증하고 누락 row + 실제 current bid99를 확인하도록 수정한 것은 정당. 8개 모두 pass; 90초와 종료 3분 미포함은 좁은 별도 경계 시험으로 재현.
- startup FX outage cash 5m genesis는 환율 없이 KRW 500만원이라 허용, 외화 신규진입은 ready gate에서 막음. 원 audit_faults “unexpected success” 문구는 이 보완을 반영하지 않은 옛 기대값.
- Claude 자기신고 자체 137/137, fuzz686/최종38, gap five expected는 독립 실행하지 않았으므로 공식 확인 대체 아님. 외부 GitHub 활동은 일정 관련 메타데이터만 확인.

## 결론
원래 10 기준 중 1~7은 통제 계산/실행 경로 통과(공식 정보/실제 접근 caveat와 provisional FX 별도). 8,9 잔여 실패; 10 미래 개막 미확인. 핵심 보완 3가지: 원격 안전 인계, 놓친 정각·종료 확정 차단/현재시각 표시, provisional FX 시각 검증. 주최자가 2분 특별 허용 여부와 종료 누락 처리 확정하면 그 기준을 동일 적용. 입금 확인/최신 leverage 조건은 공개된 운영 한계. 완료 후 동일 잔여 시험만 다시 시행. 
