# HEXUDON 2026 - Bot offline và API

Bot Python lập kế hoạch cho HEXUDON, có bộ mô phỏng kiểm tra hành động và luồng chạy trận đấu qua API. Hỗ trợ **Active** và **Practice thông thường**, đọc cấu hình từ `.env`.

Định dạng gửi đã được đối chiếu với OpenAPI và tài liệu Formats được slide kỹ thuật liên kết. Bộ kiểm thử sử dụng transport HTTP giả lập; việc đối chiếu kết quả simulator với trận thật vẫn cần token đội và lượt chơi Practice.

## 1. Cài đặt và tạo .env

Yêu cầu Python 3.10+:

```powershell
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Nếu đã có `.env`, sửa file hiện tại thay vì chép đè. Điền các giá trị:

```dotenv
HEXUDON_BASE_URL=https://hexudon.hairbui76.id.vn
HEXUDON_TOKEN=TOKEN_CUA_DOI
HEXUDON_GAME_ID=ID_TRAN_TREN_WEBSITE
HEXUDON_TEAM_ID=ID_DOI
HEXUDON_MODE=practice
```

Lấy token bằng biểu tượng chìa khóa trên website. `HEXUDON_API_KEY` cũng được chấp nhận thay cho `HEXUDON_TOKEN`. Có thể dán token có hoặc không có tiền tố `Bearer`. Bot không tự đăng nhập bằng tài khoản/mật khẩu.

`HEXUDON_GAME_ID` là ID trên website; với Practice, bot tự ghép thành `game_id:team_id`. Nếu ID đã có hậu tố đúng thì giữ nguyên. Nếu bỏ `TEAM_ID`, bot thử đọc `team_id` hoặc `id` trong JWT; server vẫn chịu trách nhiệm xác thực token. Nên điền rõ ID đội.

File `.env` được nạp tự động từ gốc dự án, kể cả khi chạy từ thư mục khác. Biến môi trường shell có ưu tiên cao hơn `.env`; tham số CLI có ưu tiên cao hơn cấu hình tương ứng. Dùng `--env-file duong_dan.env` để chọn file khác. `.env` và dữ liệu runtime được bỏ qua trong Git.

## 2. Chạy qua API

Xem và xuất payload, **không POST**:

```powershell
python -m hexudon run-api
```

Bot chờ tới giai đoạn có thể xử lý, rồi xuất payload chọn xe hoặc kế hoạch ngày và thoát. Nếu đang ở giai đoạn chọn xe thì dry-run chỉ tạo payload loại xe.

Chạy tự động trận Practice, gồm chọn xe, lập kế hoạch từng ngày, nộp bài và đọc kết quả:

```powershell
python -m hexudon run-api --submit
```

Chỉ xử lý một lượt trạng thái rồi thoát:

```powershell
python -m hexudon run-api --submit --once
```

Lệnh `play-api` tương đương một lượt xử lý; mặc định dry-run:

```powershell
python -m hexudon play-api
python -m hexudon play-api --submit
```

Để chạy Active, đặt `HEXUDON_MODE=active` rồi dùng:

```powershell
python -m hexudon run-api --submit --confirm-active
```

Runner kiểm tra loại trận nếu server cung cấp `is_practice`, tính ngân sách solver theo deadline, và đọc lại state trước khi nộp. Mỗi ngày được nộp một lần; nếu server đã ghi nhận bản nộp của đội thì bot chờ ngày tiếp theo. `Ctrl+C` dừng vòng chạy và giữ dữ liệu runtime.

Chế độ **competitive practice** (`no_reset=true`) có quy tắc và endpoint riêng, chưa được runner này hỗ trợ.

## 3. Tùy chỉnh .env

| Biến | Mặc định | Ý nghĩa |
|---|---|---|
| `HEXUDON_SECONDS` | `5` | Ngân sách tìm kiếm mỗi ngày; Active tự giảm theo deadline |
| `HEXUDON_TRIALS` | `6` | Số bố trí điểm tiếp tế được thử |
| `HEXUDON_SEED` | `42` | Seed cho thuật toán |
| `HEXUDON_TIMEOUT` | `15` | Timeout mỗi HTTP request, tính bằng giây |
| `HEXUDON_POLL_SECONDS` | `3` | Khoảng chờ giữa các lần đọc trạng thái |
| `HEXUDON_DEADLINE_MARGIN` | `2` | Số giây dự phòng trước deadline |
| `HEXUDON_RUNTIME_DIR` | `runtime` | Thư mục lưu payload, phản hồi, báo cáo và checkpoint |
| `HEXUDON_AGENT_TYPES` | để trống | Chọn loại xe theo thứ tự, ví dụ `0,0,0,1` |

Loại xe: `0` là tuần tra, `1` là tiếp tế. Số phần tử phải đúng số xe của trận.

Khi để trống `HEXUDON_AGENT_TYPES`, bot dùng solver chọn vai trò nếu đã thấy bản đồ. Nếu server ẩn bản đồ trong cửa sổ chọn xe, bot chọn **xe cuối làm tiếp tế**, các xe còn lại tuần tra. Có thể cấu hình rõ loại xe trong `.env` để thay chính sách này. Bot tôn trọng lựa chọn đã được server ghi nhận.

## 4. Payload và lịch sử

Bot dùng định dạng chính thức, không cần file profile:

```json
{"game_id": "ID_TRAN:ID_DOI", "types": [0, 0, 1]}
```

```json
{"game_id": "ID_TRAN:ID_DOI", "day": 0, "actions": [[2, -10], [-12], [-12]]}
```

Ví dụ actions trên tương ứng ngày 12 step, xe đầu rời Plain bằng hướng 2 (tốn 2 step) rồi chờ 10 step. Mỗi hàng theo đúng thứ tự agent, phải dùng đủ số step của ngày.

- Ngày API bắt đầu từ `0`; mô hình offline bắt đầu từ `1`.
- Hướng `0..5`: trên trái, trên phải, phải, dưới phải, dưới trái, trái.
- Số âm `-N`: chờ `N` step.
- Địa hình `0/1/2/3`: Plain/Road/Mountain/Pond.
- Trạng thái đường `0/1/2`: Smooth/Congested/Jam.

Mỗi payload được mô phỏng local và kiểm tra schema trước khi POST. Tồn kho đầu ngày lấy từ mức tối đa trong config. Vị trí, fuel và giao thông lấy lại từ server mỗi ngày. Lịch sử loại udon lấy từ `state.teams[TEAM_ID].distinct_types`, không tự cộng kết quả dự đoán vào lịch sử thật.

Dữ liệu lưu trong `runtime/<ma-tran-doi>/`, gồm `config.json`, `state.json`, `roles.payload.json`, `day-000.payload.json`, báo cáo, phản hồi và `result.json`. Số trong tên file theo ngày API, bắt đầu từ `000`.

Khi trận kết thúc, bot in đúng bốn dòng: loại đã thu/tổng loại của bản đồ; số loại nhiều nhất thực tế thu được trong một ngày; tổng số suất đã thu; số quán và cận trên tổng suất cả trận. Số loại nhiều nhất trong một ngày lấy từ GET `/api/game/replay` của đúng đội, không lấy tổng cộng dồn giữa các ngày hoặc điểm dự đoán local. Thống kê từng ngày được lưu trong `daily-results.json`; nếu server không cung cấp đủ lịch sử, dòng này ghi rõ chưa đủ dữ liệu.

“Tổng tối đa” ở dòng cuối là cận trên theo kho và số xe tuần tra: `số ngày × tổng min(stocks của spot, số xe tuần tra)`. Mỗi xe tuần tra chỉ lấy tối đa một suất/spot/ngày; xe tiếp tế không lấy udon. Cận trên này chưa xét tuyến đường, số step từng ngày và nhiên liệu nên chưa phải nghiệm tối ưu có thể đạt được. Nếu thiếu vai trò xe trong state cuối trận, bot ghi chưa xác định thay vì suy đoán. Quán và franchise không thay đổi trong trận; đầu mỗi ngày tồn kho được làm đầy lại.

`checkpoint.json` ghi lần POST đang chờ xác nhận và các ngày đã gửi. Bot không tự gửi lại POST bị timeout vì request có thể đã được server chấp nhận. Khi chạy lại, bot đối chiếu state để tiếp tục. Nếu chưa thể xác định kết quả, bot dừng và chỉ rõ checkpoint cần kiểm tra; chỉ xóa `pending` sau khi đã kiểm chứng trên server. Các GET lỗi mạng/429/5xx được thử lại có giới hạn.

## 5. Công cụ đọc và chuyển đổi dữ liệu

Các lệnh sau dùng thông tin kết nối từ `.env`:

```powershell
python -m hexudon inspect-api --output openapi.json
python -m hexudon fetch --endpoint config --output config_raw.json
python -m hexudon fetch --endpoint day --output day_raw.json
python -m hexudon fetch --endpoint state --output state_raw.json
python -m hexudon roles-api --output roles_body.json
```

Chuẩn hóa response chính thức để thử offline:

```powershell
python -m hexudon normalize-api --config config_raw.json --day day_raw.json --output normalized.json
```

Từ ngày API `1` trở đi, lệnh chuyển đổi riêng cần `--history history.json`, chứa `{"seen_global": ["0", "2"]}` lấy từ lịch sử đã xác nhận. `run-api` tự lấy lịch sử này từ state.

Adapter profile cũ vẫn có thể dùng qua `--profile`, dành cho server có định dạng tùy chỉnh. `examples/api_profile.example.json` là ví dụ legacy chưa xác minh, **không dùng cho API mặc định hiện tại**.

## 6. Chạy offline và kiểm thử

```powershell
python -m hexudon solve --input examples/normalized_day1.json --output plan.json --seconds 5
python -m hexudon roles --input examples/normalized_before_roles.json --output roles_selected.json
python -m hexudon rollout --input examples/normalized_day1.json --output rollout.json
python -m unittest discover -s tests -v
```

`plan.json` offline chứa lệnh move/wait dạng object và báo cáo; runner chuyển các lệnh này sang mã hướng khi gửi API. Rollout offline giữ nguyên giao thông tương lai nên chỉ là dự báo.

Core solver dùng heuristic, chưa bảo đảm tối ưu toàn cục. Xe tiếp tế hiện đến một hub rồi chờ trong ngày; simulator yêu cầu một step đứng chung để ghi nhận tiếp tế. Cần đối chiếu vị trí/fuel/udon với server Practice trước khi dùng Active.

## 7. Cấu trúc

- `hexudon/config.py`: nạp `.env`, cấu hình và ID trận.
- `hexudon/wire.py`: chuẩn hóa JSON chính thức, mã hóa/giải mã hướng và wait.
- `hexudon/runner.py`: chọn xe, theo dõi ngày, deadline, nộp và checkpoint.
- `hexudon/api.py`: HTTP, xác thực Bearer, OpenAPI và adapter legacy.
- `hexudon/model.py`, `grid.py`, `planner.py`, `simulator.py`: mô hình và tối ưu offline.
- `tests/test_api.py`: kiểm thử định dạng và luồng API giả lập; fixtures không phải response từ trận thật.
- [STRATEGY.md](STRATEGY.md): chiến lược và benchmark tổng hợp.
- [API_CHECKLIST.md](API_CHECKLIST.md): hợp đồng API và phần cần kiểm chứng live.
