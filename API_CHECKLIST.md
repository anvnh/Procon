# Tích hợp API HEXUDON

## Nguồn đã đối chiếu

Ngày 2026-11-09 đã đọc trực tiếp [OpenAPI](https://hexudon.hairbui76.id.vn/openapi.json), slide `Techinical_Presentation.pptx` và tài liệu [Formats](https://drive.google.com/file/d/1Oc6RyIBX3oQa6RGeZ4MNDN4tKeOL6t1V/view) được slide liên kết. Các quy tắc hướng di chuyển và enum cũng khớp frontend công khai của website.

- Xác thực: `Authorization: Bearer <JWT>`.
- Query của `GET /api/game/config`, `/day`, `/state`: `game_id`.
- Chọn xe: `POST /api/game/agent-types` với `{game_id, types: int[]}`.
- Nộp Active: `POST /api/game/actions` với `{game_id, day, actions: int[][]}`.
- Nộp Practice: `POST /api/game/practice/actions`, cùng cấu trúc body.
- Practice được tách theo đội bằng `game_id:team_id`; bản server hiện tại cũng hỗ trợ phân giải ID gốc từ team JWT.

## Định dạng chính thức

Config có `map.{width,height,cells}`, `spots[{brand,pos,stocks}]`, `agents` là mảng vị trí ban đầu, `fuelLimits`, `daySteps`, `daySeconds`, `startsAt`. `daySteps` có thể khác nhau giữa các ngày.

Thông tin ngày có `day` bắt đầu từ **0**, `endsAt`, `agents[{kind,pos,fuel}]`, `others`, `traffics[{pos,status}]`. Thứ tự xe giữ nguyên từ config.

| Dữ liệu | Mã |
|---|---|
| Terrain | 0 Plain, 1 Road, 2 Mountain, 3 Pond |
| Agent kind | 0 Patrol, 1 Refuel |
| Traffic | 0 Smooth, 1 Congested, 2 Jam |
| Move | 0 UL, 1 UR, 2 R, 3 LR, 4 LL, 5 L |
| Wait | số âm -N nghĩa là chờ N step |

Mỗi hàng actions phải dùng chính xác `daySteps[day]` step. Chi phí di chuyển theo ô rời đi. Bot tự bù wait và xác nhận lại bằng simulator.

OpenAPI hiện không khai báo schema chi tiết cho response GET; phần chuẩn hóa dựa trên tài liệu Formats và cách frontend đọc dữ liệu. Đây là lý do vẫn cần kiểm chứng bằng response trận thật.

Đã kiểm tra GET `config` và `state` bằng cấu hình `.env` của đội, đồng thời chạy thành công dry-run tạo payload chọn xe. Trạng thái lúc kiểm tra là `selecting_agents`, `day=-1`; GET `/day` trả 409 đúng với việc chưa có ngày mở. Chưa gửi POST hoặc kiểm chứng kết quả chấm live.

## Đã triển khai

- `.env.example` chứa thông tin kết nối và tùy chỉnh; `.env` được tự nạp và bỏ qua trong Git.
- Adapter chính thức mặc định, không cần tự viết profile mapping.
- Lịch sử loại udon lấy từ `state.teams[TEAM_ID].distinct_types`.
- Chọn vai trò, lấy ngày, lập kế hoạch, nộp và đọc kết quả qua `run-api`.
- Dry-run mặc định; `--submit` gửi thật; Active cần `--confirm-active`.
- Kiểm tra schema, mô phỏng local, kiểm tra lại ngày/deadline trước POST.
- Checkpoint hỗ trợ chạy lại và tránh gửi lại POST có kết quả chưa xác định.
- Lựa chọn loại xe bằng `.env` khi bản đồ chưa công bố.
- Chỉ hỗ trợ Active và Practice thường; competitive practice được từ chối rõ ràng.

## Cần xác nhận bằng token đội

1. Điền `.env`, chạy `run-api` để kiểm tra payload và dữ liệu đọc được từ config/state/day.
2. Chạy Practice với `run-api --submit`; kiểm tra phản hồi và trạng thái sau mỗi ngày.
3. Đối chiếu fuel, vị trí, số loại và số suất với simulator. Đặc biệt kiểm chứng timing tiếp tế và xe bắt đầu ngày trên spot.
4. Kiểm tra khởi động lại, reset Practice và cửa sổ chọn xe trên trận của đội.
5. Sau khi đã đối chiếu Practice, chạy Active với `--submit --confirm-active` khi cần.

Test tự động dùng API giả lập và snapshot request schema, không chứng minh toàn bộ semantics giống server. Không lưu token vào payload, log hoặc fixtures.

Nếu POST bị timeout, bot giữ `pending` trong checkpoint và không tự nộp lại. Kiểm tra website hoặc `fetch --endpoint state`; khi chưa có bằng chứng kết quả, giữ checkpoint để tránh thay đổi bản nộp ngoài ý muốn.
