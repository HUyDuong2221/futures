# BTC Futures AI

Webapp phân tích giá BTC (OKX) + nhận định vĩ mô bằng Gemini → đề xuất chiến thuật futures → giả lập lời/lỗ nếu làm theo.

## Chạy trên Docker (WSL)

```bash
cd /mnt/c/Users/ADMIN/Documents/futures
cp .env.example .env          # rồi điền GEMINI_API_KEY
docker compose up -d --build
docker logs -f btc-futures-ai
```

Mở http://localhost:8000

Sau khi sửa `.env`: `docker compose up -d` (tự tạo lại container).
Xoá dữ liệu giả lập: `docker compose down -v`.

## Bảo mật

- Mặc định cổng 8000 chỉ mở trên `127.0.0.1` (`BIND_ADDR` trong `.env`). Muốn truy cập từ máy khác: đặt `BIND_ADDR=0.0.0.0` **và** `API_TOKEN`.
- `API_TOKEN` bảo vệ các API thay đổi dữ liệu (`POST /api/settings`, `/api/strategies/refresh`, `/api/macro/refresh`, `/api/backtest`);
  gửi qua header `Authorization: Bearer <token>` hoặc `X-API-Token`. Trình duyệt sẽ hỏi token một lần rồi nhớ.
  Xem dashboard (GET, WebSocket) không cần token. Dùng HTTPS/VPN khi mở ra internet vì token đi qua HTTP thuần sẽ lộ.

## Chức năng

| # | Chức năng | Nguồn |
|---|-----------|-------|
| 1 | Biểu đồ nến 5m/15m/1H/4H/1D realtime, EMA20/50, RSI | OKX REST + WebSocket (công khai, không cần key) |
| 2 | Nhận định vĩ mô 0–100 + các yếu tố tăng/giảm | Tin RSS (CoinDesk, Cointelegraph, Decrypt, Google News) → Gemini, mỗi 30 phút |
| 3 | Chiến thuật futures (vùng vào, TP1/TP2, SL, đòn bẩy, độ tin cậy, lý do) | Vĩ mô + chỉ báo 5 khung → Gemini, mỗi khi nến 15m đóng |
| 4 | Lời/lỗ nếu làm theo AI | Giả lập theo giá realtime: khớp khi giá chạm vùng vào, TP1 chốt 50% rồi dời SL về hoà vốn, TP2 chốt hết, tính phí & thanh lý |

**Kiểm tra & rủi ro:** đề xuất bị loại nếu R:R tới TP1 < `MIN_RR`, cắt lỗ < `MIN_SL_ATR` ATR, hoặc vùng vào quá rộng/xa giá.
Tổng rủi ro các lệnh mở + chờ bị giới hạn `MAX_TOTAL_RISK_PCT`% vốn và tối đa `MAX_SAME_SIDE` lệnh cùng hướng (lệnh đã chốt TP1 không tính).

**Độ thực tế giả lập:** có trượt giá (`SLIPPAGE`) cho lệnh market/cắt lỗ/hết hạn, TP khớp đúng mức limit, tính funding mỗi 8h
(00/08/16h UTC), và khi mất kết nối/khởi động lại sẽ dò lại bằng nến 5m để không bỏ sót SL/TP (trong một nến giả định điểm bất lợi xảy ra trước).

**Hiệu suất & baseline:** mục 04 có bảng so sánh theo khung giữa AI (giả lập đang chạy) và baseline backtest —
bộ quy tắc EMA/ATR chạy trên nến lịch sử OKX bằng chính engine giả lập (nút "Chạy backtest", ~20–60s).
Chỉ số dùng R (lời/lỗ ÷ tiền rủi ro) nên so sánh được dù cỡ vị thế khác nhau. Thống kê theo khung/hướng/confidence cũng được
đưa vào prompt (kèm cỡ mẫu n) để AI hạ rủi ro ở nhóm đang thua. Nếu AI không vượt baseline, AI chưa tạo thêm giá trị.

**Nến đã đóng:** chỉ báo (EMA/RSI/MACD/ATR) và bộ quy tắc chỉ tính trên nến đã đóng nên không đổi giữa các lần chạy; nến đang chạy
được gửi riêng cho AI dưới tên `forming`.

**Nhật ký gọi AI:** mỗi lượt gọi Gemini được lưu (model, token, độ trễ, lỗi). Nguyên văn prompt/response giữ cho 100 lượt gần nhất,
số liệu token/độ trễ giữ 30 ngày. Xem trong mục 03 → "Nhật ký gọi AI".

Không có `GEMINI_API_KEY` → app vẫn chạy, chiến thuật được tạo bằng bộ quy tắc kỹ thuật (EMA/ATR).
Nếu Gemini lỗi hoặc hết quota → tự dùng bộ quy tắc cho lượt đó.

## Cấu trúc

```
app/
  main.py              FastAPI: REST, WebSocket /ws, phục vụ web/
  services.py          Điều phối luồng dữ liệu, lịch chạy AI
  hub.py               Trạng thái bộ nhớ + đẩy dữ liệu tới trình duyệt
  okx/rest.py, ws.py   OKX API
  analysis/
    indicators.py      EMA, RSI, MACD, ATR
    news.py            Thu thập tin RSS
    gemini.py          Gọi Gemini REST, nhận JSON
    macro_ai.py        Chức năng 2
    strategy_ai.py     Chức năng 3 + kiểm tra logic giá + bộ quy tắc dự phòng
  paper/engine.py      Chức năng 4 (giả lập lệnh)
  paper/sizing.py      Tính ký quỹ theo rủi ro + giới hạn rủi ro danh mục
  backtest.py          Baseline backtest bộ quy tắc trên nến lịch sử
  paper/stats.py       Win rate, profit factor, drawdown, đường vốn
  db.py                SQLite (volume btc_data)
web/                   index.html, app.js (lightweight-charts), styles.css
```

## API

- `GET /api/ai-calls` · `GET /api/ai-calls/{id}` (nhật ký gọi Gemini: token, độ trễ, prompt/response thô)
- `GET /api/auth` (cho biết có yêu cầu token không)
- `GET /api/candles?bar=1H` · `GET /api/state` · `GET /api/health`
- `POST /api/backtest` (chạy nền; kết quả nằm trong `/api/state` → `backtest`)
- `POST /api/strategies/refresh` (giãn cách 60s) · `POST /api/macro/refresh` (giãn cách 120s)

## Model Gemini

Mặc định `gemini-3.5-flash-lite`, dự phòng `gemini-flash-lite-latest`, `gemini-3.1-flash-lite`.
Google hay khai tử model cũ với tài khoản mới (lỗi 404) — khi đó đổi `GEMINI_MODEL` trong `.env`.

## Hạn mức Gemini free

Mặc định ~2 lượt/30 phút (vĩ mô) + 4 lượt/giờ (chiến thuật) ≈ 150 lượt/ngày.
Nếu gặp lỗi 429, tăng `MACRO_INTERVAL_MIN` / `STRATEGY_INTERVAL_MIN` trong `.env`.

> Công cụ thử nghiệm, không phải lời khuyên đầu tư.

## Test

```bash
pip install -r requirements-dev.txt && python -m pytest -q
```

Test phủ: chỉ báo, sizing, engine giả lập (khớp lệnh, TP/SL/BE, thanh lý, hết hạn, funding, dò lại nến), DB + cache, thống kê,
gộp đề xuất AI (`_merge_batch`), backtest, API và xác thực.
