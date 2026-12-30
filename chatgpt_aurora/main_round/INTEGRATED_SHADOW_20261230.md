# 오로라 통합 PAPER 후보 (12/30 20:45 KST)

범위: 업비트 KRW 현물 BTC/ETH/SOL, 자체 trend 연구 신호. 실제 계좌/주문·타 참가자 전략 없음. 공식 점수 또는 본선 개막 활성화 아님. v4 공식 고정 fixture SHA 불변.

- dot_integrated_shadow.py: 독립 시간대 평가 스레드, FX 스레드, 전략·위험축소 스레드. 실제 원본 공개 캔들로 기존 trend 신호를 재계산하고 후신호 호가 요청 전에 의사결정 파일을 fsync+원자 저장. 단일 CapturedSpot 원장과 참조 연결, 거래/시각/수량 재현 검증. 신규 진입 기회는 자체 75초, 실행 신호 만료 30초 (호가 나이 5초는 별도).
- 보유 시 공개 호가 관측에서 진입가 대비 -2%/+4% 보호 조건 또는 종료 2분 전 축소. 실행은 다시 받은 후신호 실제 매도호가, 10% 잔량 이하 부분매도, 남은 재고는 다음 갱신으로 이어 감. 별도 위험 축소 intent 보존, 재시작 중복방지. 이 장중 위험 조건은 기존 시간봉 신호에 더한 후보 자체 조건으로 모의시험만 검증.
- 실제 평가 누락 시 과거 슬롯 가격을 만들지 않고 null missed row 기록, 후속 슬롯 계속. 공식 MDD 최종 확정 차단, 관측값만 별도 MDD. 시작 관측 누락은 일단 차단(공식 예행/개막 별도).
- dot_remote_checkpoint.py: 독립 Aurora state branch만 사용, raw/intent/journal 파일 SHA manifest와 Git remote readback 확인, no force push, 다른 remote head 또는 dirty state 차단. 실패한 push의 미전송 local commit 보존 및 재시도, 새 worker 복원은 fresh checkout + exact manifest + 원장 replay.
- Git remote 출판은 별도 스레드로 수행, 실패 동안 신규진입 차단, 위험축소는 계속. 최종 인수인계 전 원격 journal head 검증.
- 현재 후보 supervisor는 6시간 이하 명시된 비채점 rehearsal window만 허용. 자동 예약 등록 및 실제 외부 relay/official gate는 별도 검증 후 적용. 선물, 전송, 빗썸 등 미투입.

신규 통합 6/6 + 독립 Git 4/4, 전체 303/303, 공식 v4 hash 동일. 모의 독립 시세/시각 및 실제 disposable Git bare repository 검증. 실제 24시간 공식 개막·작업 교대는 아직 미검증.
