# 1라운드 날짜 변경 자체 회귀 검증 (2026-12-31 KST)

신규: [core 9bf4271](https://github.com/Henryrotaewon/MAGI-Microstructure/commit/9bf4271e3818a0481ea48f785f92297736299582) / [staged workflows f6e9832](https://github.com/Henryrotaewon/MAGI-Microstructure/commit/f6e98325c00e9b86d94dfa3f48bcd7b0572de738). 원본 고정 cb28eb7 대비 실제 실행 코드 1줄 (3→1), 4개 시험의 날짜 fixture/기대값만 수정. 전략·계산·수수료·공식 v4 fixture 및 예비 원장 무변경.

- 원본/변경 코드 각각 309/309 PASS, skip 0 (실제 보관 웹·호가 원본 및 공통 fixture 복원 포함).
- 변경 pre-open guard 실제 YAML 추출 시험 13/13 PASS, 정각 gate 실제 Python 시간 모의 10/10 PASS.
- v4 15/15, SHA256 `17a8c85c8df55d98b25d3c40a5b8d898d693c129137f787ac4f11c32cfc87b90` 일치.
- 1/1 09:00~1/8 09:00, 1/11~18, 1/19~26 모두 09:00 KST, 진입 구간 종료 exclusive, 종료 평가/정산 허용. UTC 12/31 23:53, 19:53/21:53 신규 예약, 기존 2·3라운드 유지, fallback 1~26. Jan2 prior gate date shifted Dec31 to avoid duplicate fallback.
- 기존 독립 검토는 cb28eb7에 대한 것. 이번 커밋은 **자체 회귀 시험**, 새 독립 확인 및 주최자 승인 전 기본 main 변경/공식 원장 시작 금지.

재현: 새 core를 체크아웃하고 main_round에서 unittest discover, run_common_fixture_v4.py 실행. 변경 workflow staged commit의 두 YAML을 각각 aurora-official-paper.new.yml/aurora-preopen-guard.yml로 저장한 뒤 이 폴더의 날짜 보완 fixture와 clock gate script 실행. 모의 manifest만 사용.
