# StockTick

한국투자증권(KIS) Open API 기반 관심종목 시세 웹앱(PWA). Flask 서버(`app.py`) + 단일 `index.html`.
GitHub: Toyeonii/stocktick (main에 직접 push). 소유자 이용주, 소통은 한국어, 답변은 짧게.

## 환경
- 집 PC `C:\stocktick`: 실서버(KIS 키 있음). 폰은 Tailscale `http://100.68.30.55:5000`으로 접속 (집 PC 서버가 켜져 있어야 함).
- 집 안 다른 PC는 Tailscale 없이 접속 가능: 서버 PC에서 `ipconfig`로 IPv4(보통 192.168.x.x) 확인 → 다른 PC 브라우저에서 `http://그IP:5000` (실서버는 `0.0.0.0`으로 열려 있음, 데모는 127.0.0.1이라 불가). 같은 공유기 연결·서버 켜짐 필요, 안 열리면 서버 PC 방화벽(5000, 개인 네트워크 허용)·PIN(`/login`) 확인, 공유기 IP 변동 시 고정 권장. 확인 전(문서화만).
- 회사 PC: KIS는 막혀서 시세는 데모만 (`StockTick데모.bat`, 가상 시세). KB 서버는 접속됨 → KB 잔고는 회사에서도 실제 호출로 확인 가능.
- `.env`는 git에 안 올라가므로 PC마다 따로 둔다 (KIS_*, KB_*, UPBIT_*, STOCKTICK_PIN 등, 전체 목록은 `.env.example`). 집 PC `.env`에 KB·업비트 키가 있어야 해당 기능이 동작(KB 두 번째 계좌 키는 `_2` 이름으로).
- 데모 모드: `STOCKTICK_MOCK=1`, 시세는 `mock_kis.py`. 서버 쪽 변경은 `kis_client.py`와 `mock_kis.py`를 같이 맞출 것.
- 배포: Render(`render.yaml`), 비밀값은 `.env`(커밋 금지).

## 파일
- `app.py` 라우트, `kis_client.py` KIS 호출·캐시, `mock_kis.py` 데모 데이터, `kb_client.py` KB증권 잔고, `upbit_client.py` 업비트 코인, `stock_master.py`·`us_stocks.py` 종목 목록, `alert_notifier.py` 서버 가격 알림, `backup.py` 관심종목 백업, `tests/` 단위 테스트
- `index.html` 화면 전체(CSS+JS 한 파일), `sw.js` PWA 캐시(화면이 안 바뀌면 캐시 의심)
- `static/vendor/`에 차트 라이브러리(lightweight-charts)와 글꼴

## 작업 규칙
- 작업 전에 GitHub 최신본과 로컬이 같은지 먼저 확인한다.
- 작은 수정은 바뀐 부분만 확인한다. 전체 점검은 요청할 때만.
- 문제는 먼저 직접 재현해서 확인한 뒤 원인을 말한다. 추측은 추측이라고 말한다.
- 폰 화면 확인은 폭 360/390/396px 기준으로 한다 (사용자 폰은 약 396px). PC 2열 레이아웃은 깨지지 않게 한다.
- 커밋 메시지는 한글로 짧게.
- 사용자가 "오늘 작업 정리하자"라고 하면: 이 CLAUDE.md의 "현재 상태"와 "아직 확인 못 한 것"에서 바뀐 부분만 최신화하고, 커밋·푸시까지 한다 (PC를 옮겨 작업하므로 맥락은 이 파일로 넘긴다).

## 문제 해결
- 시세가 안 나오고 서버 로그에 `ConnectTimeout ... openapi.koreainvestment.com:9443`이 찍히면 코드 문제가 아니라 네트워크나 KIS 쪽이다. 먼저 `Test-NetConnection openapi.koreainvestment.com -Port 9443`로 확인 (`TcpTestSucceeded : False`면 연결 자체가 안 되는 것)
- 키가 틀렸다면 연결은 되고 KIS가 인증 오류로 응답한다. 시간 초과는 키와 무관. 토큰은 로그에 `저장된 access token 재사용`으로 확인
- 구분 순서: hosts 파일(`type C:\Windows\System32\drivers\etc\hosts`)과 `nslookup openapi.koreainvestment.com 8.8.8.8` 비교 → `tracert -d 210.107.75.32` → 폰 LTE로 같은 주소 접속. 그동안 서버는 꺼 둠 (연결 실패 시 5초마다 재시도함)
- 회사망은 KIS가 막혀 있어 실서버가 안 된다. 회사에서는 데모 모드(`StockTick데모.bat`)만 가능
- 사례: 2026-12-04 저녁 한투 본 사이트는 열리는데 Open API(9443)만 몇 시간 연결 안 됨(DNS·hosts·키·집 회선 정상), 밤에 복구. 코드 수정 없이 서버 재시작만 하면 됐음
- 폰 화면이 안 바뀌면 `sw.js` 캐시 의심 (홈 화면 앱은 완전히 닫았다 열기)
- 접속 PIN: `.env`의 `STOCKTICK_PIN`을 적으면 `/api/*`는 `/login`에서 PIN을 넣은 기기(쿠키 `stocktick_auth`, 90일)만 호출 가능. 앱 껍데기(`/`·manifest·sw·static)는 공개, localhost(프록시 헤더 없음)는 통과, 5번 틀리면 IP별 5분 잠금. 화면은 `fetch` 래퍼가 401을 받으면 `/login`으로 보냄. PIN을 비우면 인증 없음(예전 동작). `/logout`으로 쿠키 삭제. 집 PC `.env`에 PIN을 넣어야 적용됨.
- 진단용 주소(`*-debug`, `rate-test`, `net-test`, `kis-restart`, `kis-approval-direct-test`, `kb-raw`)는 이 PC의 localhost에서만 열림(`_guard_debug_api`), 폰·원격은 404. 원격에서도 열려면 `.env`에 `STOCKTICK_DEBUG_API=1`. `kis-status`·`master-status`는 그대로 공개(PIN 뒤). 집 PC에서 확인할 땐 `http://localhost:5000/api/kb-raw`처럼 localhost로.
- 서버 가격 알림: `alert_notifier.py`가 20초마다 `watchlists.json`의 `alertUp`/`alertDown`을 `/api/quotes`와 같은 방법(`_alert_prices`)으로 조회한 현재가와 비교해, 닿으면 텔레그램으로 전송(`.env`의 `TELEGRAM_BOT_TOKEN`·`TELEGRAM_CHAT_ID`, 둘 다 있을 때만 켜짐, 데모는 꺼짐)하고 화면처럼 파일에서 알림을 지움(여러 그룹의 같은 종목은 한 번만 알림). 화면이 예전 목록을 다시 저장해도 10분 안엔 재알림 없이 다시 지움. 전송 실패하면 알림을 남기고 다음 주기에 재시도. 파일 읽기·쓰기는 `alert_notifier.file_lock`으로 `PUT /api/watchlists`와 맞춤. 확인: localhost에서 `/api/telegram-test`(테스트 메시지 한 통). 화면 알림(`checkAlerts`)은 그대로 유지(화면이 열려 있으면 토스트+텔레그램 둘 다).
- 관심종목 백업·복원: 그룹 `⋯` 메뉴 → `관심종목 백업`(`exportWatchlists`, `stocktick-watchlist-날짜.json` 다운로드, 보유 수량·평단·알림 값이 들어 있으니 남에게 보내지 말 것) / `관심종목 복원`(`#importFile`, `validWatchlists`로 서버 `_valid_watchlists`와 같은 기준 검사 후 확인창, 현재 목록을 통째로 교체하고 서버에도 저장).
- API 키 만료 알림: `/api/key-expiry`가 만료 30일 안(또는 지난) 키만 돌려주면 화면 `checkKeyExpiry`가 하루 한 번(키마다 localStorage `stocktick_keyexp_*`) 토스트로 알림. KB는 `.env`에 `KB_KEY_EXPIRES`가 없어도 KB 키가 있으면 2027-12-04 기본, 업비트는 `UPBIT_KEY_EXPIRES`를 적어야 함(YYYY-MM-DD).
- 전체 자산: `내 자산` 메뉴 → `전체 자산 (주식+코인 합산)`(`openAll`/`renderAll`, `#allModal`). `/api/kb-balance`와 `/api/upbit-balance`를 동시에 받아 총자산·매입금액·평가손익·비중을 합산하고, 한쪽이 실패하거나 키가 없으면 나머지만 합산하며 안내. 한국투자증권(펀드 등)은 제외.
- 미국 종목 시·고·저: 현재체결가(HHDFS00000300)는 시·고·저가 null이라 현재가상세(HHDFS76200200)로 보충(`get_us_quote`). 2026-12-07 주간거래 시간에 집 PC에서 NVDA open/high/low 값이 오는 것 확인.
- 전체 자산 추이: KB·업비트를 둘 다 불러왔을 때만 `loadAssetTrend`가 `POST /api/asset-history`로 오늘 값(총자산·매입·손익)을 기록(하루 한 번, 마지막 값, `asset_history.json`, 데모는 `asset_history_demo.json`, git 제외). 기록이 2일 이상이면 창에 전일·7일·30일 대비와 작은 그래프. 기록은 창을 연 날만 쌓임.
- 목록 가운데 캔들 막대(`candleSvg`): 가운데=전일 종가, 몸통=시가~현재가, 가는 선=저가~고가, 막대 끝 눈금은 국내 ±30%(상·하한가)·코인 ±20%·미국 ±20%(미국은 상·하한가가 없어 2026-12-10 ±10%에서 올림, 넘으면 끝에 붙음). 막대 칸 폭 `--mid-w`: 폰(600px 이하) 주식 75px·코인 65px(380px 이하 코인 46px), PC 88px.
- 원/100엔 칸(`#jpyCell`, `loadJpy`, `/api/fx-jpy`, `kis_client.get_fx_jpy`): KIS에는 원/엔 코드가 없고 `FX@JPY`는 **엔/달러**(2026-12-07 실측, 160.71)라서 원/100엔 = 원/달러 ÷ 엔/달러 × 100 으로 계산, 등락은 두 값의 전일 종가로 같은 식을 계산해 비교. 원/달러 칸과 한 줄(`.fxpair`), QQQ는 위 한 줄. `/api/fx-debug`는 환율 후보 코드 확인용(기본 엔화 후보 10개). 데모는 `mock_kis.get_fx_jpy`.
- VIX 공포지수 칸(#vixCell, QQQ 옆, /api/vix → kis_client.get_vix): KIS 해외지수 코드를 VIX_CODES 후보(VIX, .VIX, VIX.X)로 차례 시도해 되는 걸 기억, 전부 실패하면 칸 숨김(10분간 재시도 안 함). 2026-12-07 집 PC 실서버에서 표시 확인(21.67, 폰 폭에서 안 잘림). 혹시 나중에 안 나오면 localhost /api/vix-debug(후보별 응답, ?code=A,B 로 직접 지정)로 확인해 VIX_CODES를 맞출 것. 데모는 mock_kis.get_vix.
- 환율 차트(차트 아래 1개월·3개월·1년 변동률 `#fxStats`=`loadFxStats`, 1년치 일봉을 따로 받아 현재값과 비교): 원/달러·원/100엔 칸을 누르면 상세가 열림(`openFxChart`, `chartState.fx`, 지수 상세 틀 `index-mode` + `fx-mode` 재사용). 네이버처럼 종가 선 그래프(`areaSeries`, 캔들·거래량·이평 숨김), 선택 기간의 최고·최저에 표시(`markFxExtremes`), 기간 버튼·일/주/월/년 사용, 열린 동안 1분마다 `fxOnQuote`가 헤더와 마지막 점을 갱신. 서버 `/api/fx-history?key=usd|jpy`(`kis_client.get_fx_history`: 원/100엔은 날짜별 원/달러 ÷ 엔/달러 × 100, 시·고·저는 종가로 채움), 데모 `mock_kis.get_fx_history`. 환율 등락은 KIS 전일 일봉 종가 기준이라 네이버(은행 고시 기준)와 다를 수 있음(2026-12-07 fx-debug로 원/달러 1314.5−1318.2=−3.7, 엔/달러 160.71−160.56=+0.15 일치 확인, 코드 수정 불필요). 일봉 실데이터는 집 PC에서 정상 확인, 주·월봉은 아직 확인 전.
- 관심종목 자동 백업: `backup.py`가 서버를 켤 때와 6시간마다 `backups/watchlists-날짜.json`을 남기고 최근 7개만 유지(같은 날 내용이 같으면 건너뜀, 비었거나 깨진 파일은 백업 안 함, 화면 저장·서버 알림과 `file_lock` 공유). 복원은 파일을 `watchlists.json` 자리에 복사하거나 앱 `관심종목 복원`. 데모는 꺼짐.
- 테스트: `python -m unittest discover -s tests -v` (`tests/test_core.py`: 서버 알림·백업·KB 계좌 합산). 이 로직을 고치면 돌려 볼 것.
- 정리: 쓰지 않는 진단 주소(`multi-quote-debug`, `fx-debug`, `ws-raw-debug`, `stock-name-debug`, `rest-quote-debug`)는 2026-12-07 삭제. 남은 `*-debug`(12개)는 localhost 전용. `render.yaml`에 `STOCKTICK_PIN` 추가(Render를 쓴다면 대시보드에서 값 입력).

## 시장 시간표 (확인된 것)
- KRX: 정규장 09:00~15:30 (동시호가 08:30~09:00, 15:20~15:30), 시간외 종가 15:40~16:00, 애프터마켓 16:00~20:00 (ETF·ETN 제외)
- NXT: 프리 08:00~08:50, 메인 09:00:30~15:20, 애프터 15:30~20:00 (15:30~15:40은 시가 단일가)
- KRX 애프터마켓 체결은 `H0STCNT0` 채널로 들어옴 (실측 확인)

## 현재 상태 (2026-12-15)
- 폰 차트 아래 요약 `#stkSum`의 투자자 순매수는 두 줄(첫 줄 `순매수 (12/14·주)  외국인 기관 개인`, 둘째 줄 값, `.ss-inv` grid). PC 넓은 화면은 기존 한 줄.
- 52주 막대(국내·미국·코인 공용 `w52Html`): 양쪽 끝 가격 옆에 `(+7.1%)` 저점 대비 상승률·`(-35.2%)` 고점 대비 하락률, 날짜는 `(2026.12.02)` 4자리, 점·점 위 현재가는 오늘 등락 색(상승 빨강·하락 파랑). 지수 상세(국내 `renderIdxInfo`·미국 `renderUsIdxInfo`)도 같은 막대 사용, 시장 현황 제목은 `(HH:MM 기준)`. 해외 지수는 정보 박스가 낮아져 차트 높이를 `app-h*.92-460px`(날짜 줄 열면 485px)로 키움(국내 지수 박스 끝 위치와 같게, 아이폰 확인 전). 12/15 아침 폰 증상 2건: ①해외 지수 정보 박스가 아래로 밀려 안 보임(차트가 최대 높이로 커짐, 종목 상세의 인라인 차트 높이 잔존 의심 → `fitChartHeight`가 index-mode면 지움, 원인 미확정) ②관심목록 세로 스크롤이 잠김(그룹 쓸기 `freeze`가 목록 `overflow-y`를 hidden으로 바꿨다 되돌리는 방식이 아이폰에서 잠김을 남긴다고 의심 → 토글 제거, `preventDefault`+scrollTop 고정만 사용, 아이폰 확인 전). **재현 경로 확인(12/15)**: 목록이 아닌 상단(로고·지수·그룹 막대)을 세로로 끌면 화면 전체가 고무줄처럼 끌린 뒤 목록 세로 스크롤이 잠김 → `html,body{overscroll-behavior:none}` + 목록 화면 `.side`의 세로 `touchmove` 가드(그 방향으로 더 스크롤할 칸이 없을 때만 `preventDefault`, 그룹 쓸기 IIFE 다음) 추가, `--app-h`도 1초마다 재측정. **12/15 낮 아이폰 확인 완료**(상단 고정, 목록 세로 스크롤 정상, 해외 지수 정보 박스도 정상 — 또 사라지면 캡처와 함께 재조사). 점 위 현재가는 코인에서는 생략(가격이 길고 김프 줄과 겹침, `noNow`). 코인은 막대가 약 90px로 짧음 — 거슬리면 날짜를 `(12.05)`로 줄이거나 %를 날짜 줄로 내릴 것. **아이폰·실서버 확인 전**(데모 국내 종목 396px만 확인).

## 현재 상태 (2026-12-09 저녁: 미국 종목 상세 확장)
- 미국 종목 상세(`openUsChart`)를 코인 상세와 같은 틀(`coin-mode` + `us-stock`)로 바꿈: 탭은 차트·일별 시세, 차트 아래 `#usLine`(`renderUsLine`)에 시·고·저·거래량 / 52주 막대 / 시가총액·거래대금·PER·EPS·PBR·BPS. 일별 시세는 `/api/us-history` D봉 재사용(시간외 열 숨김). 서버 `/api/us-info`(`kis_client.get_us_info`, 현재가상세 HHDFS76200200, 5분 캐시), 데모 `mock_kis.get_us_info`.
- 2026-12-09 저녁 집 PC 실서버(폰) 확인: 52주 막대·시가총액·PER/EPS·PBR/BPS 값은 서로 계산이 맞아 필드명 정상(NVDA 129.06 기준 PER 13.87=129.06/9.31). **해결(2026-12-09 밤)**: `us-info-debug`(NVDA) 실측 `tvol` 5,572,642 × 현재가 131.12 ≈ `tamt` $719.6M(오차 1.5%)로 상세의 거래량·거래대금은 같은 기준 → 시세(`q.volume`)가 주간거래 등 일부 시간대만 세서 안 맞았던 것. `get_us_info`에 `volume`(tvol)을 추가하고 화면 거래량을 상세 값 우선으로 표시(상세를 받기 전엔 시세 값). (옛 메모: 거래대금($348.3M)이 거래량(653,000주)×현재가(≈$84M)와 안 맞음 — 거래량은 주간거래 기준, 거래대금(`tamt`)은 전일·정규장 전체 등 다른 기준으로 추정(미확인). `curl.exe -s "http://localhost:5000/api/us-info-debug?code=US.NVDA"`로 `tamt`·`tvol` 원본을 보고, 기준이 다르면 거래대금 칸을 빼거나 시세의 거래량×현재가로 교체.
- **실서버 확인 전**: 필드명(h52p/l52p/perx/pbrx/epsx/bpsx/tomv/shar/tamt)은 기억 기준. 집 PC에서 `curl.exe -s "http://localhost:5000/api/us-info?code=US.NVDA"` 값이 채워지는지, 비면 `/api/us-info-debug?code=US.NVDA`(localhost 전용 원본)로 필드명 확인 후 `get_us_info` 수정. 일별 시세 실데이터·폰 높이도 같이 확인.

## 현재 상태 (2026-12-09 오후 추가분: 한국투자증권 새 조회 5종)
- **실서버 확인 전**(회사 PC는 KIS 막힘, 데모로만 확인): 필드명·파라미터는 KIS 문서 기억 기준이라 집 PC에서 `http://localhost:5000/api/kis-raw-debug?tr=TR아이디&path=/uapi/domestic-stock/v1/quotations/이름&p=KEY=값,KEY=값`(localhost 전용 원본 응답 확인)으로 맞는지 볼 것. 실패하면 해당 칸만 `-`/숨김이라 앱은 계속 동작. 코드는 `kis_client.py` 맨 아래(`get_holidays`·`get_short_sale`·`get_credit_balance`·`get_overtime_daily`·`get_rank`·`get_sectors`), 라우트 `app.py`(`/api/holidays`·`short-sale`·`credit`·`overtime-daily`·`rank`·`sectors`), 데모 `mock_kis.py`.
- 휴장일 캘린더: `chk-holiday`(CTCA0903R)를 하루 한 번 받아 `holidays.json`에 저장, 화면 `HOLIDAYS`/`isTradeDay()`가 장 상태·카운트다운·개장 날짜·갱신 주기 판정에 씀(예전엔 평일 전부 개장 취급). 못 받으면 빈 목록(평일 기준 유지).
- 일별 시세 탭에 `시간외` 열(시간외 단일가 종가·등락률, 최근 30거래일만, `loadOvtmDaily`, FHPST02320000). 코인은 열 숨김.
- 매매동향 표에 `공매도`(거래량 대비 체결 비중 %, FHPST04830000)·`융자잔고율`(%, FHPST04760000) 열(`loadInvExtra`, 최근 30일).
- `⋯` 메뉴 → `시장 순위 · 업종`(`#rankModal`, `openRank`/`loadRank`): 상승률·하락률(FHPST01700000)·거래대금(FHPST01710000) 순위 + 업종별 등락(FHPUP02140000), 전체/코스피/코스닥, `+ 추가`로 현재 그룹에 담음(전체 시장에서 담으면 시장 표시가 KOSPI로 들어감). 시장 버튼 `코인`(2026-12-09)은 업비트 원화 마켓 전체 시세(`upbit_client.get_rank`, 상승·하락률은 24h 거래대금 1억 원 미만 제외)를 같은 순위 화면에 보여주고 `+ 추가`는 코인 코드(`CR.KRW-XXX`)로 담음, 업종 탭에서는 숨김. 코인 순위는 별도 한투 호출이 없어 업비트 공개 시세만 씀.

## 현재 상태 (2026-12-09 갱신)
- 국내 지수 1일 차트: 상단 시·고·저·종 줄은 마지막 5분 봉이 아니라 당일 요약(`chartState.d1Sum`: 시=첫 봉 시가, 고·저=당일 고·저가, 종=현재가, 거래량=누적, `renderOhlc`가 마지막 봉 자리에 덮어씀, 차트를 짚으면 그 봉 값). 차트 최고·최저 표시도 선·캔들 모두 고가·저가 기준으로 맞춰 상단 고·저와 같은 값(네이버와 일치 확인). 마지막 봉 종가는 상단 현재가에 맞춤. 개장 전엔 전 거래일 선을 회색(`paintDay1`의 `pre`면 `baseSeries` 색을 회색으로, 개장 후 빨강/파랑 복귀). 15:30 마감 봉은 상단 현재가(`idxData[key].price`)에 종가·고·저를 맞춰 상단·최고·전일선이 어긋나지 않게 함(분봉 마지막 값이 공식 종가와 0.3p쯤 달랐음).
- 국내 지수 1일 차트 장중에도 네이버처럼 전 거래일 12:30~15:30을 왼쪽에 회색 선+어두운 영역+09:00 점선으로 붙임(`tailSeries`, `paintDay1`의 `prev_tail`, `updateD1Pre`가 `d1Tail`이면 안내 문구 없이 음영만). 서버 `kis_client._index_prev_tail`이 마감된 날(15:30 봉 있는 날)의 12:30 이후 봉을 `index_tail.json`(git 제외)에 저장해 다음 날 `prev_tail`로 내려줌 — 장중 응답은 100여 건 제한이라 전 거래일이 거의 안 오기 때문. **장 마감 후나 개장 전에 서버가 켜져 있고 1일 차트 데이터를 한 번 받아야 다음 날부터 보임**(저장 전이면 꼬리 없이 기존 모양). 데모는 `mock_kis.get_index_minutes`가 `prev_tail`을 만들어 줌. 실서버 확인 전.
- 미국 지수 상세: 차트 아래 `지수 정보`(`#idxInfo` 재사용, `loadUsIdxInfo`/`renderUsIdxInfo`): 시·고·저(지수 목록 값), 1개월·3개월·1년 변동률과 52주 막대(1년 일봉 `/api/index-history`, 30분 캐시 `usIdxStats`). 차트는 `.detail-body.index-mode:not(.kr-index)…` 규칙으로 낮춰 스크롤 없이 한 화면(`--app-h*.92-495px`). 날짜(조회) 줄을 열어도 차트 높이는 그대로고 박스를 촘촘하게(`.idx-info.us` + `:has(.ctrl-row.dates-open)`).
- 폰 종목 상세 고정 헤더 구조: 현재가·탭은 고정, 탭 내용만 스크롤. `.m-info:not(.index-mode)`는 `detailBody` overflow hidden + `.tab-panel`이 스크롤(정보·거래원), 차트 탭도 hidden. 호가 탭(`.m-book`): `#bookBox`만 스크롤, 체결강도·총 잔량은 `#bookSum`(호가 박스 밖 새 요소)에 아래 고정, 안내 문구 숨김. 일별 시세: `#dailyScroll`(`.dscroll`)이 가로·세로 스크롤을 맡고 표 머리글 sticky, 더보기 센티널(`#dailyMore`·`#invMore`)은 `.dscroll` 안으로 옮김(그래야 옵저버가 표 스크롤에 반응). 매매동향: 위 요약·그래프는 탭과 같이 스크롤, 표 칸(`dwrap`) 높이=탭 높이라 표가 맨 위에 닿으면 머리글 고정. 정보 탭의 52주 막대(`#w52Block`)는 `placeInfoGrid`가 폰에선 탭 맨 위로 옮겨 sticky, PC는 시세정보 안으로 복귀.
- 지수 상세 `차트 | 일별 지수` 탭(`#idxTabs`, `setIdxTab`, 코스피·코스닥·미국 지수): 일별 지수 표(`#idxDaily`, `loadIdxDaily`/`renderIdxDaily`)는 `/api/index-history` 1년치(약 260일) 일봉을 최신순으로 날짜·종가·전일대비·등락률·시가·고가·저가·거래량, 5분 캐시. 국내 지수 거래량은 천주×1000 표시(실서버 단위 확인 전, 데모·미국은 '-'). `normPeriod`가 탭을 숨기고 `openIndexChart`가 다시 보임. 탭 바 때문에 화면이 넘쳐 위아래로 움직이던 문제는 `.detail-body.index-mode{padding-bottom:0}`와 미국 지수 차트 높이(`.92 - 540px`)로 맞춤. 일별 표 가로 스크롤이 막혔던 원인 두 가지: 끝 늘어남 방지 가드가 살짝 아래로 흔들린 손가락을 세로로 판정(이제 세로가 가로의 2배 넘을 때만 세로, 5px 넘게 움직인 첫 이동에서 결정), 종목 좌우 쓸기(`NO_SWIPE`)에 `#idxDScroll`·`#idxTabs`가 빠져 화면 전체가 같이 움직임(추가함). 새 가로 스크롤 영역을 만들면 `NO_SWIPE`에 꼭 넣을 것. 표 스크롤 방향 잠금(`dailyScroll`·`invScroll`·`idxDScroll`): 처음 5px 넘게 움직인 방향이 가로면 `overflow-y:hidden`, 세로면 `overflow-x:hidden`으로 그 제스처 동안만 잠그고 손가락을 떼면 해제(아이폰 확인 완료). 새 표 스크롤 영역을 만들면 이 목록에도 추가.
- 아이폰 고무줄(끝에서 더 끌면 화면·표가 같이 늘어났다 돌아옴) 방지: `showTab` 앞 즉시실행 함수가 `touchmove`(non-passive)에서 손가락 방향으로 더 움직일 스크롤 칸이 없을 때만 `preventDefault`(가로·세로 모두, 3px 넘게 움직인 첫 이동에서 방향 결정), CSS `overscroll-behavior: none`도 병행. 데모에선 가상 터치로 로직만 확인, 실제 아이폰 동작은 사용자 확인 중(남아 있으면 일별 시세를 세로만 스크롤하는 구조로 바꿀 것).
- 폰 호가 탭 맨 아래 체결강도가 잘린다는 보고는 데모에서 재현 안 됨(맨 끝까지 스크롤하면 보임). 고정 구조로 해결했고 사용자가 "의도대로 동작" 확인.

## 현재 상태 (2026-12-08 갱신)
- 1일 차트 선/캔들 전환 버튼(`#d1Type`)은 글자 대신 색 아이콘(꺾은선·캔들, 상승 빨강/하락 파랑, 안 고른 쪽은 흐리게).
- 환율 상세(`fx-mode`): 차트 아래 변동률(`#fxStats`) · 52주 최저/최고 막대(`#fxExtra`, 1년 일봉 종가 기준) · 일별 시세 표(`#fxTable`, 60거래일, 머리글 고정)로 구성. 차트·변동률·52주는 고정이고 표만 스크롤(`.detail-body.fx-mode`는 overflow hidden, 표가 남는 높이를 채움). 차트 높이는 CSS(폰 `clamp(170px,22vh,260px)`, PC 1180px↑ `clamp(170px,24vh,320px)`). 종목 상세를 본 뒤 열면 인라인 높이가 남아 차트가 커지던 문제는 `fitChartHeight`가 fx-mode면 인라인 높이를 지우는 것으로 해결.
- 폰 종목 상세 차트 탭: 차트 아래 요약 `#stkSum`(`renderStkSum`): 시·고·저·거래량 / 52주 막대 / 투자자 순매수(최근 거래일). 폰(`m-chart`)·국내 종목만, PC는 원래 차트 아래 시세정보가 있어 해당 없음. 차트 높이는 요약 높이만큼 줄임(`fitChartHeight`). 투자자 순매수 때문에 폰에서 종목을 열 때와 1분마다 `loadInvestor`를 추가로 부름(KIS 호출 조금 늘어남).
- 미국 관심종목 시세 속도: 서버 `/api/quotes`는 미국 종목 조회를 `ThreadPoolExecutor(4)`로 동시에, 화면 `fetchQuotes`는 미국 종목을 3개씩 나눠 동시에 요청해 먼저 온 묶음부터 표시(국내·코인은 한 묶음). KIS 호출 간격 조절기는 그대로. 실서버 효과는 아직 못 잼.

## 현재 상태 (2026-12-07 갱신)
- 미국 지수·환율 영역: 지수 4칸 아래에 `QQQ | VIX` 한 줄, 그 아래 `원/달러 | 원/100엔` 한 줄. 환율 칸을 누르면 선 그래프 상세(PC는 점 호버 툴팁, 폰은 기존 범례 유지).
- 미해결·보류: Render 사용 여부(용량 고민 중). (`_.zip` 삭제 완료)

## 현재 상태 (2026-12-04)
- 폰 상세 화면은 탭: 차트 | 호가 | 정보 | 매매동향 | 일별 시세 (PC 2열에는 차트·정보 탭 없음, `placeTabs`·`placeInfoGrid`가 DOM을 옮김)
- 관심종목 줄 왼쪽에 종목명 첫 글자를 넣은 원형 아이콘(`.r-logo`). 폰은 항상, PC는 목록(`.side-scroll`) 폭이 416px 이상일 때만(좁으면 긴 종목명이 잘려서 숨김). PC 증권사식 목록 기본 폭은 `clamp(390px, 28vw, 440px)`(끌어서 조절한 폭은 `stocktick_side_w`에 저장, 경계선 더블클릭하면 기본 폭)
- 그룹 쓸기(목록 좌우)는 페이드+살짝 이동: 쓰는 동안 목록이 손가락 방향으로 최대 80px만(`MOVE`) 같이 움직이며 점점 어두워지고(150px에서 최대, 끝 그룹은 거의 안 움직이고 살짝만), 90px 이상(또는 빠르게 35px+) 쓸고 놓으면 그 방향으로 조금 더 밀리며 완전히 어두워진 뒤(0.12초) 그룹이 바뀌고 새 목록이 반대쪽 80px 지점에서 밝아지며 제자리로 들어옴(0.22초), 모자라면 제자리로 돌아오며 밝아짐. 목록이 화면 밖으로 나가거나 두 목록이 따로 보이지 않고, 쓰는 도중에는 다시 그리지 않음. 가로로 쓰는 동안은 목록이 위아래로 같이 움직이지 않게 `touchmove`를 non-passive로 받아 `preventDefault`하고 목록 스크롤(`.side-scroll`의 overflow-y)을 잠갔다가 끝나면 풀어 줌(`freeze`/`thaw`). 세로 제스처는 막지 않음. 시도했다가 폐기한 것: 목록이 밀려 나갔다 들어오는 슬라이드(중간에 목록이 빔), 이웃 목록을 붙여 같이 미는 캐러셀(아이폰에서 끊기고 안 넘어감 — 쓰는 도중 이웃 그룹을 다시 그리는 게 원인으로 추정). 판정: 확실한 가로 움직임(가로 > 세로×2)일 때만 쓸기, 애매하면 세로 스크롤. 폰이 손가락 뗌 신호를 놓쳐 목록이 밀린 채 남는 경우를 막으려고 2.5초 무입력·다음 터치·앱 가려짐 때 자동 원위치 (`wd`, `abort`) PC 그룹 탭 줄(`#gList`): 마우스 휠 → 가로 스크롤(wheel 리스너, 넘칠 때만), 선택 그룹은 `renderGroups()`에서 scrollLeft로 여백 28px 두고 보이게 함.
- 그룹 목록 `▾` 버튼(`#gDrop`, 그룹 줄 맨 앞): 누르면 전체 그룹이 아래에서 올라오는 시트(`#groupSheet`, `openGroupSheet`)로 펼쳐지고 그룹 이름·종목 수·현재 그룹(✓)이 보이며, 누르면 그 그룹으로 이동(`switchGroup`). 칩 줄·탭 한 번 전환·좌우 쓸기는 그대로 두고 그룹이 많을 때를 위한 보조(항상 표시). 정렬 시트(`#sortSheet`)와 같은 `.sheet-*` 스타일.
- 관심종목 정렬: 표시 순서만 바꾸고 저장 순서는 그대로, 고를 때와 그룹 전환 후 첫 시세 때만 정렬 (`sortState`, `viewOrder`, `displayList()`)
- 호가 탭: 호가가 있고 폭 330px 이상이면 오른쪽 위 코너 패널(세 묶음을 위에서부터 7px 간격으로 쌓음), 좁거나 호가가 없으면 시·고·저 한 줄 띠 (`bookSideHtml`, 띠는 `.solo`)
- 최근 체결 내역: 호가가 330px 이상일 때 호가 왼쪽 아래 칸에 10건(가격·수량, 가격 색은 기준가 대비). `/api/ticks` → `kis_client.get_ticks`(FHKST01010300), `loadTicks`·`.bk-ticks`
- 지수 칸(코스피·코스닥·미국 지수): 폭 350px 이상이면 시·고·저를 오른쪽 위 세 줄, 좁으면 아래 한 줄. QQQ·환율 칸은 제외
- 다우 장중 값은 DIA ETF로 추정 (`kis_client._dji_live_by_dia`, 태그 "DIA")
- 미국 개별 종목: 코드는 `US.티커`, 검색창 하나로 국내·미국 통합 검색(`/api/search`, `us_stocks.py`), 가격 `$`, 세션 태그(주간거래·프리·정규·애프터, 뉴욕 시각 기준 `_qqq_session`). 상세는 차트만(보유·알림·탭 없음). `kis_client.get_us_quote`·`get_us_history`
- `내 자산` 진입점: 그룹 줄의 `내 자산` 버튼(`#assetBtn`)을 누르면 메뉴 없이 바로 `전체 자산` 창이 열리고(2026-12-10), 창 맨 위 탭 `전체 자산 | 내 주식 | 내 코인`(`.as-tabs`, `goAsset(k)`)으로 서로 오감(세 창 모두 같은 탭 바를 제목 대신 넣음, 탭을 누르면 현재 창을 닫고 다음 창을 다시 불러와 엶). 목록 순서 바꾸기(▲▼)는 만들었다가 없앴다(삭제 버튼만 유지, ⚙ 메뉴 `삭제 버튼 표시하기`).
- 조작: 그룹 전환(목록 좌우 쓸기)은 페이드, 종목 상세 이동(탭 내용 영역 쓸기)은 손가락 따라가는 슬라이드 효과. 차트·가로 스크롤 표·탭 바·날짜 입력칸은 쓸기 제외. 차트 위 기간·봉 선택 줄(`.ctrl-row`)에서는 쓸기 가능(버튼 탭은 그대로 동작). 차트 아래 쓸기 띠는 폰에서 쓸기가 부드럽지 않아 없앰. 폰 차트 탭은 `fitChartHeight()`가 남은 화면 높이에 맞춰 차트 높이를 계산 (PC는 인라인 높이 없음)
- ETF·ETN(`noAfter`)은 16~20시에 '지연' 대신 '종가' 태그, 상세의 '애프터' 태그도 안 붙음. 종목 구분은 종목 마스터 속성 첫 2글자(`stock_master`의 `type`: ST·EF·EN…), 마스터 꼬리 길이는 코스피 227·코스닥 221 (예전 228/222는 긴 종목명 끝 글자가 잘렸음). `app.py`의 `NO_AFTER`, `/api/quotes`의 `noAfter`
- 상세 시세 줄 오른쪽에 평단계산·알림 아이콘 버튼, 헤더 상태줄에 장 마감/개장까지 남은 시간(`updateMarketStatus`)

## 업비트 코인 (원화 마켓, 읽기 전용)
- 기본: 코드는 `CR.KRW-BTC`, 시세는 키 없이 업비트 공개 API만 사용. 데모(`STOCKTICK_MOCK=1`)는 업비트에 접속하지 않고 가짜 시세·가짜 보유 4종. 확인: `curl https://api.upbit.com/v1/ticker?markets=KRW-BTC`
- `upbit_client.py`: `search`(이름·영문·심볼, 마켓 목록 6시간 캐시), `get_quotes`(ticker 묶음, 2초 캐시), `get_history`(캔들 200개씩 거슬러 올라가며 D/W/M, 연봉은 월봉을 묶어 생성), `get_intraday`(분·시간봉), `get_sparks`, `get_orderbook`(15단 중 10단), `get_ticks`(ask_bid로 매수·매도 구분), `get_balance`(10초 캐시)·`_jwt`(HS256, 표준 라이브러리), `get_open_orders`
- 라우트: `/api/search`(코인 합침), `/api/quotes`(CR. 분기), `/api/coin-history`, `/api/sparks`, `/api/orderbook`·`/api/ticks`(CR. 분기), `/api/upbit-balance`, `/api/upbit-orders`
- 상세 화면: 미국 종목과 같은 틀(`chartState.coin`, `openCoinChart`/`renderCoinQuote`/`updateCoinBar`), 가격 `fmtCoin`(호가 단위 소수 자리), 수량 `fmtCoinQty`. `coin-mode`는 차트·호가·일별 시세 탭만(정보·투자정보·보유·거래원·매매동향 숨김). 일별 시세는 주식 탭을 재사용(`fetchDaily`가 `/api/coin-history` 호출, `dailyRowInner`·`dailyBarsLive`에 코인 분기, 업비트 일봉은 09:00 KST 기준, 보는 동안 1분마다 갱신). 호가 기준가=전일 종가(현재가−전일대비), 상·하한가·VI 없음. 다른 탭에서 코인을 열면 `showTab(…, false, true)`(noSave)로 잠깐 바꾸고 `tabBeforeCoin`으로 주식 복귀 시 되돌림
- `isFx`(미국+코인)는 NXT·예상체결·보유 입력에서 제외, 스파크는 `sparkCodes()`(미국만 제외). 코인·미국 종목만 있는 그룹은 KRX/NXT 버튼(`#srcBtn`·`#sbSrc`) 숨김(`updateSummary`의 `noKr`)
- 분·시간봉(코인 전용): 기간 버튼 1분·5분·15분·1시간·4시간(`data-p=m1|m5|m15|h1|h4`, 일·주·월·년 앞), `upbit_client.INTRA`, `/api/coin-history?code&period=m5`(start/end 없이 최근 N봉: m1 600, 나머지 1000, 거래 없는 분은 봉 없음). 봉 time은 KST 시각을 UTC 초로 간주한 값(축이 KST), 추가 필드 `d`=날짜. 헬퍼 `isIntra`·`barLabel`·`setPeriod`·`normPeriod`(주식·지수·미국을 열면 일봉으로 복귀), 분봉일 땐 빠른 기간·날짜 줄 숨김(`.detail-body.intra`), `updateCoinBar`가 새 버킷이면 봉 추가
- 시세 줄 아래 `#coinLine`(`coin-mode`만): 24h 거래대금(`q.amount`, `fmtWon`)·52주 최고/최저(`high52`/`low52`)와 현재가 대비 %·날짜(`high52_date`/`low52_date`), `renderCoinQuote`에서 채움
- 김치프리미엄(2026-12-09, 코인 상세 24h 거래대금 아래 `#cnKimp`, `loadKimp`): `/api/kimchi?code=CR.KRW-BTC` → `upbit_client.get_kimchi` = 업비트 원화 가격 ÷ (바이낸스 `XXXUSDT` 공개 시세 × KIS 원/달러) − 1, 20초에 한 번만 조회(바이낸스 5초·실패 60초 캐시). USDT는 1달러로 가정, 바이낸스에 없는 코인·접속 실패면 줄 숨김. 데모는 가짜 값. **실서버(집 PC에서 바이낸스 api.binance.com 접속 가능한지) 확인 전**: `curl.exe -s "http://localhost:5000/api/kimchi?code=CR.KRW-BTC"`가 `premium` 숫자를 주는지(null이면 서버 창의 `[바이낸스]` 로그 확인), 네이버·김프 사이트와 대략 비슷한지.
- 가격 알림: 코인 상세에서도 알림 버튼(`#alertBtn`) 사용(평단 계산 `#calcBtn`만 숨김), 목표가·손절가는 주식과 같은 `alertUp`/`alertDown`(`openAlert`/`saveAlert`/`checkAlerts`). 시세 폴링 때 확인하므로 앱 화면이 열려 있을 때만 알림
- 내 코인(자산 조회): `내 자산` 버튼 → 내 코인 창(`openCx`/`renderCx`, 평가금액순). `.env`의 `UPBIT_ACCESS_KEY`/`UPBIT_SECRET_KEY`(업비트에서 '자산조회' 권한만, 미체결까지 보려면 '주문조회', 주문·출금 권한 금지, 허용 IP에 이 PC 공인 IP 등록). 키는 서버에서만 쓰고 화면으로 내려보내지 않으며 주문·취소·출금 코드 없음. 에러는 업비트 error.name(no_authorization_ip, out_of_scope 등)을 `_accounts`/`_fail(r, what, perm)`이 한글 안내로 바꿈
- 코인을 누르면 상세 시트 `#cxDet`(`openCxDet`/`paintCxDet`: 평가금액·손익, 보유수량, 주문 중 수량, 현재가(+등락률), 매수평균가, 매수금액, 오늘 캔들 `kbCandle`). 확인=시트 닫기, 현재가=차트·호가로 이동(관심종목에 없으면 현재 그룹에 담음, 폰은 상세를 닫으면 내 코인 목록으로 복귀 `cxBack`)
- 관심종목 반영: `관심종목에 반영`(`cxPlan`/`applyCx`) — 있는 코인은 수량(8자리 `r8`)·매수평균가(4자리 `r4`) 갱신, 없는 코인은 '내 코인'(`COIN_GROUP`) 그룹에 담음(잔고에 없는 코인은 건드리지 않음). 목록 둘째 줄(`paintHold`)은 코인이면 수량(`fmtCoinHold`)·수익률·평가손익 표시, 하단 합계 막대는 그룹별 합산. 행은 `li.row.coin`(막대 칸 `--mid-w` 60px, 좁은 폰 46px), 평가손익 1천만 원 이상이면 '만' 단위
- 미체결 주문 조회: 내 코인 창의 `미체결 주문` 버튼 → `#coModal`(`openCo`/`renderCo`) → `/api/upbit-orders` → `GET /v1/orders/open`(기본값 state=wait·최대 100건, query_hash 불필요)

## KB증권 연동 (읽기 전용 잔고·총자산, 2026-12-04 구현)
- 주계좌는 KB증권. 시세는 계속 KIS, KB는 잔고·총자산·보유종목(수량·평단)만. 주문 기능은 만들지 않음.
- 화면: 그룹 줄 `내 자산` 버튼 → "내 주식"(예전 이름 KB증권 계좌 불러오기) 카드 창. 초기 화면은 증권사 앱처럼 위에 '총 평가금액'(주식 평가금액 합계·손익) 박스와 총자산·매입금액·예수금, 아래에 종목 줄(이름·수량 / 평가금액·수익률, 신규·갱신 배지만). 종목 줄을 누르면 상세 시트(평가금액·손익·수량·현재가·평단·매입금액·구분·계좌, 관심종목 반영 내용, 오른쪽 위에 오늘 시·고·저·현재가로 그린 캔들 하나 `kbCandle`, 시세가 없으면 `/api/quotes`로 따로 받음, `openKbDet`): 확인=시트 닫기, 현재가=내 주식 창까지 닫고 그 종목 상세의 호가 탭으로 이동(관심종목에 없는 종목은 버튼 비활성). 목록 위 정렬 버튼: 평가금액·수익률·손익금액·종목명(같은 항목을 다시 누르면 내림·오름, `kbSort`, localStorage `stocktick_kb_sort`에 저장). 폰에서 현재가로 넘어간 뒤 상세를 닫으면 내 주식 목록으로 복귀(`kbBack`, `closeChart`에서 처리, 재조회 없이 `kbData` 재사용).
- 코드: `kb_client.py`(계좌별 토큰을 `.kb_token.json`에 캐시, `get_balance` = 계좌마다 `ssqm2952` 체결기준 잔고현황을 불러와 `merge_accounts`로 합산, 10초 캐시), `app.py`의 `/api/kb-balance`, `/api/kb-raw?acc=1`(원본 응답, 확인용), 데모는 `mock_kis.get_kb_balance`(2계좌 합산 예시).
- **여러 계좌**: KB는 계좌마다 App Key를 따로 발급(요청에 계좌번호 칸이 없고 키가 계좌를 정함). `.env`에 `KB_APP_KEY`/`KB_APP_SECRET`/`KB_NAME`, 두 번째부터 `_2`, `_3` … (최대 5). 화면은 위에 총자산(합산) 카드, 아래에 **계좌별 섹션**(계좌 이름·총자산·손익 + 그 계좌의 종목 카드, 종목은 합치지 않고 계좌마다 따로)이고, 맨 아래 '관심종목에 반영될 내용' 미리보기에서만 계좌를 합산(수량 합, 평단은 매입금액 기준 가중평균 — 관심종목은 종목당 한 칸이라서). 계좌가 하나면 카드에 신규·갱신·동일 표시. 한 계좌만 실패하면 나머지만 합치고 창에 경고, 전부 실패하면 오류. 사용자는 계좌 2개(삼성전자만 겹침, 현대차는 두 번째 계좌에만 있음).
- 실서버 확인(회사 PC): 토큰·잔고 성공. 국내 10종목 수량 = 평가금액/현재가와 일치(수량 = hld_q + 미결제매수 − 미결제매도), 총자산(nt_asts_val_amt) = 평가금액합계 + D+2 예수금. 해외주식은 `clsf='외화증권'`, `crncy_cd='USD'` 행. 펀드는 KB가 아니라 한국투자증권 계좌에 있음(KB 응답에 펀드 행이 없는 건 정상).
- API 규칙: 포털 https://openapi.kbsec.com (개발가이드 /guide_b2c, API문서 /doc-intro, Excel/JSON 다운로드 가능). REST+JSON, 운영 `https://developer.kbsec.com:32484` 하나뿐(**모의투자 없음**). 토큰 `POST /oauth2/token`은 `{dataHeader:{ipAddr,macAddr}, dataBody:{appKey,appSecret,grantType:"client_credentials"}}`로 **감싸서** 보냄(개발가이드의 평평한 예시는 틀림, 안 감싸면 E021 "앱키로 앱정보 추출 오류"). 응답 토큰도 dataBody 안, 24시간. 호출은 `POST /api/v1/<api코드 소문자>` + dataHeader/dataBody, `Authorization: Bearer`. `.apidocs/`는 받아 둔 문서 샘플(로컬 전용, .gitignore).
- 키: 발급 2026-12-04, **만료 2027-12-04 → 만료 전 갱신**. `.env`의 `KB_APP_KEY`, `KB_APP_SECRET`. 키는 채팅·카톡에 붙이지 말 것.

## 아직 확인 못 한 것
- (실서버 16~20시) ETF·ETN 종목(예: KODEX 200)에 '종가' 태그가 뜨고 일반 종목은 '지연' 그대로인지
- (집 PC 실서버) 미국: DIA 조회·"DIA" 태그(`/api/qqq-debug?symb=DIA&excd=AMS,NYS`), 주간거래 코드(BAQ/BAY/BAA), 일봉 `HHDFS76240000` 응답
- (두 번째 계좌) `.env`에 `KB_APP_KEY_2`/`KB_APP_SECRET_2`/`KB_NAME_2` 넣고 `/api/kb-raw?acc=2`와 앱 합산 결과(삼성전자 수량·평단 합산, 현대차 표시)가 맞는지 — 합산 코드는 단위 테스트와 데모로만 확인됨
- (집 PC) KB: `git pull` 후 `.env`에 KB 키, `/api/kb-raw`와 앱 "KB증권 계좌 불러오기" 동작, 집 IP·MAC 헤더가 통하는지, 호출 제한, 계좌번호 지정 방식(여러 계좌일 때)
- 폰에서: 쓸기 감도, 헤더 카운트다운 글자 폭, KB 카드 창 모양(긴 종목명)
- 오늘 손익 계산을 증권사 앱과 비교(애프터마켓 기준, 신규 매수분 영향)
- (집 PC, 2026-12-08 작업분) 미국 관심그룹 이동 속도 개선 체감(느리면 `Measure-Command { curl.exe -s "http://localhost:5000/api/quotes?codes=US.NVDA" }`로 첫 조회/캐시 조회 시간 비교, `초당 호출 한도 초과` 로그가 보이면 동시 개수 4→3으로), 환율 상세 52주 막대·일별 표 실데이터, 폰 종목 차트 탭 요약(`#stkSum`) 실제 아이폰 높이, 서버 재시작(`app.py`·`kis_client.py` 변경 반영)
- (내일 낮 서울장 09:00~15:30) 환율이 장중에 실제로 바뀌는지: `curl.exe -s "http://localhost:5000/api/fx"`를 1~2분 간격으로 4~5번 실행해 값이 바뀌고 네이버와 비슷한지 확인. 2026-12-08 밤(21~22시) 실측: 앱 환율은 KIS 해외지수 일봉 조회(`FX@KRW`)의 현재값이라 값이 안 바뀌고, 분봉 조회(`/api/fx-min-debug`, 시장 X·N·시간구분 0·1)는 행수 0이라 분 차트는 불가. 앱 1,319.5 vs 네이버 1,319.20(등락 차이는 전일 종가 기준 차이로 정상). 낮에도 안 바뀌면 화면 주기·외부 소스 검토.
- (집 PC·아이폰, 2026-12-09 작업분) 호가 탭 개장 후(체결강도 막대·호가 스크롤), 각 탭 고정 헤더 구조(특히 일별 시세·매매동향 표 끝에서 늘어남 방지, 정보 탭 52주 막대 고정), 미국 지수 차트 높이·지수 정보(날짜 줄 열었을 때), 국내 지수 1일 개장 전 회색 선·종가 일치(실데이터), 폰 `#stkSum` 실제 높이
- (집 PC, 2026-12-09 오후 작업분 — 먼저 `git pull` → **서버 재시작** → 앱 완전히 닫았다 열기) 한투 새 조회 5종 실응답 확인. 모두 localhost에서 실행(PowerShell), 결과의 `error`/빈 `rows`가 단서이고 서버 창 로그의 `조회 실패` 줄도 같이 볼 것. 필드가 다르면 원본 응답(`kis-raw-debug`)의 필드명을 보고 `kis_client.py` 맨 아래 해당 함수를 고침:
  - 시간외 단일가(일별 시세 `시간외` 열이 `-`로 나옴, 회사 데모에선 정상): `curl.exe -s "http://localhost:5000/api/overtime-daily?code=005930"` / 원본 `curl.exe -s "http://localhost:5000/api/kis-raw-debug?tr=FHPST02320000&path=/uapi/domestic-stock/v1/quotations/inquire-daily-overtimeprice&p=FID_COND_MRKT_DIV_CODE=J,FID_INPUT_ISCD=005930"` (`output2` 필드명)
  - 공매도: `curl.exe -s "http://localhost:5000/api/short-sale?code=005930"` / 원본 `...kis-raw-debug?tr=FHPST04830000&path=/uapi/domestic-stock/v1/quotations/daily-short-sale&p=FID_COND_MRKT_DIV_CODE=J,FID_INPUT_ISCD=005930,FID_INPUT_DATE_1=20261101,FID_INPUT_DATE_2=20261209`
  - 신용잔고(융자잔고율): `curl.exe -s "http://localhost:5000/api/credit?code=353200"` / 원본 `...kis-raw-debug?tr=FHPST04760000&path=/uapi/domestic-stock/v1/quotations/daily-credit-balance&p=FID_COND_MRKT_DIV_CODE=J,FID_COND_SCR_DIV_CODE=20476,FID_INPUT_ISCD=353200,FID_INPUT_DATE_1=20261209`. 2026-12-09 아이폰에서 최근 3거래일(12/07~12/09) 융자잔고율만 `-`, 12/04부터는 값 있음 → 신용잔고는 결제일(약 2거래일) 뒤 집계라 최신 며칠은 비는 게 정상으로 추정(미확인). 응답에 최근 날짜 행이 아예 없으면 정상, 행은 있는데 `loan_rate`만 비면 필드명 문제. 정상이면 비는 칸에 "신용잔고는 2거래일 뒤에 집계돼요" 툴팁 추가 검토
  - 순위·업종(`⋯`→시장 순위·업종, 4개 탭이 모두 뜨는지, `+ 추가` 동작): `curl.exe -s "http://localhost:5000/api/rank?kind=up&market=all"`, `...rank?kind=down`, `...rank?kind=amount`, `curl.exe -s "http://localhost:5000/api/sectors?market=kospi"` / 원본 `...kis-raw-debug?tr=FHPST01700000&path=/uapi/domestic-stock/v1/ranking/fluctuation&p=fid_cond_mrkt_div_code=J,fid_cond_scr_div_code=20170,fid_input_iscd=0000,fid_rank_sort_cls_code=0,fid_input_cnt_1=0,fid_prc_cls_code=0,fid_trgt_cls_code=0,fid_trgt_exls_cls_code=0,fid_div_cls_code=0` (거래대금은 TR FHPST01710000 `quotations/volume-rank`, 업종은 FHPUP02140000 `quotations/inquire-index-category-price` `FID_COND_MRKT_DIV_CODE=U,FID_INPUT_ISCD=0001,FID_COND_SCR_DIV_CODE=20214,FID_MRKT_CLS_CODE=K,FID_BLNG_CLS_CODE=0`)
  - 휴장일: `curl.exe -s http://localhost:5000/api/holidays`의 `days`가 채워지는지(비면 조회 실패, 원본 `...kis-raw-debug?tr=CTCA0903R&path=/uapi/domestic-stock/v1/quotations/chk-holiday&p=BASS_DT=20261209,CTX_AREA_NK=,CTX_AREA_FK=`의 `opnd_yn`), 다음 휴장일(12/25) 전후 헤더가 휴장일을 건너뛰는지
  - 코인 상세 52주 막대(핀 대신 글자+화살표) 실제 아이폰 모양
- (집 PC, 장 마감 후 서버를 켜 둔 다음 날 장중) 국내 지수 1일 차트 왼쪽에 전 거래일 12:30~15:30이 회색으로 붙는지(마감 후 1일 차트를 한 번 열어 `index_tail.json`이 생겼는지 먼저 확인), 5분 봉 간격·15:30 봉 값이 전일 종가와 이어지는지
- 2026-12-10 밤 집 PC 사용자 확인 완료: 자산 추이 기록(12/07·12/09·12/10, 12/08은 자동 기록 기능이 없던 날이라 비어 있음·정상), 자산 창 쓸기·추정자산 패널, 폰 종목 차트 탭 요약·호가 탭, 환율 상세(52주 막대·일별 표·주/월/년). **남은 것**: 내일(12/11) 20:10 이후 자산 창을 열지 않고 `curl.exe -s http://localhost:5000/api/asset-history`에 `20261211`이 생기는지(서버 창을 닫지 말고 최소화), 서울 장중 환율 변동·지수 1일 차트 회색 선·08:30 개장 전 수치.
- 2026-12-10 사용자 확인 완료: 코인 순위 탭, 미국 종목 상세(요약·거래대금·일별 시세 탭 계산 일치). 미확인 한 가지: 애프터마켓 시간에 일별 시세 맨 위 행(오늘)의 종가가 현재가(애프터 가격)로 갱신되는데 다음 거래일에 공식 종가로 바뀌는지.
- 코인 김치프리미엄: 2026-12-09 집 PC에서 `/api/kimchi` 값과 비트코인 상세 화면 값이 서버 값과 같은 것 확인(바이낸스 접속 정상). **남은 것(선택)**: 김프 사이트(예: kimpga)와 같은 시각 값 비교(환율 기준 차이로 0.1~0.3%p는 날 수 있음).
- 시간외 단일가 열(2026-12-10 오전 실측, 삼성전자·SK하이닉스·카카오): `kis-raw-debug` 원본의 필드명(`ovtm_untp_prpr`·`_prdy_vrss`·`_prdy_ctrt`·`_vol`)은 코드와 같은데 값이 과거 전 거래일 모두 0(`stck_clpr`·`prdy_ctrt` 등 정규장 값만 채워짐). 시장 코드 UN·NX는 `INVALID FID_COND_MRKT_DIV_CODE`. 필드명 문제가 아니라 KIS가 이 API로 과거 시간외 단일가를 안 주는 것으로 보임 → 열은 숨김 유지. 2026-12-10 16:30(시간외 단일가 시간)에도 오늘 행·`output1` 모두 0 → 확인 끝, 이 열은 포기(숨김 유지, 대안 없음).
- (집 PC, 2026-12-09 밤 실측 결과) 공매도·신용잔고 정상(신용잔고는 12-04까지만, 최근 3거래일 행 없음=정상 추정). 시간외 단일가: 날짜는 오는데 price·change·rate·volume이 전부 0.0 → 필드명이 틀림, `kis-raw-debug`(FHPST02320000)의 `output2` 원본 필드명 확인 후 `get_overtime_daily` 수정 필요. 순위 상승률: 1위가 +1.49%, 2위 -1.86% 등 전일 대비 등락률과 순서가 안 맞음 → `fid_prc_cls_code`가 0(저가대비)이라서로 보고 1(종가대비)로 바꾸고 등락률 순 정렬 추가(수정 후 재확인 필요: `/api/rank?kind=up&market=all` 1위가 +30% 근처인지, `kind=down`·`kind=amount`·`/api/sectors?market=kospi`는 아직 미확인). `amount`는 등락률 순위 응답에 없어 null(화면 `-`).
  - 2026-12-09 밤 재확인: 상승률(1위 +30%)·하락률·거래대금(삼성전자 거래량×가격=거래대금 일치) 모두 정상, 휴장일(12/25·12/31·1/1) 정상. 업종(코스피)은 업종 외 지수(종합·대형/중형/소형·우선주·배당성장·TR·ESG·기후변화·VKOSPI)가 섞여 와서 코드 0005~0030만 남기도록 `get_sectors` 수정코스닥은 MRKT Q·BLNG 0이 지수 100개를 섞어 주므로 BLNG 3(17개: 일반서비스·유통·운송·창고·금융·음식료 등)+BLNG 1(오락·문화 등)을 합쳐 코드 1006~1041만 남기게 수정(`_sector_rows`, `/api/sector-debug`로 확인한 결과). 수정 후 `/api/sectors?market=kosdaq`가 업종 이름만 나오는지 재확인. 시간외 단일가: 원본 확인 결과 필드명(`ovtm_untp_prpr` 등)은 맞고 삼성전자 30일치 값이 전부 "0"(KIS가 0만 줌) → 값이 하나도 없으면 일별 시세 `시간외` 열을 숨기도록 수정(`ovtmEmpty`). 다른 종목(코스닥 등)에서 값이 오는지는 미확인.
- 자산 자동 기록 **확인 완료(2026-12-14)**: 창을 열지 않은 주말에 `20261212`(토)·`20261213`(일) 기록이 생김(집 PC `/api/asset-history`) → 20:10 이후 자동 기록 정상, KB가 주말에도 응답함. 추이 날짜: 12/07·09·10·11·12·13(12/08은 기능 전이라 없음, 12/11은 창을 열어 기록됨).
- (내일 개장 전 08:30쯤) 국내 지수 시장 현황 수치가 움직이는지(KIS가 개장 전에 값을 주는지, 안 주면 NXT 프리마켓 값 반영 방법 검토)
- (집 PC) 환율 차트 주·월·년 버튼이 실데이터로 나오는지(일봉만 확인됨), 텔레그램 실제 전송(`.env` 설정 후 localhost `/api/telegram-test`)

(2026-12-07 확인 끝: 환율 차트 일봉·최고/최저 마커·1개월/3개월/1년 변동률(폰), VIX 칸 실서버 표시, 미국 개별 종목 시·고·저, 관심종목 자동 백업(backups 폴더 생성 확인), 국내 지수 시·고·저 장중 값 표시, 목록 동시호가 태그·예상체결가(가격이 9자 이상이면 태그가 "예상"으로 줄어듦, 의도된 동작). 2026-12-03 확인 끝: 최근 체결 내역·매수/매도 색, 호가 코너 패널 전체 — 시·고·저, VI, 상·하한가, 개장 전후 호가 표시)

## 미국 관심그룹 이동 속도 (2026-12-08 집 PC 실측 후 개선)
- 실측: 6종목 1.25~1.43초(종목당 현재가+시·고·저 상세 2회 호출, 초당 10회 제한 → 종목 수에 비례해 느려짐; 국내는 30종목을 1회 호출).
- `kis_client.get_us_quote_fast`: 90초 안의 옛 값은 기다리지 않고 바로 돌려주고 뒤에서 갱신(`_us_kick`), `_us_warm_loop`가 최근 10분 안에 화면이 요청한 미국 종목을 8초마다(미국장 마감이면 120초마다) 미리 받아 둠 → 그룹을 옮기면 바로 뜸. 시·고·저 상세 조회는 60초 재사용(`US_DETAIL`, 현재가로 고·저만 갱신)해 호출을 절반으로. `app.py` `_us_one`이 이 함수를 씀(데모엔 없어 `getattr`로 기존 함수). `index.html` `prefetchOtherUs`: 지금 보지 않는 그룹의 미국 종목도 10초마다 3개씩 미리 받아 `lastQuotes`에 넣어 둠(그룹 전환 시 `renderList`가 바로 채움). 확인: 집 PC에서 다른 그룹을 보다가 미국 그룹으로 옮길 때 바로 뜨는지, 서버 창에 `초당 호출 한도 초과`가 없는지.

## 지수 상세 `1일` 분 차트 (2026-12-07 국내 지수 구현, 미국 지수는 남음)

- 교차 점검 스크립트 `check_index.py` (2026-12-08): 서버를 켠 채 `python check_index.py kospi` → 1일 분봉 ↔ 일봉(시·고·저·종), 거래량 단위(분봉 합계 vs 일봉·시장현황), 전일·등락, 주·월·연봉 ↔ 일봉 합산, 52주, 투자자 순매수 합계(외국인+기관+개인≈0)를 OK/이상으로 출력. 조회만 함. 데모(모의) 서버에서는 값이 서로 달라 '이상'이 많이 나오는 게 정상이고, 실서버에서만 의미가 있음.
- 배경: 네이버 증권 지수 화면처럼 당일 분 단위 선 그래프가 지수 상세(코스피·코스닥·미국 지수)에 없음. 지금은 일·주·월·년 봉만, 분·시간봉은 코인 전용, 목록에는 스파크라인만 있음.
- 1단계(먼저): 집 PC에서 KIS에 지수 당일 분 데이터 API가 있는지 확인용 주소(`*-debug`, localhost 전용) 만들어 코스피·코스닥 응답 확인. 회사 PC는 KIS가 막혀 확인 불가. 안 되면 여기서 중단하고 다른 방안 검토. **1단계 결과(2026-12-07 집 PC 실측)**: 후보 3개 모두 rt_cd 0. 국내A·B는 1분 간격이면 100여 행(최근 100분)뿐이고 마지막 행이 `999999`(종가 확정), 해외지수 분봉은 `stck_cntg_hour`가 164500~144000(미국 현지시간으로 보이나 미확인)·102행·날짜 20261204(직전 거래일). **2단계(국내 구현 완료)**: `kis_client.get_index_minutes(key)`(업종분봉 FHKUP03500200, 간격 300→600→60초 순으로 09:00부터 이어지는 첫 결과 사용, 가장 최근 날짜만, `999999`→15:30, 20초 캐시), `/api/index-min?key=kospi|kosdaq`, 데모 `mock_kis.get_index_minutes`. 화면: 국내 지수를 열면 기본 `1일`(`normPeriod(false, kr)`, 버튼 `data-p=d1`은 `.kr-index`일 때만 보임, `isIntra('d1')`=true라 기간·날짜 줄 숨김, `.d1`은 이동평균 숨김), `loadDay1`이 `baseSeries`(Baseline 시리즈, 전일 종가 `prdy_nmix` 기준 위 빨강·아래 파랑 + 점선 `전일` 가격선)로 그리고 09:00~15:30 눈금을 깔아 가로축 고정(데이터 없는 뒤쪽은 빈 칸), 스크롤·확대 잠금, 장중(`krOpenNow`)엔 30초마다 다시 받음. `1일` 호버 툴팁(PC만, 환율 차트와 같은 `fxTip` 재사용): 시각·종가·전일 종가 대비 등락(폭·%). 선/캔들 전환(`#d1Type`, `d1Type` 저장 `stocktick_d1_type`, `paintDay1`: 캔들은 같은 5분 OHLC+거래량 막대, 가로축 09:00~15:30 고정은 동일). 국내 지수 상세 차트 아래 시장 현황 `#idxInfo`(`renderIdxInfo`): 상승·보합·하락(상·하한가), 외국인·기관·개인, 프로그램·차익·비차익, 거래량(`detail.volume_k` 천주×1000)·거래대금(`amount_mil`), 52주 최저·최고 막대(`year_low/high`)(KIS 현재지수의 `dryy_*`는 올해 연초부터 값이라 52주가 아니어서 `kis_client._kr_52w`가 최근 1년 일봉 고·저가로 계산해 덮어씀, 1시간 캐시; 2026-12-07 코스피 네이버 52주 최저 3,975.50과 비교). 주의: 장 마감 후에는 `closed_cache`(파일)에 저장된 지수 값을 그대로 돌려주고, 지수·투자자·프로그램은 평일 08:00~09:00(`pre_open_now`)에는 KIS를 새로 조회하되(네이버는 이때도 시간외 거래분으로 수치가 바뀜) 값이 비어 오면 전 거래일 마감 값으로 채움(2026-12-08 개장 전에 전부 `-`로 나온 문제 수정, 저장값은 마감 후 저녁 20:10 이후 서버가 켜져 있어야 생김, 개장 전 값은 저장하지 않음. 실서버 개장 전 확인 전)이므로 `detail` 필드를 추가·변경하면 `closed_cache_get/put`의 kind 이름(`kr_indices2`)을 바꿔서 이전 형식 값을 버릴 것 — 값은 `idxData[key].detail`·`mktInv`·`pgmData`에서 와서 `renderMarket`/`renderIndexQuote`가 갱신, 미국 지수·종목에서는 숨김(`normPeriod`). 2026-12-08 `check_index.py`로 집 PC 실측 교차 점검 완료(분봉↔일봉 시·고·저·종, 전일·등락, 주·월·연봉, 52주 모두 일치; 봉 거래량 단위는 일봉과 같은 천주, 5분봉 합계는 일봉의 93~95%라 동시호가 몫으로 추정; 코스피 투자자 합계≠0은 기타법인 +8,899억 때문이라 정상). 개장 전(받은 데이터 날짜가 오늘이 아님) 화면(2026-12-08, 네이버식): 전 거래일 12:30~15:30만 왼쪽에 어둡게 깔고 오늘 09:00 점선(.d1-pre, updateD1Pre)과 KRX 개장 후 정보를 확인할 수 있어요 문구, 오른쪽은 오늘 09:00~15:30 빈 칸, 전일 기준선은 전 거래일 종가(paintDay1의 pre); 데모는 오늘 데이터만 줘서 개장 전 화면은 응답 날짜를 바꿔 시험함(실서버 개장 전 확인 필요). 국내 지수 상세 높이(2026-12-08): 고정값이 아니라 `fitIdxInfo`가 화면 아래 끝과 시장 현황(`#idxInfo`) 실제 높이를 재서 차트 높이를 자동으로 정함(달력을 닫은 상태는 남는 높이를 차트가 채움 → 1일은 이평선 줄이 없어 더 큼, 달력을 열면 차트는 그대로 두고 시장 현황을 `fit3`(제목 줄)·`fit4`(프로그램 줄)·`fit5`(52주 제목) 순으로 줄이며 52주 날짜는 끝까지 유지, 그래도 모자라면 차트를 줄임). 기본 크기는 `fit1`+`fit2`로 모든 기간 같음. `fitChartHeight`는 국내 지수면 `fitIdxInfo`에 넘김. 1일 가격 축이 0~250만으로 잡히는 현상이 폰에서 가끔 나와 `d1ScaleCheck`가 감지하면 다시 그림(원인 미확인). 최고·최저 마커 완료(`paintDay1`: 선은 종가, 캔들은 고가·저가 기준 `baseSeries`/`candleSeries` 마커, 맨 앞·뒤 봉이면 글자가 안 잘리게 가로 범위에 빈 칸 9칸 추가, `loadHistory`에서 마커 정리). 남은 것: ①장중 실서버 확인(5분 간격·장중 자동 갱신) ②미국 지수 `1일`(시각 기준 확인, `FID_HOUR_CLS_CODE`·간격 파라미터, 100분치만 오는지).
- 2단계: 되면 `1일` 차트 구현. 기간 버튼(`1개월 3개월 …`) 맨 앞에 `1일`을 추가하고 지수를 열면 기본 선택, 일·주·월·년 버튼은 `1일`일 때 숨김. 모양은 당일 분 선 그래프, 전일 종가 점선 기준선(위 빨강·아래 파랑 면), 가로축 09:00~15:30 고정(장 중이면 오른쪽이 빈 채로), 최고·최저 마커(`markFxExtremes` 재사용), PC 호버 툴팁(`fxTip` 재사용, 폰은 툴팁 없이 기존 범례 유지). 환율 차트(`fx-mode`, `areaSeries`)·분봉(`isIntra`) 코드를 재사용.
- 3단계(완료 2026-12-07): 홈 왼쪽의 `시장 현황` 칸(`#mktBox`, 접기·코스피/코스닥 탭)은 삭제하고 국내 지수 상세 차트 아래로 옮김(`#idxInfo`). 국내 지수 상세는 차트 높이를 화면 높이에서 빼서(`.detail-body.kr-index .chart-box`: 폰 `100vh-625px`, PC `100vh-470px`) 차트+현황이 스크롤 없이 한 화면에 들어옴(PC는 현황을 2열로). `renderMarket`은 열린 국내 지수 상세의 현황만 갱신하고 `marketLoop`(투자자·프로그램 순매수 1분 갱신)은 그대로.
- 참고(같은 날 정리): VIX 칸은 QQQ 옆에 추가·실서버 확인 완료, 환율 차트 PC 호버 툴팁 추가(폰은 의도적으로 없음), 환율 등락은 KIS 전일 일봉 종가 기준이라 네이버와 다를 수 있음(정상).

## 보류 (확인 대상 아님)
- 한국투자증권 펀드 계좌 조회: KIS Open API가 펀드 잔고를 지원하는지 불확실(제가 아는 목록엔 없음). KIS 주식계좌는 0원이라 잔고 API 검증도 불가 → 필요해지면 확인
- 서버를 15:30 이후에 켜거나 공휴일 다음 날에는 정규장 종가 줄이 안 보일 수 있음 (분봉이 당일 것만 제공)
- 주문 기능: 만들게 되면 PIN·확인창·1회 한도·주문 로그 필수, KB는 모의투자가 없어 실계좌로만 검증됨, 키는 집 PC `.env`에만(Render 금지)
- 미국 종목 보유수량·평단(투자 시작하면), KB 해외주식 보유를 앱 목록에 반영

- KB 평균단가·총매입금액은 KB 앱과 조금 다름(2026-12-10): KB API(`ssqm2952`·`ssqm2932` 둘 다) `byng_avr_prc`가 KB 앱 평균단가보다 높고(삼성전자 194,319 vs 앱 194,087), 총매입금액 87,849,995 vs 앱 87,625,098(약 0.26%). 문서에 수수료 포함 여부 설명 없음(추정만). 서버 값을 그대로 쓰기로 하고 그대로 둠. 총매입금액엔 해외(USD) 종목 환산분도 포함돼 종목 목록(국내만) 합계와 어긋남.
- 전체 자산 창 주식·코인 줄은 비중/평가/예수금을 한 줄씩(`.kb-q3`).
- 전체 자산 창 `자산 추이` 박스(`.kb-trend`)의 전일·7일·30일 대비는 한 줄씩(라벨 왼쪽·값 오른쪽, 2026-12-14): 예전 3열 격자는 폰(396px)에서 금액이 겹쳤음(기록이 2일뿐이라 항목 2개일 때도 폭이 1/3씩이었음). 데모에서 가짜 기록 10일로 3줄 확인, 실제 아이폰 확인 전.

## 조건 검색(스크리너) (2026-12-11)
- 시장순위 창 종류 탭 `조건`(`rk.kind==='screen'`, `loadScreen`/`runScreen`/`renderScreen`, 폼 `#rkScreen`, 종류 탭 6개라 글자 13px·각 54px): 범위 칩(`관심종목`·`테마 전체`·`거래대금 상위`·`내 주식`, 국내 6자리 종목만, 최대 100종목) + 조건 7개(PER ≤, PBR ≤, 시총 ≥(억), 52주 위치 ≤(%), 등락률 ≥(%), 외국인 연속매수(일), 기관 연속매수(일), 비우면 무시) → `검색`. 새 서버 코드 없음: 시세 `/api/quotes`(30개씩) → 등락률 → 종목 정보 `/api/info`(PER·PBR·시총·52주, 3개씩 동시, `scInfo` 5분 재사용) → 수급 `/api/investor`(최신일부터 순매수가 이어지는 일수, `scInv` 5분)로 단계별로 걸러 남은 종목만 다음 단계 호출. 결과는 순위와 같은 줄 모양(조건별 값 태그, `+ 추가`는 `/api/search`로 시장 구분을 찾아 담음). 조건·범위는 localStorage `stocktick_screen`에 저장. 초보자용 `빠른 선택` 펼침 버튼(`#scPreBtn`, 접힌 한 줄, 누르면 `#scPre` 칩 줄이 펼쳐지고 고르면 접힘, 고른 이름이 버튼에 표시) 프리셋(`SC_PRESETS`: 저평가 PER≤10·PBR≤1 / 52주 저점권 ≤20% / 외국인·기관 3일 연속매수 / 오늘 강세 +3% / 대형주 시총 10조↑ / 중대형 가치 시총 1조↑·PER≤15·PBR≤1.5)를 누르면 조건 칸이 그 값으로 채워지고 바로 검색, 결과 위에 그 조건이 무슨 뜻인지 한 줄 설명(싸다·사라는 뜻이 아니라는 안내 포함), 칸을 직접 고치면 프리셋 표시 해제. 프리셋 수치는 일반적인 기준으로 정한 초안이니 써 보고 조정. 나열일 뿐 추천이 아니라는 안내 문구 있음. PER≤·PBR≤는 0 이하(적자·미산정) 제외. **실서버·아이폰 확인 전**: 테마 전체(70종목)처럼 `/api/info`를 많이 부르면 첫 검색이 느릴 수 있음(KIS 초당 호출 제한, 서버 창에 `초당 호출 한도 초과`가 보이면 동시 개수 3→2로), 데모에선 정상 동작.

## 보유 분석 탭 (2026-12-11)
- 내 자산 창 탭이 `전체 자산 | 내 주식 | 내 코인 | 분석` 4개(`AS_ORDER`에 `an`, `#anModal`, `openAn`/`renderAn`/`loadAnInfo`, 쓸기 이동·아래로 쓸어 닫기 `CLOSERS` 포함, 폰에서 탭 각 72px). 새 서버 코드 없음: 이미 받아 둔 KB·업비트 보유(`allCache`)에 업종·52주(`/api/info`, 종목 3개씩 동시, 10분 `anInfo` 재사용)를 붙여 `자산 구성`(주식·코인·예수금 비중 막대) / `보유 종목 비중`(상위 6, 1종목·상위 3종목 집중도) / `업종 비중`(코인은 한 덩어리) / `손익 기여도`(금액 크기순 6) / `평단 대비 수익률 · 52주 범위 내 위치`(주식 상위 8, 코인은 52주 값이 없어 제외) 를 보여줌. 정리해서 보여주기만 하고 매매 의견은 내지 않음(화면 하단에 안내). 창이 안 넘치게 가운데만 스크롤(`.kb-scroll`), 높이 640px. **실서버·아이폰 확인 전**(데모에선 396px에서 5개 섹션·쓸기·닫기 동작 확인). 업종은 KIS 업종명이라 실제 값은 집 PC에서 확인.

## 테마별 대표종목 (2026-12-11)
- 시장순위 창 종류 탭에 `테마`(`rk.kind==='theme'`, `loadTheme`/`renderTheme`, 테마 칩 줄 `#rkTheme`, 시장 칩 줄은 숨김): 테마를 고르면 대표종목 10개의 현재가·등락률을 순위와 같은 줄 모양으로 보여주고 위에 테마 평균 등락률, `+ 추가`로 현재 그룹에 담음(시장 값은 `themes.json`의 종목 `market`). 종목 목록은 서버 `/api/themes`(루트 `themes.json`을 그대로 내려줌), 시세는 화면이 기존 `/api/quotes`로 한 번에 받고 창을 열어 둔 동안 10초마다 조용히 갱신(`loadTheme(true)`, 목록을 비우지 않고 값만 바꿈, 앱 화면이 가려지면 건너뜀)(데모 포함 그대로 동작, 새 KIS 호출 없음).
- `themes.json`: 반도체·2차전지·AI·로봇·바이오·방산·조선·금융·보안(정보보안: 안랩·한싹·파수AI·라온시큐어·이글루·지니언스·윈스테크넷·드림시큐리티·케이사인·샌즈랩, 코스닥 소형주 위주) 7개 × 10종목(코드·이름·시장), 2026-12-11 시가총액·업종 대표성 기준으로 초안(추천 아님, 종목 분류용). 종목을 바꾸려면 이 파일을 직접 고치면 됨(코드는 종목 마스터에 있어야 함, 초안 코드는 `stock_master.json`과 대조해 확인함). 빌드(`build_release.bat`)에 `--add-data "themes.json;."` 추가. **실서버·아이폰 확인 전**(데모에선 396px에서 칩 두 줄·10종목이 스크롤 없이 들어옴). 종목 구성은 사용자가 검토 필요.

## 나스닥100 선물 (2026-12-14 야후 시세로 구현·확인 완료)
- 결론: QQQ를 **대체하지 않고** 옆에 선물 칸을 **추가**하는 방향(QQQ는 미국 종목과 같은 주가 단위·한국 낮엔 주간거래라 둔함, 선물은 거의 24시간이라 개장 전 분위기를 먼저 반영. 선물은 만기 롤오버·지수 포인트 단위라 대체 불가). 등락률(%) 위주로 표시, "참고용·종가 예측 아님" 문구 필요.
- 걸림돌: KIS 해외선물 현재가(`HHDFC55010000`, `/uapi/overseas-futureoption/v1/quotations/inquire-price`, 파라미터 `SRS_CD`)가 이 계정에서 되는지 미확인. CME 시세는 별도 실시간 시세 신청과 비용이 있을 수 있음(한투 공지 기준, 최신 금액 확인 필요), 해외선물 계좌가 필요할 수 있음. 공개 시세(investing 등)는 약관·차단으로 불안정.
- **구현됨(2026-12-14)**: QQQ·VIX 줄 아래 새 줄에 `나스닥100 선물 NQ` 칸(`#nqCell`, `loadNq`, 60초 갱신, 지연 2분 이상이면 `N분 지연`·1시간 이상이면 `마감` 태그). 서버 `/api/nq-futures` → `futures_client.get_nq`(야후 파이낸스 `NQ=F` 1분 차트 meta의 `regularMarketPrice`·`chartPreviousClose`, 60초 캐시·실패 5분, 최근 성공 값 30분 유지, 실패하면 502라 칸 숨김). 이 PC에서 실제 야후 응답 확인(26,432, +0.42%, 지연 612초 ≈ 10분). 데모는 `mock_kis.get_nq_futures`. KIS CME 시세를 신청하면 소스만 바꾸면 됨. 비공식 주소라 막히면 칸이 숨고, 약관 불분명(개인용 소량 조회). **집 PC·아이폰 확인 완료(2026-12-14)**: `/api/nq-futures`가 숫자를 줌(26,384, +0.23%, 지연 610초, 집 회선에서 야후 접속 정상), 폰에서 칸이 한 줄로 잘림 없이 표시됨. 등락은 선물 정산가 기준이라 QQQ(정규장 종가 기준)와 다를 수 있음(정상, 예: 선물 +0.20% vs QQQ +1.26%).
- **집 PC 실측 결과(2026-12-14, `NQZ26`)**: KIS가 HTTP 500, `rt_cd:1`, `msg_cd:EGW00550`, msg1이 "CME SUB거래소 …"로 시작해 "…니다."로 끝나는 문구(CME 시세 구독·신청 관련, 정확한 문구는 캡처로만 확인)로 거절. 본문이 `{rt_cd:"1",…}`처럼 키에 따옴표가 없어 JSON 파싱이 안 됨(그래서 처음엔 JSONDecodeError) → `futures-debug`가 이제 원문을 보여 줌. 즉 **API 주소·TR은 인식되고, CME 시세 신청이 없어서 막힌 것**(코드 `NQZ26`가 맞는지는 아직 미확인). 결정: KIS CME 시세 신청은 하지 않고 야후 공개 시세(약 10분 지연)를 씀(위 '구현됨' 참고). 나중에 CME 시세를 신청하면 `futures_client` 소스만 KIS로 바꾸면 됨. QQQ 칸은 그대로.

## 지연 태그 (2026-12-11)
- 정규장 중 실시간 체결이 없어 REST로 채운 종목은 `지연`, 그중 실시간 구독은 돼 있는데 오늘 체결이 아직 없는 종목(오뚜기처럼 거래 드문 종목, 재연결 직후)은 `체결 없음`(`/api/quotes`의 `subbed`, `staleTag`). 웹소켓이 끊겼다 재연결되면 구독이 비워져 한동안 지연이 뜨는 건 정상. **실서버 확인 전**.

## 시장 순위 창 모양 (2026-12-10)
- `#rankModal`: 종류(상승률·하락률·거래대금·업종)는 밑줄 탭(`.rk-kind`), 시장(전체·코스피·코스닥·코인)은 알약 칩(`.rk-mkt`). 한 페이지 10종목(`RK_PER`), 아래 `1~10위 / 11~20위 / 21~30위` 페이지 칩(`#rkPager`, `rk.page`, 종류·시장을 바꾸면 1페이지로)으로 넘김 → 폰에서 스크롤 없이 한 화면. 1~3위 번호는 금색. 카드 폭 PC 440px. 닫기 `✕`(`.kb-x`)가 `float`라서 카드를 flex로 만들면 제목과 겹침 — 카드는 일반 배치 유지.

## 내 주식·내 코인 창 모양 (2026-12-10)
- `#kbModal`·`#cxModal`: 위(요약 박스·정렬줄·계좌 탭 `.kb-fix`)와 아래(페이지 칩 `.pg-row`·버튼)는 고정, 가운데 `.kb-scroll`만 필요할 때 스크롤. 종목 10개씩(`KB_PER`) 페이지(`kbPage`/`cxPage`, `pagerHtml`), 내 주식은 계좌별 탭(`#kbTabs`, `kbTab`, 계좌 하나면 탭 없음)에서 그 계좌의 `추정자산` 줄(`#kbAcc`: 라벨은 고정 "추정자산"(계좌 이름은 위 탭에 있음)·총자산·수익률, 누르면 펼쳐 총평가손익·총평가금액·D+2예수금·총매입금액, `kbAccOpen`, 증권사 앱 모양, 고정 헤더 쪽에 둠 — 펼치면 종목 영역이 줄어 스크롤) + 종목. 맨 위 큰 박스는 모든 계좌 합산. 페이지가 여럿이면 `.kb-scroll.tall`로 높이 고정. 이 두 창은 카드가 flex 열이라 `.kb-x`(닫기)를 absolute로 둠(float는 flex에서 안 먹음). 예전에 맨 아래 있던 '관심종목에 반영될 내용' 미리보기·안내는 화면에서 빼고 `관심종목에 반영` 누를 때 확인창(`applyKb`/`applyCx`)에 바뀌는 종목(수량·평단 이전→이후)과 해외·평단없음 안내로 옮김. 폰(396×850)에서 10줄이 스크롤 없이 들어옴(데모에서 종목을 늘려 확인), 2026-12-10 실서버·아이폰에서 사용자 확인 완료.
- 전체 자산 추이 자동 기록(2026-12-10): `app._auto_record_assets` 스레드가 한국시간 20:10 이후 하루 한 번 KB·업비트 합계를 `asset_history.json`에 기록(창을 안 연 날도 쌓임). 오늘 값이 이미 있으면(창을 열어 기록됨) 건드리지 않고, 한쪽이라도 실패하면 기록 안 하고 20분 뒤 재시도. 서버가 그 시각에 켜져 있어야 함(20:10 뒤에 켜도 그날 값이 없으면 기록). 데모는 꺼짐. 실서버 확인 전: 서버 창에 `[자산] 오늘 자산 자동 기록` 로그.
- 내 자산 탭 이동(2026-12-10): 쓸기·탭 누르기는 관심종목 그룹 넘기기처럼 손가락 따라 움직이며 어두워지고 반대쪽에서 들어옴(`goAsset(k, from)`). 받아 둔 값(`kbData`/`cxData`/`allCache`/`allTrendHtml`)을 바로 보여 주고 뒤에서 갱신(`openKb(keep)` 등, `goAsset`은 항상 keep). 앱을 연 6초 뒤 `prefetchAssets`가 KB·업비트를 서버 10초 캐시로 미리 받아 둠(기록 저장은 안 함, 실패해도 조용히). KB 호출 한도는 미확인.

- 팝업 창 아래로 쓸어 닫기(2026-12-11): 보유 입력·내 주식·전체 자산·시장순위·내 코인·미체결·종목 상세 시트(`#cxDet`/`#kbDet`)·평단계산·알림 창(`.hold-modal`)을 아이폰 시트처럼 아래로 끌면 창이 따라 내려가며 흐려지고, 110px 넘게(또는 빠르게) 놓으면 닫기 버튼을 눌러 닫음(모자라면 제자리). 안 닫히는 경우: 입력칸에서 시작, 창 안 스크롤 칸이 맨 위가 아닐 때, 가로 스크롤 칸, 가로로 더 움직일 때(위 `CLOSERS` 표가 창→닫기 버튼 id, 새 창을 만들면 여기 추가). 창 안에서 그 방향으로 더 스크롤할 칸이 없으면 `touchmove`를 막아 뒤 화면이 같이 움직이지 않게 함(전체 자산 창은 스크롤 칸이 없어 뒤 관심종목 목록이 따라 움직였음, 어두운 배경 쓸기도 막음). 아래에서 올라오는 시트(`.sheet-back`)는 제외. 종목 상세 화면(차트·호가, `#detail .detail-panel`)은 폰에서 윗부분(`.d-dock`·`.d-head`·`.d-quote`, 이름·가격 줄)과 차트 아래 요약 칸(`#stkSum`·`#usLine`·`#coinLine`·`#idxInfo`, 스크롤 없는 곳)만 아래로 끌어 `closeChart()`로 닫음(차트·표 영역은 충돌 방지로 제외, PC 2열은 해당 없음). 2026-12-11 아이폰에서 사용자 확인 완료(한 손으로 편함, 감도는 써 보고 민감하면 조정: 닫힘 거리 110px·빠른 휙 기준).


- 그룹 막대: `시장순위`(시장 순위·업종 바로 열기, 2026-12-10 `순위`에서 이름 변경) / `⚙`(설정: 목록 모양·삭제 버튼·백업·복원) / `⋯`(그룹 관리: 이름 바꾸기·삭제) 로 분리. 그룹 막대는 두 줄: 윗줄 ▾·그룹 칩·⋯·+ / 아랫줄 정렬·KRX·순위·내 자산·⚙ (`.gbr` 줄바꿈).
- PC(≥1180px) 오른쪽 열 고정 구조: `.info-col`이 flex 열(탭 막대 고정), 탭 패널 안에서 일별 시세·매매동향은 `.dscroll`만, 호가는 `.book`만 스크롤하고 체결강도·안내 문구는 아래 고정 (폰 규칙 `.m-info`/`.m-book`의 PC판). 900~1179px 중간 폭(차트 아래에 탭이 쌓이는 배치)은 기존대로 전체 스크롤. 실화면 확인 전.
- PC(≥1180px) 코인 상세 한 화면(2026-12-13): `.detail-body.coin-mode:not(.us-stock) .chart-col .chart-box`가 남는 높이를 쓰고(`flex:1 1 0`, 최소 150px) 아래 `.coin-line`(24h 거래대금·김프·52주 막대)은 2열로 줄여 항상 보임. 데모 1400×800에서 전부 보임(차트 약 155px), 1250×700은 52주 막대 아래가 약간 잘려 스크롤. 폰 규칙(`fitChartHeight`)은 그대로. 실서버 화면 확인 전.
- PC(≥1180px) 미국 종목 상세도 같은 방식(2026-12-13): `.detail-body.coin-mode.us-stock` 차트가 남는 높이(최소 150px), `.us-line`(시·고·저·거래량·52주 막대·시총/PER 등)은 항상 보이고 `.ss-kv`를 3열로 줄임. 데모 1400×800에서 전부 보임(차트 약 162px). 실서버 화면 확인 전.
- PC(≥1180px) 국내 주식 상세(2026-12-13): 폰 방식 적용 — 시세정보·투자정보(`.info-grid`)는 오른쪽 `정보` 탭(`.t-info`, `isWide2()`)으로, 차트 아래에는 `#stkSum`(시·고·저·거래량·52주 막대·투자자 순매수)만 고정하고 차트는 남는 높이(최소 150px). 900~1179px 중간 폭은 기존대로 차트 아래에 정보 칸. 데모 1400×800·1400×1000에서 확인, 실서버 확인 전.
- 2026-12-14 밤 집 PC 사용자 확인 완료: PC 국내 주식 `정보` 탭·차트 아래 요약, PC 코인·미국 상세 한 화면, PC 오른쪽 열 고정 구조(호가·일별·매매동향), 시장순위 `테마`·`조건` 탭, 내 자산 `분석` 탭, 자산 자동 기록. 위 항목의 "실화면(실서버) 확인 전" 표시는 이 줄로 갈음. **남은 것**: 서울 장중 환율 변동·지수 1일 차트 전일 회색 선·08:30 개장 전 수치·`지연`/`체결 없음` 태그(장중에만 확인 가능), 나중에 휴장일 헤더(12/25 전후)·텔레그램 전송.
- 국내 주식 상세 차트 아래 요약 칸(`#stkSum`) 압축(2026-12-14, A안 1단계): PC는 시·고·저·거래량 줄을 뺌(차트 위 시·고·저·종·량 줄과 중복, `!isWide()`일 때만 표시), 52주는 `.ss-52` 한 줄(최저·막대 점·최고, 날짜는 작은 글자·핀 글자 없음), 투자자 순매수는 `.ss-inv` 한 줄(폰은 이름 위·값 아래 3칸). 요약 칸 PC 약 330px→약 70px. 폰은 시고저량 줄 유지(십자선 줄이 평소엔 안 보임). 미국·코인 상세는 아직 기존 모양(결정 대기). 실화면 확인 전.
- 미국·코인 상세 차트 아래 요약 칸도 같은 방식으로 압축(2026-12-14): 52주는 공통 `.ss-52` 한 줄(국내·미국·코인), 미국은 PC에서 시·고·저·거래량 줄 제거(폰 유지)·시총/거래대금/PER/EPS/PBR/BPS를 3칸(이름 위·값 아래) 2줄로, 코인은 24h 거래대금·김프 줄 + 52주 한 줄. 데모에서 PC(1400×800)·폰(396px) 확인(미국 약 125px, 코인 약 70px). 실화면 확인 전.
